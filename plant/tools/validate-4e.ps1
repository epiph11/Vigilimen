<#
Acceptance test 4e on the EMBEDDED model (no PLC link, no alarm persistence): the baseline the PLC mode is compared against.

The compose default is the PLC link since 26 Oct 2026, so this script opts out for itself (VIGILIMEN_PLC_LINK=off and
VIGILIMEN_ALARM_PERSIST=off, set for this process only). The containers stay in the embedded mode afterwards; to go back:
    Remove-Item Env:VIGILIMEN_PLC_LINK -ErrorAction SilentlyContinue ; docker compose up -d   (in a new PowerShell window)

    cd plant
    powershell -ExecutionPolicy Bypass -File tools\validate-4e.ps1

Does, in order: local fitness functions -> build gateway + collector -> up -> wait for
health -> FF-26 (STOP, clear, START, Spike +8, timed alarm row, Clear all faults) ->
last alarm_event rows -> the FUXA checklist you do by hand.

IF ANYTHING FAILS: stop. Open docs\runs\NOTES.md and write SYMPTOM, CAUSE, FIX
(in that order, before you change a line). The transcript of this run is in
docs\runs\4e-<timestamp>.log. A programme that records what its own checks caught is
worth more than one that shows a green tick of unknown provenance.
#>
$ErrorActionPreference = 'Continue'
$env:VIGILIMEN_PLC_LINK = 'off'
$env:VIGILIMEN_ALARM_PERSIST = 'off'
$root = (Resolve-Path "$PSScriptRoot\..\..").Path
Set-Location "$root\plant"
$logDir = "$root\docs\runs"
New-Item -ItemType Directory -Force $logDir | Out-Null
$log = "$logDir\4e-$(Get-Date -Format 'yyyyMMdd-HHmmss').log"
Start-Transcript -Path $log | Out-Null

function Stop-Here($why) {
    Write-Host ""
    Write-Host "STOPPED: $why"
    Write-Host "Write SYMPTOM / CAUSE / FIX in docs\runs\NOTES.md BEFORE changing anything. Log: $log"
    Stop-Transcript | Out-Null
    exit 1
}

Write-Host "== 1. local fitness functions =="
if (Get-Command python -ErrorAction SilentlyContinue) {
    foreach ($ff in 'ff07_alarm_state_model', 'ff21_safety_st_static', 'ff22_compose_topology', 'ff23_plc_io_map', 'ff24_gateway_plc_link', 'ff25_alarm_persistence', 'ff31_cell_door', 'ff33_opcua_sup_readonly') {
        python "$root\scripts\$ff.py" | Out-Null
        if ($LASTEXITCODE -ne 0) { Stop-Here "$ff failed locally. Run it to see why: python scripts\$ff.py" }
        Write-Host "  PASS  $ff"
    }
    python "$root\scripts\ff35_secure_channel.py" --static-only | Out-Null
    if ($LASTEXITCODE -ne 0) { Stop-Here "ff35_secure_channel (static) failed locally. Run it to see why: python scripts\ff35_secure_channel.py --static-only" }
    Write-Host "  PASS  ff35_secure_channel (static)"
} else { Write-Host "  (python not on PATH: skipped)" }

Write-Host "`n== 2. build pki-init, gateway, fw-cell, opcua-sup, collector, scada =="
docker compose build pki-init gateway fw-cell opcua-sup collector scada
if ($LASTEXITCODE -ne 0) { Stop-Here "docker compose build failed (read the first error above, not the last)" }

Write-Host "`n== 3. up (FF-26 override: F9 source = collector, ADR-023) =="
docker compose -f docker-compose.yml -f docker-compose.ff26.yml up -d
if ($LASTEXITCODE -ne 0) { Stop-Here "docker compose up failed" }
docker compose ps

Write-Host "`n== 4. wait for health (gateway opens a real authenticated OPC UA session) =="
$healthy = $false
foreach ($i in 1..45) {
    $g = (docker inspect -f '{{.State.Health.Status}}' vigilimen-gateway).Trim()
    $h = (docker inspect -f '{{.State.Health.Status}}' vigilimen-historian).Trim()
    $f = (docker inspect -f '{{.State.Health.Status}}' vigilimen-fw-cell).Trim()
    $o = (docker inspect -f '{{.State.Health.Status}}' vigilimen-opcua-sup).Trim()
    Write-Host "  gateway=$g fw-cell=$f opcua-sup=$o historian=$h"
    if ($g -eq 'healthy' -and $f -eq 'healthy' -and $o -eq 'healthy' -and $h -eq 'healthy') { $healthy = $true; break }
    Start-Sleep -Seconds 4
}
if (-not $healthy) { Stop-Here "a service is not healthy after 3 minutes: docker compose logs fw-cell opcua-sup gateway --tail 40" }

Write-Host "`n== 4b. FF-35: the OPC UA secure channel is enforced, from inside the stack (ADR-023 point 7) =="
docker cp "$root\scripts\ff35_secure_channel.py" vigilimen-collector:/tmp/ff35.py | Out-Null
docker cp "$root\plant\pki\opcuapki.py" vigilimen-collector:/tmp/opcuapki.py | Out-Null
docker exec vigilimen-collector python3 /tmp/ff35.py --live-only --url opc.tcp://opcua-sup:4840/vigilimen/conv001/ --identity collector --peer opcua-sup --user historian --password h1st0r1an-demo 2>&1 | ForEach-Object { Write-Host $_ }
if ($LASTEXITCODE -ne 0) { Stop-Here "FF-35 failed against opcua-sup" }
docker cp "$root\scripts\ff35_secure_channel.py" vigilimen-gateway:/tmp/ff35.py | Out-Null
docker cp "$root\plant\pki\opcuapki.py" vigilimen-gateway:/tmp/opcuapki.py | Out-Null
docker exec vigilimen-gateway python3 /tmp/ff35.py --live-only --url opc.tcp://127.0.0.1:4840/vigilimen/conv001/ --identity gateway-local --peer gateway --user engineer --password eng1neer-demo --writable 2>&1 | ForEach-Object { Write-Host $_ }
if ($LASTEXITCODE -ne 0) { Stop-Here "FF-35 failed against the gateway" }

Write-Host "`n== 5. the gateway built from THIS tree has the Fault* nodes (the 25/10 trap: an old image has none) =="
docker compose logs gateway fw-cell opcua-sup --tail 5 2>&1 | ForEach-Object { Write-Host $_ }
Start-Sleep -Seconds 5

Write-Host "`n== 6. FF-26: START, Spike +8, timed alarm row, Clear all faults =="
docker cp "$root\scripts\ff26_stack_e2e.py" vigilimen-collector:/tmp/ff26.py
docker exec -e VIGILIMEN_OPCUA_USER=engineer -e VIGILIMEN_OPCUA_PASSWORD=eng1neer-demo vigilimen-collector python /tmp/ff26.py --phase all --expect-link off 2>&1 | ForEach-Object { Write-Host $_ }
$ff26 = $LASTEXITCODE

Write-Host "`n== 7. last alarm_event rows =="
docker exec vigilimen-historian psql -U vigilimen -d vigilimen -c "SELECT event_id, ts, condition, from_state, to_state FROM alarm_event ORDER BY event_id DESC LIMIT 6;" 2>&1 | ForEach-Object { Write-Host $_ }

Write-Host @"

== 8. FUXA, by hand (this part cannot be scripted) ==
  a. http://localhost:1881 -> gear (top right) -> Project -> Import
     plant\scada\project\vigilimen-conv001.fuxa.json   (REPLACES the whole project)
  b. Connections -> CONV-001 (read) and CONV-001 (command): set the credentials (read: scada / sc4da-demo, command: engineer / eng1neer-demo)
     AND the security: Security mode = Sign & Encrypt, Security policy = Basic256Sha256 (ADR-023 point 7; FUXA stores it with the credentials).
  c. START: Running lamp green, belt speed rises to 2.5 m/s (immediately: no PLC in the loop yet).
  d. 'Spike vibration +8': vibration lamp red within 2 s. Then re-run step 7 above for the row.
  e. 'Clear all faults': the lamp clears and the row goes UNACK -> RTN_UNACK.
Write down anything that differs from c-e. Do not fix it first.
"@

Write-Host "`n== restore the design: F9 source back to scada (FUXA) =="
docker compose up -d

Stop-Transcript | Out-Null
if ($ff26 -ne 0) { Write-Host "FF-26 FAILED. Log: $log"; exit 1 }
Write-Host "Automated part of 4e passed. Now do step 8 by hand. Log: $log"
