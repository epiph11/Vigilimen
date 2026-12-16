<#
The operator ends a vendor's access now (ADR-021 point 7): kills their live session and revokes the certificate.

    cd plant
    powershell -ExecutionPolicy Bypass -File tools\jump-end.ps1 -Principal vendor-alice -Certificate jump\ca\issued\vendor-alice-1-cert.pub

1. the certificate goes on the revocation list jump reads, so a reconnection with it is refused;
2. the principal leaves the list, so a new certificate for them needs a new approval;
3. every live session of that principal on jump receives SIGTERM: the wrapper kills psql, writes "terminated by the operator" in
   the recording and exits;
4. the ending is appended to jump\ca\approvals.jsonl.
#>
param(
    [Parameter(Mandatory)][string]$Principal,
    [Parameter(Mandatory)][string]$Certificate
)
$ErrorActionPreference = 'Stop'
function Write-Lf([string]$Path, $Lines) {
    # OpenSSH does not trim a CR from a principals line: write LF only, UTF-8 without BOM (PS 5.1 Set-Content/Add-Content do neither)
    $text = ''
    foreach ($l in @($Lines)) { if ($l) { $text += "$l`n" } }
    [System.IO.File]::WriteAllText($Path, $text, (New-Object System.Text.UTF8Encoding $false))
}
if ($Principal -notmatch '^[a-z0-9][a-z0-9._-]{0,31}$') { throw "principal '$Principal' is not valid" }
if (-not (Test-Path $Certificate)) { throw "certificate not found: $Certificate" }
$jump = (Resolve-Path "$PSScriptRoot\..\jump").Path
$ca = Join-Path $jump 'ca'; $rt = Join-Path $jump 'runtime'
& ssh-keygen -k -u -f "$rt\revoked.krl" -s "$rt\ca.pub" $Certificate
if ($LASTEXITCODE -ne 0) { throw 'could not revoke the certificate' }
$list = @(Get-Content "$rt\principals" -ErrorAction SilentlyContinue) | Where-Object { $_ -and $_ -ne $Principal }
Write-Lf "$rt\principals" $list
$sh = 'n=0; for f in /tmp/sess/' + $Principal + '.*; do [ -e "$f" ] || continue; kill -TERM "${f##*.}" && n=$((n+1)); done; echo "$n"'
$killed = (docker exec vigilimen-jump sh -c $sh 2>$null | Select-Object -Last 1)
if (-not $killed) { $killed = '0 (jump not running?)' }
$rec = [ordered]@{ event = 'end'; time = [DateTime]::UtcNow.ToString('o'); principal = $Principal; certificate = (Split-Path $Certificate -Leaf)
                   sessions_killed = "$killed"; operator = $env:USERNAME } | ConvertTo-Json -Compress
Add-Content -Path "$ca\approvals.jsonl" -Value $rec
Write-Host "Ended: certificate revoked, $Principal removed from the list, live sessions signalled: $killed"
