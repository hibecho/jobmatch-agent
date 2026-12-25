param([switch]$Hybrid, [switch]$UseModel, [string]$Database = "storage/demo.db")
$ErrorActionPreference = "Stop"
Set-Location (Split-Path $PSScriptRoot -Parent)
$python = Join-Path (Get-Location) ".venv\Scripts\python.exe"
if (!(Test-Path -LiteralPath $python)) { throw "Create the .venv environment first." }
$env:JOBMATCH_DB = $Database
$env:JOBMATCH_MODE = if ($Hybrid) {"hybrid"} else {"keyword"}
$env:JOBMATCH_LLM = if ($UseModel) {"1"} else {"0"}
$env:HF_HUB_OFFLINE = "1"
$env:ANONYMIZED_TELEMETRY = "False"
if (!(Test-Path -LiteralPath $Database)) {
    if ($Database -ne "storage/demo.db") { throw "Import your selected snapshot first." }
    New-Item -ItemType Directory -Path storage -Force | Out-Null
    & $python -m app.jobs evaluation/sample_jobs.json $Database
    if ($LASTEXITCODE -ne 0) {throw "Sample import failed."}
}
& $python -m uvicorn app.job_api:local --factory --host 127.0.0.1 --port 8011
