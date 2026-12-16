$ErrorActionPreference = 'Stop'
$pdiHome = 'D:\download\pdi-ce-11.0.0.0-SNAPSHOT\data-integration'
$env:PENTAHO_JAVA_HOME = 'C:\Program Files\Eclipse Adoptium\jdk-17.0.20.101-hotspot'
$env:KETTLE_HOME = Join-Path $PSScriptRoot 'output\pdi_home'
$env:PENTAHO_METASTORE_FOLDER = Join-Path $env:KETTLE_HOME 'metastore'
$env:PYTHONUTF8 = '1'
New-Item -ItemType Directory -Force -Path $env:KETTLE_HOME,$env:PENTAHO_METASTORE_FOLDER | Out-Null
# Deliberately visible: this script is a user-invoked interactive Spoon launcher.
Start-Process -FilePath (Join-Path $pdiHome 'Spoon.bat') -WorkingDirectory $pdiHome -WindowStyle Normal
Write-Host 'For full extraction, open:' (Join-Path $PSScriptRoot 'etl\task3_full_v6.kjb')
