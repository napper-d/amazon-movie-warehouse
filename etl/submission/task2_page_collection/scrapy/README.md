# 本机采集器与数据库公共模块

主说明见 [Task 2 README](../README.md)。本目录保留 Selenium/Scrapy 采集器及服务器入库工具复用的数据库模块；目录名保持不变，以兼容已注册的本机运行入口和 Task3。

安装 `requirements.txt` 和 `requirements-captcha.txt`，将 `.env.example` 复制为 `.env` 后填写本机连接。真实 `.env`、`.venv`、浏览器 profile、运行日志和页面均不包含在提交包中。

Windows 主入口为 `../start-windows.ps1`；配置模板位于 `config/` 和 `../deploy/`。SQL 与正式页面路径见上一级 README，不要清理仍被数据库引用的文件。
