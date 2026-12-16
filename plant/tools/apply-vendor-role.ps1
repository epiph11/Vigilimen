<#
Create (or refresh) the vendor's read-only database role on the running historian. ADR-021 point 6.

    cd plant
    powershell -ExecutionPolicy Bypass -File tools\apply-vendor-role.ps1

The password is a lab demo credential (ADR-018), the same value as VIGILIMEN_VENDOR_DB_PASSWORD in docker-compose.yml.
Applied by hand, like historian\migrations\001: the historian runs the init scripts once, on an empty volume.
#>
param([string]$Password = 'v3nd0r-demo')
$ErrorActionPreference = 'Stop'
$root = (Resolve-Path "$PSScriptRoot\..\..").Path
Get-Content "$root\plant\historian\migrations\002_vendor_ro.sql" | docker exec -i vigilimen-historian psql -U vigilimen -d vigilimen -v ON_ERROR_STOP=1 -v "vendor_pw=$Password"
if ($LASTEXITCODE -ne 0) { Write-Host "FAILED: the role was not applied"; exit 1 }
Write-Host "vendor_ro applied. Now: python scripts\ff30c_vendor_role.py"
