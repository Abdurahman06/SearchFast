$ErrorActionPreference = 'Stop'
$projectRoot = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$workerScript = Join-Path $projectRoot 'tools\run_refresh.py'
$pythonExe = (Get-Command python -ErrorAction Stop).Source
$dataDirectory = Join-Path $projectRoot 'data'
New-Item -ItemType Directory -Path $dataDirectory -Force | Out-Null
$stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
$worker = Start-Process -FilePath $pythonExe -ArgumentList @('-X', 'utf8', ('"' + $workerScript + '"')) -WorkingDirectory $projectRoot -WindowStyle Hidden -RedirectStandardOutput (Join-Path $dataDirectory "refresh-$stamp.out.log") -RedirectStandardError (Join-Path $dataDirectory "refresh-$stamp.err.log") -PassThru
Write-Output "SearchFast refresh worker PID: $($worker.Id). Status: http://127.0.0.1:8765/api/catalog-maintenance"
