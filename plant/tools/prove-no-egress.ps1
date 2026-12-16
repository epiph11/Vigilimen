<#
FF-04, live half: no OT container has an Internet route, tested against the running stack.

    cd plant
    powershell -ExecutionPolicy Bypass -File tools\prove-no-egress.ps1

Needs the stack up (docker compose up -d). The static half is scripts\ff04_ot_no_internet.py (run first here).

WHAT IT DOES
  1. Positive control FIRST: a throwaway container on Docker's default bridge (which IS routable) must reach
     1.1.1.1:443. If it cannot (PC offline, firewall), every later UNREACHABLE would prove nothing: the script
     says INCONCLUSIVE and stops. It never turns a broken probe into a pass.
  2. For every running OT container (everything except the DMZ broker): the probe is run from a throwaway container that
     SHARES that container's network namespace (--network container:<name>): same interfaces and routes, nothing copied
     into the target (the edge is read_only), no new member on any network (so net_safety keeps its one member). By IP
     address (no DNS), to 1.1.1.1:443 and 8.8.8.8:53. UNREACHABLE is the pass. REFUSED, or any empty or unknown answer,
     is a FAIL: an answer from the far side means a route exists (same rule as prove-isolation.ps1).
  3. For every internal OT network except net_safety: a throwaway container attached to it runs the probe.
  4. Names what it did not test.

WHAT IT DOES NOT SAY. The DMZ broker is on net_hostleg, an ordinary bridge (lab artifice): it has a route and is not
tested here. This is a virtual bench: Docker's `internal` flag is what is being tested, not a real firewall.

IF ANYTHING FAILS: stop, and write SYMPTOM / CAUSE / FIX in docs\runs\NOTES.md before changing a line.
A surprising result: suspect the instrument first (this script, tcp_probe.py).
#>
$ErrorActionPreference = 'Continue'
$here = $PSScriptRoot
$root = (Resolve-Path "$here\..\..").Path
Set-Location "$root\plant"
$logDir = "$root\docs\runs"
New-Item -ItemType Directory -Force $logDir | Out-Null
$log = "$logDir\egress-$(Get-Date -Format 'yyyyMMdd-HHmmss').log"
Start-Transcript -Path $log | Out-Null
$fail = 0
$targets = @(@('1.1.1.1', 443), @('8.8.8.8', 53))
function Result($ok, $text) { if ($ok) { Write-Host "  PASS  $text" } else { Write-Host "  FAIL  $text"; $script:fail++ } }
function Finish($code) { Stop-Transcript | Out-Null; exit $code }

Write-Host "FF-04 live: no OT container has an Internet route`n"

Write-Host "static half"
python "$root\scripts\ff04_ot_no_internet.py" | Out-Null
Result ($LASTEXITCODE -eq 0) "scripts\ff04_ot_no_internet.py"

# an image that has python3: the gateway's. Found by JSON, not a Go template (PowerShell 5.1 strips inner quotes).
$img = (docker inspect vigilimen-gateway | ConvertFrom-Json).Image
if (-not $img) { Write-Host "Cannot find the gateway image: is the stack up? Not a result."; Finish 1 }

function Probe-Throwaway($network, $ip, $port) {
    # create, copy the probe in, start, read the one word, remove. No quoting of inline code anywhere.
    $id = (docker create --network $network --entrypoint python3 $img /tmp/tcp_probe.py $ip $port) 2>$null
    if (-not $id) { return 'NOCREATE' }
    docker cp "$here\tcp_probe.py" "${id}:/tmp/tcp_probe.py" | Out-Null
    $out = (docker start -a $id 2>&1) -join ' '
    docker rm -f $id | Out-Null
    return $out
}

Write-Host "`n1. positive control (default bridge is routable: the probe MUST say CONNECTED)"
$pc = Probe-Throwaway 'bridge' '1.1.1.1' 443
Write-Host "  default bridge -> 1.1.1.1:443 -> $pc"
if ($pc -notlike 'CONNECTED*') {
    Write-Host "`nINCONCLUSIVE: the probe cannot reach the Internet even from a routable network (offline PC or firewall)."
    Write-Host "No 'UNREACHABLE' below could be believed. This is not a pass. Fix the PC's connection and run again."
    Finish 2
}
Result $true "positive control: the probe can say CONNECTED to the Internet from a routable network"

Write-Host "`n2. from inside each running OT container's network stack (by IP)"
# Nothing is copied into the container under test (the edge is read_only: `docker cp` into it fails, 9 Dec, NOTES.md).
# A throwaway container sharing its network namespace has the same interfaces and routes, and joins no network.
$names = @((docker ps --format '{{.Names}}') -split "`n" | ForEach-Object { $_.Trim() } | Where-Object { $_ -like 'vigilimen-*' -and $_ -ne 'vigilimen-broker' -and $_ -ne 'vigilimen-jump' })
foreach ($n in $names) {
    foreach ($t in $targets) {
        $r = Probe-Throwaway "container:$n" $t[0] $t[1]
        Result ($r -like 'UNREACHABLE*') "$n -> $($t[0]):$($t[1]) -> $r"
    }
}
if ($names.Count -lt 9) { Write-Host "  WARNING: only $($names.Count) OT containers are running (expected 9): is the stack up?" }

Write-Host "`n3. through each internal OT network (a throwaway container attached to it)"
foreach ($net in 'net_control', 'net_supervisory', 'net_edgelink', 'net_dmz', 'net_remote_historian') {
    foreach ($t in $targets) {
        $r = Probe-Throwaway "vigilimen-plant_$net" $t[0] $t[1]
        Result ($r -like 'UNREACHABLE*') "throwaway on $net -> $($t[0]):$($t[1]) -> $r"
    }
}

Write-Host "`n4. not tested either way"
Write-Host "  net_safety : no throwaway attached to it (exactly one member, prove-isolation.ps1); its container is tested in step 2"
Write-Host "  vigilimen-broker, vigilimen-jump : DMZ, on net_hostleg (ordinary bridge, lab artifice): have a route, out of scope (jump only when started with --profile remote)"

if ($fail -gt 0) { Write-Host "`nNO-EGRESS NOT PROVEN ($fail failed). Do not 'fix' it: write symptom, cause, fix in the log first."; Finish 1 }
Write-Host "`nFF-04 live pass: with the positive control reaching the Internet, no OT container and no internal OT network reached it."
Write-Host "Log: $log"
Finish 0
