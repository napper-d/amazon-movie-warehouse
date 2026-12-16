# PostgreSQL 17 本地配置说明

## 已完成的配置

- PostgreSQL 版本：17.11-5
- 程序目录：`D:\your-path\PostgreSQL_HW1\pgsql`
- 数据目录：`D:\your-path\PostgreSQL_HW1\data`
- 日志文件：`D:\your-path\PostgreSQL_HW1\log\postgres.log`
- 监听地址：`localhost`
- 监听端口：`5432`
- 超级用户：`postgres`
- 超级用户密码：`CHANGE_ME`
- 作业用户：`hw1_user`
- 作业用户密码：`CHANGE_ME`
- 作业数据库：`hw1`

该版本使用免安装二进制包，不注册 Windows 服务。电脑重启后需要运行启动脚本。

## 启动和停止

在项目目录执行：

```powershell
.\postgresql\start-postgres.ps1
.\postgresql\status-postgres.ps1
.\postgresql\stop-postgres.ps1
```

如果 PowerShell 阻止执行脚本，可以只对当前窗口临时放开：

```powershell
Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass
```

## 命令行连接

```powershell
$env:PGPASSWORD = $env:HW1_DB_PASSWORD
& "D:\your-path\PostgreSQL_HW1\pgsql\bin\psql.exe" -h localhost -p 5432 -U hw1_user -d hw1
```

也可以直接运行：

```powershell
.\postgresql\open-psql.ps1
```

检查服务器状态：

```powershell
& "D:\your-path\PostgreSQL_HW1\pgsql\bin\pg_isready.exe" -h localhost -p 5432
```

运行 Task 1 验收 SQL：

```powershell
.\postgresql\run-task1-checks.ps1
```

## Spoon 数据库连接

已经预先创建全局连接文件：

```text
C:\Users\duby0\.kettle\shared.xml
```

重启 Spoon 后，连接列表里应能直接看到 `hw1_postgres`。如果看不到，再按下面步骤手工创建。

在 Spoon 中选择：

```text
View -> Database Connections -> New
```

填写：

```text
Connection name: hw1_postgres
Connection type: PostgreSQL
Host name:       localhost
Database name:   hw1
Port:            5432
User name:       hw1_user
Password:        CHANGE_ME
```

点击 `Test`，应显示连接成功。

## 初始化 SQL

数据库和 staging 表已经建立。需要重建时按顺序执行：

```powershell
$env:PGPASSWORD = $env:HW1_DB_PASSWORD
$psql = "D:\your-path\PostgreSQL_HW1\pgsql\bin\psql.exe"
& $psql -h localhost -p 5432 -U postgres -d postgres -v ON_ERROR_STOP=1 -f ".\sql\00_create_database.sql"
& $psql -h localhost -p 5432 -U hw1_user -d hw1 -v ON_ERROR_STOP=1 -f ".\sql\01_create_staging.sql"
```

## 注意事项

- 密码只适用于本机开发环境，不要提交到公开仓库。
- PostgreSQL 程序和 data 目录必须保持纯英文路径，否则 Windows 下可能触发编码错误。
- 当前 PostgreSQL 不是 Windows 服务，重启电脑后先运行 `start-postgres.ps1`。
- 如果端口 5432 被占用，先停止占用该端口的程序，或者同时修改启动脚本和 Spoon 连接端口。
