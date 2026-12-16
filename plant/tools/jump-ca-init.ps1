<#
Prepare vendor access (ADR-021, Q2): the signing key stays HERE, on the host; jump only ever sees the public half.

    cd plant
    powershell -ExecutionPolicy Bypass -File tools\jump-ca-init.ps1

Creates, if missing (never overwrites):
  jump\ca\ca, ca.pub     the certificate authority key pair (lab: no passphrase; a real one lives in an HSM or a vault)
  jump\ca\approvals.jsonl  the append-only record of approvals and endings
  jump\runtime\ca.pub    what jump trusts
  jump\runtime\principals  the individuals who may hold a certificate, one per line (empty at first)
  jump\runtime\revoked.krl  the revocation list (empty at first)
Both folders are in .gitignore. jump mounts runtime\ read-only: it can verify, it can never sign.
#>
$ErrorActionPreference = 'Stop'
$jump = (Resolve-Path "$PSScriptRoot\..\jump").Path
$ca = Join-Path $jump 'ca'
$rt = Join-Path $jump 'runtime'
New-Item -ItemType Directory -Force -Path $ca, $rt | Out-Null
if (-not (Test-Path "$ca\ca")) {
    & ssh-keygen -q -t ed25519 -N '""' -C 'vigilimen-lab-vendor-ca' -f "$ca\ca"
    if ($LASTEXITCODE -ne 0) { throw 'ssh-keygen failed (is the OpenSSH client installed?)' }
    Write-Host 'CA key pair created.'
} else { Write-Host 'CA key pair already there, kept.' }
Copy-Item -Force "$ca\ca.pub" "$rt\ca.pub"
if (-not (Test-Path "$rt\principals")) { New-Item -ItemType File -Path "$rt\principals" | Out-Null }
if (-not (Test-Path "$rt\revoked.krl")) {
    & ssh-keygen -k -f "$rt\revoked.krl" | Out-Null
    if ($LASTEXITCODE -ne 0) { throw 'could not create the revocation list' }
}
if (-not (Test-Path "$ca\approvals.jsonl")) { New-Item -ItemType File -Path "$ca\approvals.jsonl" | Out-Null }
Write-Host "Ready. Next: docker compose --profile remote up -d --build jump jump-recorder   (from plant\)"
