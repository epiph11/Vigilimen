<#
The operator approves one vendor individual for one time-boxed session (ADR-021 point 3).

    cd plant
    powershell -ExecutionPolicy Bypass -File tools\jump-approve.ps1 -Principal vendor-alice -PublicKey C:\path\alice.pub [-Minutes 30]

Signs a certificate for that one principal, valid for -Minutes (default 30, never more than 60), with every extension cleared
(no pty, no forwarding, no agent). Adds the principal to the list jump reads, and appends the approval to
jump\ca\approvals.jsonl. No approval, no certificate, no session.
Prints the path of the certificate: the vendor uses it with their private key (ssh -i key -o CertificateFile=cert ...).
#>
param(
    [Parameter(Mandatory)][string]$Principal,
    [Parameter(Mandatory)][string]$PublicKey,
    [int]$Minutes = 30
)
$ErrorActionPreference = 'Stop'
function Write-Lf([string]$Path, $Lines) {
    # OpenSSH does not trim a CR from a principals line: write LF only, UTF-8 without BOM (PS 5.1 Set-Content/Add-Content do neither)
    $text = ''
    foreach ($l in @($Lines)) { if ($l) { $text += "$l`n" } }
    [System.IO.File]::WriteAllText($Path, $text, (New-Object System.Text.UTF8Encoding $false))
}
if ($Principal -notmatch '^[a-z0-9][a-z0-9._-]{0,31}$') { throw "principal '$Principal' is not valid: lower case, digits, . _ -, at most 32 characters" }
if ($Minutes -lt 1 -or $Minutes -gt 60) { throw 'validity is 1 to 60 minutes (ADR-021 Q3: 30 by default, 60 at most)' }
if (-not (Test-Path $PublicKey)) { throw "public key not found: $PublicKey" }
$jump = (Resolve-Path "$PSScriptRoot\..\jump").Path
$ca = Join-Path $jump 'ca'; $rt = Join-Path $jump 'runtime'
if (-not (Test-Path "$ca\ca")) { throw 'no CA yet: run tools\jump-ca-init.ps1 first' }
$log = "$ca\approvals.jsonl"
$serial = @(Get-Content $log).Count + 1
$keyId = "$Principal-$serial"
$issued = Join-Path $ca 'issued'; New-Item -ItemType Directory -Force -Path $issued | Out-Null
$pub = Join-Path $issued "$keyId.pub"
Copy-Item -Force $PublicKey $pub
& ssh-keygen -q -s "$ca\ca" -I $keyId -n $Principal -z $serial -V "+${Minutes}m" -O clear $pub
if ($LASTEXITCODE -ne 0) { throw 'signing failed' }
$cert = Join-Path $issued "$keyId-cert.pub"
$list = @(Get-Content "$rt\principals" -ErrorAction SilentlyContinue | Where-Object { $_ })
if ($list -notcontains $Principal) { $list += $Principal }
Write-Lf "$rt\principals" $list
$now = [DateTime]::UtcNow
$rec = [ordered]@{ event = 'approve'; time = $now.ToString('o'); principal = $Principal; serial = $serial; key_id = $keyId
                   minutes = $Minutes; expires = $now.AddMinutes($Minutes).ToString('o'); operator = $env:USERNAME } | ConvertTo-Json -Compress
Add-Content -Path $log -Value $rec
Write-Host "Approved $Principal for $Minutes minutes. Certificate: $cert"
Write-Host "Vendor: ssh -p 12222 -i <private key> -o CertificateFile=$cert vendor@127.0.0.1 ""select count(*) from sample"""
