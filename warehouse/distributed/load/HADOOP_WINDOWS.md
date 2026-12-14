# Windows 上的 Hadoop 原生库依赖

Spark 在 Windows 上读写本地文件时会调用 `org.apache.hadoop.io.nativeio.NativeIO$Windows.access0`，
这需要 `hadoop.dll` 和 `winutils.exe`。缺少它们时会出现：

```
java.lang.UnsatisfiedLinkError: 'boolean org.apache.hadoop.io.nativeio.NativeIO$Windows.access0(java.lang.String, int)'
java.io.FileNotFoundException: HADOOP_HOME and hadoop.home.dir are unset.
```

## 目录结构

把两个文件放到 `warehouse/distributed/load/hadoop-bin/bin/`：

```
warehouse/distributed/load/hadoop-bin/
└─ bin/
   ├─ hadoop.dll      # 必须从 Hadoop winutils 发行包获取
   └─ winutils.exe    # 由 winutils_stub.cs 编译生成
```

## 获取方式

### hadoop.dll

从 cdarlint/winutils 仓库下载，选与 Spark 自带 Hadoop 版本匹配的（Spark 3.5 用 Hadoop 3.3.x）：

```
https://github.com/cdarlint/winutils/raw/master/hadoop-3.3.1/bin/hadoop.dll
```

下载后放到 `bin/hadoop.dll`。

### winutils.exe

`hadoop-bin/winutils_stub.cs` 是一个最小实现：所有子命令都返回 0。
Spark 只检查它的退出码，不做真正的权限操作，因此桩足够用。

编译（需要 .NET Framework 自带的 csc；路径 `C:\Windows\Microsoft.NET\Framework64\...`
是 Windows 系统标准位置，所有机器一致）：

```powershell
& "C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe" `
  /nologo /target:exe `
  /out:"warehouse/distributed/load/hadoop-bin/bin/winutils.exe" `
  "warehouse/distributed/load/hadoop-bin/winutils_stub.cs"
```

编译产物 `hadoop-bin/bin/winutils.exe` 已被 `.gitignore` 排除（二进制不入库），
新环境需要按上面命令重新编译一次。

## 使用

代码会自动设置 `HADOOP_HOME` 指向 `hadoop-bin/`（见 `warehouse/distributed/hadoop_env.py`），
不需要手动配置系统环境变量。

也可以用环境变量覆盖：

```powershell
$env:HADOOP_HOME = "D:\hadoop"
```

## 为什么不用 Hive metastore

Windows 上 Hive metastore 同样依赖 Hadoop 文件系统 API，配置复杂度更高。
本项目所有表都是外部表 + 显式 `LOCATION`，用 Spark 内置 catalog 效果等价，
DDL 语法（`PARTITIONED BY` / `CLUSTERED BY`）完全一致。

元数据不持久化，每次运行由 `load/init_tables.py` 重建，可重复执行。
