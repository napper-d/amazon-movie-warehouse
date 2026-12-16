@echo off
setlocal
set "PYTHONUTF8=1"
set "TASK_PYTHON=%~1"
set "TASK_HELPER=%~2"
set "TASK_ACTION=%~3"
set "TASK_WORK_FLAG=%~4"
set "TASK_WORK=%~5"
set "TASK_MODE=%~7"
set "TASK_WORKERS=%~9"
shift
shift
shift
shift
shift
shift
shift
shift
shift
set "TASK_MAX_BATCHES=%~2"
set "TASK_INPUT_LIMIT=%~4"
"%TASK_PYTHON%" "%TASK_HELPER%" "%TASK_ACTION%" --work "%TASK_WORK%" --mode "%TASK_MODE%" --workers "%TASK_WORKERS%" --max-batches "%TASK_MAX_BATCHES%" --input-limit "%TASK_INPUT_LIMIT%"
exit /b %ERRORLEVEL%
