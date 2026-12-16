$ErrorActionPreference = 'Stop'
$pythonWindowless = Join-Path $PSScriptRoot '..\task2_page_collection\scrapy\.venv\Scripts\pythonw.exe'
$helperScript = Join-Path $PSScriptRoot 'tools\keep_awake.py'
Start-Process -FilePath $pythonWindowless -ArgumentList @('"' + $helperScript + '"') -WindowStyle Hidden
