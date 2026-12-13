"""Windows 上 Hadoop 原生库的环境准备。

Spark 读写本地文件时会调用 Hadoop 的 NativeIO.access0，需要 hadoop.dll。
本模块负责：

1. 把 HADOOP_HOME 指向仓库内的 hadoop-bin/（不依赖系统环境变量）；
2. 把 java.library.path 指向同一目录，否则 JVM 找不到 hadoop.dll；
3. 中文路径检测：JVM 的 sun.jnu.encoding 在 Windows 上通常是 GBK，
   非 ASCII 路径会被错误解码，导致 DLL 定位失败或文件访问异常。
   检测到非 ASCII 仓库路径时打印明确提示。

用法：

    from warehouse.distributed import hadoop_env
    opts = hadoop_env.java_options()   # 传给 spark.driver.extraJavaOptions

详见 load/HADOOP_WINDOWS.md。
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

DISTRIBUTED_ROOT = Path(__file__).resolve().parent
REPO_ROOT = DISTRIBUTED_ROOT.parents[1]
BUNDLED_HADOOP = DISTRIBUTED_ROOT / "load" / "hadoop-bin"
HADOOP_BIN = BUNDLED_HADOOP / "bin"

_warned: set[str] = set()


def _warn(message: str) -> None:
    if message not in _warned:
        _warned.add(message)
        print(f"[hadoop_env] {message}", file=sys.stderr)


def hadoop_home() -> Path | None:
    """返回生效的 HADOOP_HOME：环境变量优先，否则用仓库内自带目录。"""
    configured = os.environ.get("HADOOP_HOME") or os.environ.get("hadoop.home.dir")
    if configured:
        return Path(configured)
    if HADOOP_BIN.exists():
        return BUNDLED_HADOOP
    return None


def ensure_hadoop_home() -> None:
    """在 Windows 上把 HADOOP_HOME 指向可用的 hadoop-bin。"""
    if sys.platform != "win32":
        return
    home = hadoop_home()
    if home is None:
        return

    os.environ["HADOOP_HOME"] = str(home)
    os.environ["hadoop.home.dir"] = str(home)

    # winutils.exe 会通过 PATH 查找
    bin_dir = home / "bin"
    if bin_dir.exists():
        path = os.environ.get("PATH", "")
        if str(bin_dir) not in path:
            os.environ["PATH"] = f"{bin_dir}{os.pathsep}{path}"

    missing = [name for name in ("winutils.exe", "hadoop.dll") if not (bin_dir / name).exists()]
    if missing:
        _warn(
            f"{home} 缺少 {', '.join(missing)}；"
            "Spark 读文件会报 UnsatisfiedLinkError。见 load/HADOOP_WINDOWS.md"
        )


def check_ascii_path() -> bool:
    """检查仓库路径是否纯 ASCII；返回 False 表示存在中文等字符。"""
    path = REPO_ROOT.as_posix()
    if path.isascii():
        return True
    _warn(
        f"仓库路径含非 ASCII 字符：{path}\n"
        "  Windows 上 JVM 的 sun.jnu.encoding 默认是 GBK，中文路径会被错误解码，\n"
        "  可能导致 hadoop.dll 定位失败或文件访问异常。\n"
        "  建议把仓库移到纯英文路径，例如 C:/dev/amazon-movie-warehouse。"
    )
    return False


def java_options(extra: list[str] | None = None) -> str:
    """生成 Spark driver/executor 的 JVM 参数。"""
    options: list[str] = list(JAVA_MODULE_OPENS)
    home = hadoop_home()
    if home is not None:
        options.append(f"-Djava.library.path={(home / 'bin').as_posix()}")
    options.extend(
        [
            "-Dfile.encoding=UTF-8",
            "-Dstdout.encoding=UTF-8",
            "-Dstderr.encoding=UTF-8",
        ]
    )
    options.extend(extra or [])
    return " ".join(options)


# 仓库内统一的 metastore 与 warehouse 位置，装载与查询必须指向同一份
DEFAULT_WAREHOUSE = DISTRIBUTED_ROOT / "data"
DEFAULT_METASTORE = DEFAULT_WAREHOUSE / "metastore_db"


def metastore_url(metastore: Path) -> str:
    """嵌入式 Derby 的连接串。

    注意：必须用 `spark.hadoop.` 前缀传入。`javax.jdo.option.ConnectionURL`
    是 Hive 配置项而非 Spark 配置项，直接写进 SparkSession.config() 会被
    Spark 忽略并打印 "Ignoring non-Spark config property"。
    """
    return f"jdbc:derby:;databaseName={metastore};create=true"


def warehouse_dir() -> Path:
    return Path(os.environ.get("DISTRIBUTED_WAREHOUSE", DEFAULT_WAREHOUSE)).resolve()


def metastore_dir() -> Path:
    return Path(os.environ.get("DISTRIBUTED_METASTORE", DEFAULT_METASTORE)).resolve()


def spark_builder(app_name: str):
    """构造与 adapter / init_tables 共用的 SparkSession.Builder。

    装载脚本与查询适配器必须使用完全相同的 catalog、metastore 与
    warehouse 目录，否则一边建的表另一边看不到。
    """
    from pyspark.sql import SparkSession

    warehouse = warehouse_dir()
    metastore = metastore_dir()
    warehouse.mkdir(parents=True, exist_ok=True)
    metastore.parent.mkdir(parents=True, exist_ok=True)

    java_opts = java_options()
    return (
        SparkSession.builder.appName(app_name)
        .master(os.environ.get("SPARK_MASTER", "local[*]"))
        # Hive catalog + 嵌入式 Derby：元数据持久化，装载与查询共享
        .config("spark.sql.catalogImplementation", "hive")
        .config("spark.sql.warehouse.dir", warehouse.as_posix())
        .config(
            "spark.hadoop.javax.jdo.option.ConnectionURL", metastore_url(metastore)
        )
        .config("spark.hadoop.hive.metastore.warehouse.dir", warehouse.as_posix())
        # 32 核机器，driver 给 6 GB；本机 32 GB 物理内存足够
        .config("spark.driver.memory", os.environ.get("SPARK_DRIVER_MEMORY", "6g"))
        .config("spark.driver.maxResultSize", "2g")
        # CBO 与 AQE：优化对比章节要用到
        .config("spark.sql.cbo.enabled", "true")
        .config("spark.sql.cbo.joinReorder.enabled", "true")
        .config("spark.sql.adaptive.enabled", "true")
        .config("spark.sql.adaptive.coalescePartitions.enabled", "true")
        # 分桶表读取需要开启
        .config("spark.sql.sources.bucketing.enabled", "true")
        # 关闭 UI，避免端口占用和额外开销
        .config("spark.ui.enabled", "false")
        # local 模式下若 driver 用主机名注册，会解析到 WSL/虚拟网卡地址，
        # 导致 shuffle 拉取连接超时（Failed to connect to *.mshome.net）。
        # 显式绑定回环地址，避免跨网卡通信。
        .config("spark.driver.host", os.environ.get("SPARK_DRIVER_HOST", "127.0.0.1"))
        .config("spark.driver.bindAddress", os.environ.get("SPARK_DRIVER_HOST", "127.0.0.1"))
        .config("spark.blockManager.port", os.environ.get("SPARK_BLOCK_MANAGER_PORT", "0"))
        # JDK 17+ 反射访问 + hadoop.dll 的 java.library.path
        .config("spark.driver.extraJavaOptions", java_opts)
        .config("spark.executor.extraJavaOptions", java_opts)
    )


# Java 17+ 模块化后 Spark 需要反射访问的内部包
JAVA_MODULE_OPENS = [
    "--add-opens=java.base/java.lang=ALL-UNNAMED",
    "--add-opens=java.base/java.lang.invoke=ALL-UNNAMED",
    "--add-opens=java.base/java.io=ALL-UNNAMED",
    "--add-opens=java.base/java.net=ALL-UNNAMED",
    "--add-opens=java.base/java.nio=ALL-UNNAMED",
    "--add-opens=java.base/java.util=ALL-UNNAMED",
    "--add-opens=java.base/java.util.concurrent=ALL-UNNAMED",
    "--add-opens=java.base/java.util.concurrent.atomic=ALL-UNNAMED",
    "--add-opens=java.base/jdk.internal.ref=ALL-UNNAMED",
    "--add-opens=java.base/sun.nio.ch=ALL-UNNAMED",
    "--add-opens=java.base/sun.nio.cs=ALL-UNNAMED",
    "--add-opens=java.base/sun.security.action=ALL-UNNAMED",
    "--add-opens=java.base/sun.util.calendar=ALL-UNNAMED",
]


ensure_hadoop_home()
