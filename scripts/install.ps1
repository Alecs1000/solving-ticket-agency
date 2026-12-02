# SolvingTicketAgency installer for Windows (PowerShell).
# Run from the repo folder:  powershell -ExecutionPolicy Bypass -File scripts\install.ps1
$ErrorActionPreference = "Stop"
Set-Location (Split-Path -Parent $PSScriptRoot)

Write-Host "== SolvingTicketAgency setup ==" -ForegroundColor Cyan

if (-not (Get-Command docker -ErrorAction SilentlyContinue)) {
    Write-Host "Docker Desktop is not installed. Get it from https://www.docker.com/products/docker-desktop/ then run this again." -ForegroundColor Red
    exit 1
}
docker info *> $null
if ($LASTEXITCODE -ne 0) {
    Write-Host "Docker Desktop is installed but not running. Start it, wait for the whale icon, then run this again." -ForegroundColor Red
    exit 1
}

if (-not (Test-Path .env)) {
    Copy-Item .env.example .env
    $bytes = New-Object byte[] 24
    [System.Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($bytes)
    $token = ([Convert]::ToBase64String($bytes)) -replace '[+/=]', ''
    (Get-Content .env) -replace '^DASHBOARD_TOKEN=.*', "DASHBOARD_TOKEN=$token" | Set-Content .env -Encoding utf8
    Write-Host "Created .env (dashboard password generated)." -ForegroundColor Green
}
if (-not (Test-Path config\repos.yaml)) {
    Copy-Item config\repos.example.yaml config\repos.yaml
    Write-Host "Created config\repos.yaml: list your GitHub repos there." -ForegroundColor Green
}
New-Item -ItemType Directory -Force data | Out-Null

$envText = Get-Content .env -Raw
if ($envText -notmatch '(?m)^CLAUDE_CODE_OAUTH_TOKEN=\S' -and $envText -notmatch '(?m)^ANTHROPIC_API_KEY=\S') {
    Write-Host ""
    Write-Host "Claude login missing. On a PC with Claude Code installed run:" -ForegroundColor Yellow
    Write-Host "    claude setup-token" -ForegroundColor Yellow
    Write-Host "and paste the token into .env as CLAUDE_CODE_OAUTH_TOKEN=..." -ForegroundColor Yellow
}
if ($envText -notmatch '(?m)^GH_TOKEN=\S') {
    Write-Host "GH_TOKEN missing in .env: needed to push branches and open pull requests (see README)." -ForegroundColor Yellow
}

Write-Host ""
Write-Host "Building and starting the container (first time takes a few minutes)..."
docker compose up -d --build
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

$token = ((Get-Content .env | Where-Object { $_ -match '^DASHBOARD_TOKEN=' }) -replace '^DASHBOARD_TOKEN=', '')
$port = if ($env:PORT) { $env:PORT } else { "8000" }
Write-Host ""
Write-Host "Running. Dashboard: http://127.0.0.1:$port/dashboard" -ForegroundColor Green
Write-Host "Password (DASHBOARD_TOKEN): $token"
Write-Host "Edit .env or config\repos.yaml, then:  docker compose up -d   to apply."
Start-Process "http://127.0.0.1:$port/dashboard"
