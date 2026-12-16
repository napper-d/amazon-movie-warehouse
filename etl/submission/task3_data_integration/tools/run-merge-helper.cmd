@echo off
setlocal
set "PYTHONUTF8=1"
"%~1" "%~dp0entity_merge_client.py" "%~2" "%~3" --work "%~4" --mode "%~5" --max-batches "%~6" --input-limit "%~7" --source-work "%~8" --phase "%~9"
exit /b %ERRORLEVEL%
