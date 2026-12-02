"""本地路径配置。

优先级：命令行参数 > 环境变量 > 仓库内默认路径。
仓库根目录的 .env 会在首次读取时加载；.env 不提交。
"""
from __future__ import annotations

import os
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
ENV_FILE = REPO_ROOT / ".env"


def load_dotenv(path: Path | None = None) -> None:
    """加载简单的 KEY=VALUE 配置；已存在的环境变量优先。"""
    env_path = path or ENV_FILE
    if not env_path.exists():
        return
    for raw in env_path.read_text(encoding="utf-8-sig").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[7:].lstrip()
        if "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        if key and key not in os.environ:
            os.environ[key] = value


def get_path(
    name: str,
    default: Path | None = None,
    *,
    required: bool = False,
) -> Path:
    """读取路径配置；相对路径按仓库根目录解析。"""
    load_dotenv()
    raw = os.environ.get(name)
    if raw:
        path = Path(raw).expanduser()
        if not path.is_absolute():
            path = REPO_ROOT / path
        return path.resolve()
    if default is not None:
        return default.resolve()
    if required:
        raise RuntimeError(
            f"缺少环境变量 {name}。请复制 .env.example 为 .env 并填写路径。"
        )
    raise KeyError(name)
