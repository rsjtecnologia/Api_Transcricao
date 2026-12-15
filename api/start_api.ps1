$ErrorActionPreference = "Stop"

if (-not (Test-Path (Join-Path $PSScriptRoot ".env"))) {
    throw "Crie api/.env a partir de api/.env.example e configure as credenciais antes de iniciar."
}

Push-Location $PSScriptRoot
try {
    & python app.py
    if ($LASTEXITCODE -ne 0) {
        throw "A API encerrou com código $LASTEXITCODE."
    }
}
finally {
    Pop-Location
}
