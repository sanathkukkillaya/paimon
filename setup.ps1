# Run from the project root:
#   powershell -ExecutionPolicy Bypass -File .\setup.ps1                 (standard)
#   powershell -ExecutionPolicy Bypass -File .\setup.ps1 -LocalWhisper   (also installs offline speech-to-text)
param([switch]$LocalWhisper)
$ErrorActionPreference = "Stop"
if (-not (Test-Path venv)) { python -m venv venv }
$py = ".\venv\Scripts\python.exe"
& $py -m pip install --upgrade pip
& $py -m pip install -r requirements.txt
if ($LocalWhisper) { & $py -m pip install -r requirements-local-whisper.txt }
if (-not (Test-Path .env)) { Copy-Item .env.example .env; Write-Host "Created .env - set LLM_MODEL in it." }
Write-Host "Done. Start PAIMON with:  .\run.bat   (or .\run.bat --voice / --tray / --service)"
