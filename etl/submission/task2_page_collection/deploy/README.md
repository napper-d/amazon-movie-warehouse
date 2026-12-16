# 本机运行管理

windows目录保留本机PostgreSQL与Windows采集任务的计划任务控制脚本、配置模板。windows_runtime.py直接调用task-control.ps1，并读取runtime.local.json；实际私有配置不提交。

最终服务器Docker采集环境位于../../collector_docker，不在本目录。旧Linux服务部署模板已归档到项目维护记录，当前默认部署采用Docker。统一用户入口为../启动入口/启动.cmd。
