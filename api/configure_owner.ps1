$ErrorActionPreference = "Stop"

$ownerEmail = (Read-Host "E-mail do proprietário").Trim().ToLowerInvariant()
if ($ownerEmail -notmatch "^[^@\s]+@[^@\s]+\.[^@\s]+$") {
    throw "O e-mail informado não parece válido."
}

$passwordHash = & python -c "from getpass import getpass; from werkzeug.security import generate_password_hash; p=getpass('Senha do proprietário: '); c=getpass('Confirme a senha: '); print(generate_password_hash(p) if p and p == c else '')"
if ($LASTEXITCODE -ne 0 -or -not $passwordHash) {
    throw "Senha vazia, confirmação diferente ou falha ao gerar o hash. Verifique se o Python e o Werkzeug estão instalados."
}
$passwordHash = ($passwordHash | Out-String).Trim()

$jwtSecret = & python -c "import secrets; print(secrets.token_urlsafe(48))"
if ($LASTEXITCODE -ne 0 -or -not $jwtSecret) {
    throw "Não foi possível gerar a chave JWT."
}
$jwtSecret = ($jwtSecret | Out-String).Trim()

$dotenvPath = Join-Path $PSScriptRoot ".env"
$dotenvLines = @(
    "API_OWNER_EMAIL=$ownerEmail"
    "API_OWNER_PASSWORD_HASH=$passwordHash"
    "API_JWT_SECRET=$jwtSecret"
)
[System.IO.File]::WriteAllLines($dotenvPath, $dotenvLines, [System.Text.Encoding]::ASCII)

$env:API_OWNER_EMAIL = $ownerEmail
$env:API_OWNER_PASSWORD_HASH = $passwordHash
$env:API_JWT_SECRET = $jwtSecret

Write-Host "Configuração salva em api/.env; a senha foi armazenada somente como hash."
Write-Host "Iniciando a API..."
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
