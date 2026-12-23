"""生成提交包。

默认打包当前工作区中由 git 跟踪、或未被 .gitignore 忽略的文件；也可以指定
``--ref`` 从某个提交或 tag 打包。数据包、凭据、基准原始结果、内部审阅记录和
本地环境不会进入压缩包。

用法::

    python scripts/package_submission.py
    python scripts/package_submission.py --dry-run
    python scripts/package_submission.py --ref v1.0.0 --output dist/movie-dw-v1.0.0.zip

压缩包内会额外写入 ``SUBMISSION_MANIFEST.json``，记录来源提交、文件清单、
SHA-256 和排除规则，便于提交后复核。
"""

from __future__ import annotations

import argparse
import fnmatch
import hashlib
import json
import subprocess
import sys
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable

# 这些路径不进入提交包。规则按 POSIX 风格匹配，大小写敏感。
EXCLUDE_PATTERNS = (
    ".env",
    ".env.*",
    ".venv/*",
    "venv/*",
    ".idea/*",
    ".vscode/*",
    "data/*.sqlite",
    "data/*.sqlite-*",
    "data/*.csv",
    "data/*.parquet",
    "bench/results/*",
    "warehouse/*/data/*",
    "warehouse/*/output/*",
    "reviews/*",
    "**/__pycache__/*",
    "**/*.pyc",
    "**/*.pyo",
    "ui/node_modules/*",
    "ui/dist/*",
    "ui/.vite/*",
    "**/*.log",
    "derby.log",
    "metastore_db/*",
    "spark-warehouse/*",
    "**/*.bundle",
    "dist/*",
)

# 必须存在的文件；缺失时给出警告，--strict 时直接失败。
REQUIRED_FILES = (
    "README.md",
    "docs/09_阶段目标与提交节奏.md",
    "bench/catalog/queries.yaml",
    "bench/runner.py",
    "warehouse/relational/adapter.py",
    "warehouse/distributed/adapter.py",
    "warehouse/graph/adapter.py",
    "ui/server.py",
)

# 超过该大小的文件给出警告，避免误把数据或构建产物打进来。
WARN_FILE_BYTES = 25 * 1024 * 1024


def repo_root() -> Path:
    """返回 git 仓库根目录。"""
    result = subprocess.run(
        ["git", "rev-parse", "--show-toplevel"],
        check=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    return Path(result.stdout.decode("utf-8").strip())


def git_output(*args: str) -> bytes:
    """执行 git 命令并返回原始字节。"""
    result = subprocess.run(
        ["git", *args],
        check=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    return result.stdout


def git_text(*args: str) -> str:
    """执行 git 命令并返回去空白文本。"""
    return git_output(*args).decode("utf-8").strip()


def is_excluded(path: str) -> bool:
    """判断相对路径是否应排除。"""
    if path == ".env.example":
        return False
    if path == "bench/results/.gitkeep":
        return False
    return any(fnmatch.fnmatchcase(path, pattern) for pattern in EXCLUDE_PATTERNS)


def list_worktree_files(root: Path) -> list[str]:
    """列出工作区中跟踪的、以及未忽略的未跟踪文件。"""
    raw = git_output("ls-files", "-z", "-co", "--exclude-standard")
    paths = [item for item in raw.decode("utf-8").split("\0") if item]
    files: list[str] = []
    for path in paths:
        if is_excluded(path):
            continue
        if not (root / path).is_file():
            continue
        files.append(path)
    return sorted(set(files))


def list_ref_files(ref: str) -> list[str]:
    """列出某个提交/tag 中的文件。"""
    raw = git_output("ls-tree", "-r", "--name-only", "-z", ref)
    paths = [item for item in raw.decode("utf-8").split("\0") if item]
    return sorted(path for path in set(paths) if path and not is_excluded(path))


def read_worktree_file(root: Path, path: str) -> bytes:
    return (root / path).read_bytes()


def read_ref_file(ref: str, path: str) -> bytes:
    return git_output("show", f"{ref}:{path}")


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def build_manifest(
    source: dict[str, str],
    files: list[dict[str, object]],
    generated_at: str,
) -> dict[str, object]:
    return {
        "generated_at": generated_at,
        "source": source,
        "file_count": len(files),
        "total_bytes": sum(int(item["bytes"]) for item in files),
        "excluded_patterns": list(EXCLUDE_PATTERNS),
        "files": files,
    }


def write_zip(
    output: Path,
    entries: Iterable[tuple[str, bytes]],
) -> None:
    output.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as archive:
        for name, data in entries:
            archive.writestr(name, data)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="生成不含数据与内部记录的提交包")
    parser.add_argument(
        "--ref",
        help="从指定提交或 tag 打包；默认打包当前工作区",
    )
    parser.add_argument(
        "--output",
        type=Path,
        help="输出 zip 路径；默认 dist/submission-<commit>-<date>.zip",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="只列出将要打包的文件，不写 zip",
    )
    parser.add_argument(
        "--strict",
        action="store_true",
        help="缺少必需文件或出现超大文件时直接失败",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    root = repo_root()
    commit = git_text("rev-parse", "HEAD")
    branch = git_text("rev-parse", "--abbrev-ref", "HEAD")
    generated_at = datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")

    if args.ref:
        paths = list_ref_files(args.ref)
        read_file = lambda path: read_ref_file(args.ref, path)  # noqa: E731
        source = {"mode": "ref", "ref": args.ref, "commit": commit, "branch": branch}
    else:
        paths = list_worktree_files(root)
        read_file = lambda path: read_worktree_file(root, path)  # noqa: E731
        source = {"mode": "worktree", "ref": None, "commit": commit, "branch": branch}

    if not paths:
        print("错误：没有找到可打包的文件。", file=sys.stderr)
        return 1

    files: list[dict[str, object]] = []
    entries: list[tuple[str, bytes]] = []
    warnings: list[str] = []

    for path in paths:
        try:
            data = read_file(path)
        except Exception as exc:  # noqa: BLE001 - 提交包应报告具体文件
            warnings.append(f"读取失败，已跳过：{path}（{exc}）")
            continue
        if len(data) > WARN_FILE_BYTES:
            warnings.append(f"大文件：{path}（{len(data) / 1024 / 1024:.1f} MB）")
        files.append({"path": path, "bytes": len(data), "sha256": sha256(data)})
        entries.append((path, data))

    missing = [path for path in REQUIRED_FILES if path not in paths]
    for path in missing:
        warnings.append(f"缺少必需文件：{path}")

    manifest = build_manifest(source, files, generated_at)
    manifest_bytes = json.dumps(manifest, ensure_ascii=False, indent=2).encode("utf-8")
    entries.append(("SUBMISSION_MANIFEST.json", manifest_bytes))

    if args.output:
        output = args.output
    else:
        output = root / "dist" / f"submission-{commit[:7]}-{generated_at[:10]}.zip"

    print(f"来源：{source['mode']} {source['ref'] or ''} @ {commit[:7]}（{branch}）")
    print(f"文件：{len(files)} 个，原始大小 {manifest['total_bytes'] / 1024 / 1024:.2f} MB")
    print(f"排除规则：{len(EXCLUDE_PATTERNS)} 条")

    if warnings:
        print("警告：")
        for warning in warnings:
            print(f"  - {warning}")

    if args.strict and warnings:
        print("--strict 已开启，存在警告，未生成提交包。", file=sys.stderr)
        return 1

    if args.dry_run:
        for path in paths:
            print(f"  {path}")
        print("dry-run：未写 zip。")
        return 0

    write_zip(output, entries)
    print(f"已生成：{output}")
    print(f"压缩包文件数：{len(files) + 1}（含 SUBMISSION_MANIFEST.json）")
    print(f"压缩包大小：{output.stat().st_size / 1024 / 1024:.2f} MB")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
