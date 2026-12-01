$ErrorActionPreference = "Stop"

if (-not (Get-Command docker -ErrorAction SilentlyContinue)) {
    throw "Docker CLI is required."
}
docker info --format '{{.ServerVersion}}' | Out-Null
if ($LASTEXITCODE -ne 0) {
    throw "Docker Engine is unavailable. Start Docker Desktop and retry."
}

$env:PDF_MONGO_ISOLATION_LAB = "1"
$python = Get-Command python -ErrorAction SilentlyContinue
if ($python) {
    & $python.Source -m pytest -q tests/test_mongo_isolation_lab.py -m mongo_isolation
} elseif (Test-Path ".\.venv\Scripts\python.exe") {
    & ".\.venv\Scripts\python.exe" -m pytest -q tests/test_mongo_isolation_lab.py -m mongo_isolation
} else {
    throw "Python 3.12+ is required (activate the project virtual environment)."
}
if ($LASTEXITCODE -ne 0) {
    exit $LASTEXITCODE
}
