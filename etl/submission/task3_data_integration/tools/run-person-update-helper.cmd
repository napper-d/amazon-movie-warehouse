@echo off
setlocal
set "PYTHONUTF8=1"
set "PILOT="
if /I "%~5"=="pilot" set "PILOT=--pilot"
"%~1" "%~dp0person_rule_update_etl.py" "%~2" --source "%~3" --work "%~4" --batch-size "%~6" %PILOT%
exit /b %ERRORLEVEL%
