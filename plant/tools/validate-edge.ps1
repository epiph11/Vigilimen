<#
FF-42 and FF-29 in Docker: the edge in the running stack, then a cut between the edge and the broker.

    cd plant
    powershell -ExecutionPolicy Bypass -File tools\validate-edge.ps1                  (5 minute cut, development)
    powershell -ExecutionPolicy Bypass -File tools\validate-edge.ps1 -CutMinutes 60   (the final run, 1 hour)
    powershell -ExecutionPolicy Bypass -File tools\validate-edge.ps1 -SkipCut         (FF-42 only, about 4 minutes)

Does:
  1. local fitness functions (FF-22, FF-29 selftest, FF-39, FF-40, FF-42 selftest), no Docker
  2. build and start the whole stack WITH the FF-26 override (the collector container plays the operator, so the plant can
     be given a START and a vibration spike); the plant link is the embedded one, as in validate-4e.ps1
  3. wait until the edge, the broker and opcua-sup are healthy
  4. FF-42 flow: a throwaway container on net_dmz listens as `consumer` for 25 s and checks the stream the edge really produces
  5. FF-42 isolation: from INSIDE the edge container, what it reaches and what it does not
  6. FF-29 (unless -SkipCut): a recorder container listens for the whole test. After 60 s the edge is DISCONNECTED from net_dmz
     (docker network disconnect). During the cut the plant gets a START and a Spike +8, then Clear all faults. At the end the edge is
     CONNECTED again. Criteria: zero loss, ordered replay, drops counter 0, the spike present, replay source times intact,
     queue drained (scripts\ff29_wan_cut.py verify).
  7. restore the design (stack without the override)
Everything is written to docs\runs\edge-<timestamp>.log; the recording is docs\runs\ff29-<timestamp>\rec.jsonl.

IF ANYTHING FAILS: stop, and write SYMPTOM / CAUSE / FIX in docs\runs\NOTES.md before changing a line. A surprising result:
suspect the instrument first (the scripts), not the edge.
#>
param([int]$CutMinutes = 5, [switch]$SkipCut)
$ErrorActionPreference = 'Continue'
$env:VIGILIMEN_PLC_LINK = 'off'
$env:VIGILIMEN_ALARM_PERSIST = 'off'
$root = (Resolve-Path "$PSScriptRoot\..\..").Path
Set-Location "$root\plant"
$logDir = "$root\docs\runs"
New-Item -ItemType Directory -Force $logDir | Out-Null
$stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
$log = "$logDir\edge-$stamp.log"
Start-Transcript -Path $log | Out-Null

$net = 'vigilimen-plant_net_dmz'
$vol = 'vigilimen-plant_pki_mqtt'
$img = 'vigilimen-plant-pki-init'
$both = @('-f', 'docker-compose.yml', '-f', 'docker-compose.ff26.yml')

function Stop-Here($why) {
    Write-Host ""
    Write-Host "STOPPED: $why"
    Write-Host "Write SYMPTOM / CAUSE / FIX in docs\runs\NOTES.md BEFORE changing anything. Log: $log"
    docker rm -f ff29-recorder 2>$null | Out-Null
    Stop-Transcript | Out-Null
    exit 1
}

# docker cp cannot write into the edge (read-only root, /tmp is a tmpfs): the script goes in through stdin instead.
function Edge-Py([string]$script, [string]$arg) {
    Get-Content -Raw "$root\scripts\$script" | docker exec -i vigilimen-edge python3 - $arg
}

function Run-OnDmz([string]$script, [string[]]$more) {
    $dargs = @('run', '--rm', '--network', $net,
        '--mount', "type=volume,source=$vol,target=/pki/consumer,volume-subpath=consumer,readonly",
        '-v', "$root\scripts:/t:ro", '--entrypoint', 'python3', $img, "/t/$script") + $more
    docker @dargs 2>&1 | ForEach-Object { Write-Host $_ }
    return $LASTEXITCODE
}

Write-Host "== 1. local fitness functions =="
$local = @('ff22_compose_topology.py', 'ff29_wan_cut.py selftest', 'ff39_edge_core.py', 'ff40_edge_source.py', 'ff42_edge_live.py selftest')
foreach ($l in $local) {
    $parts = @($l -split ' ')
    $file = $parts[0]
    $rest = @($parts | Select-Object -Skip 1)
    python "$root\scripts\$file" @rest | Out-Null
    if ($LASTEXITCODE -ne 0) { Stop-Here "$file failed locally. Run it to see why: python scripts\$l" }
    Write-Host "  PASS  $l"
}

Write-Host "`n== 2. build and start (FF-26 override) =="
docker compose @both up -d --build
if ($LASTEXITCODE -ne 0) { Stop-Here "docker compose up failed (read the first error, not the last)" }
docker compose @both ps

Write-Host "`n== 3. wait for health =="
$ok = $false
foreach ($i in 1..60) {
    $s = @('vigilimen-edge', 'vigilimen-broker', 'vigilimen-opcua-sup', 'vigilimen-gateway') | ForEach-Object { (docker inspect -f '{{.State.Health.Status}}' $_ 2>$null) }
    Write-Host "  edge/broker/opcua-sup/gateway: $($s -join ' / ')"
    if (($s | Where-Object { $_ -and $_.Trim() -eq 'healthy' }).Count -eq 4) { $ok = $true; break }
    Start-Sleep -Seconds 4
}
if (-not $ok) { Stop-Here "not healthy after 4 minutes: docker compose logs edge broker opcua-sup --tail 40" }

Write-Host "`n== 3b. the queue left by the previous run drains (a restart with a backlog) =="
$drained = $false
foreach ($i in 1..45) {
    $depth = [int]((Edge-Py 'ff29_wan_cut.py' 'stats' | ConvertFrom-Json).depth)
    Write-Host "  queue depth: $depth"
    if ($depth -le 7) { $drained = $true; break }
    Start-Sleep -Seconds 4
}
if (-not $drained) { Stop-Here "the edge's queue did not drain in 3 minutes: docker logs vigilimen-edge --tail 40 (a stuck publisher shows as a depth that only grows)" }

Write-Host "`n== 4. FF-42 flow (25 s) =="
if ((Run-OnDmz 'ff42_edge_live.py' @('flow', '--seconds', '25')) -ne 0) { Stop-Here "FF-42 flow failed" }

Write-Host "`n== 5. FF-42 isolation (from inside the edge container) =="
Edge-Py 'ff42_edge_live.py' 'isolation' 2>&1 | ForEach-Object { Write-Host $_ }
if ($LASTEXITCODE -ne 0) { Stop-Here "FF-42 isolation failed" }

if ($SkipCut) { Write-Host "`n(-SkipCut: FF-29 not run)" }
else {
    if ($CutMinutes -lt 3) { Stop-Here "-CutMinutes must be at least 3 (the spike and the clear are injected inside the cut)" }
    Write-Host "`n== 6. FF-29: cut between the edge and the broker for $CutMinutes minute(s) =="
    $out = "$logDir\ff29-$stamp"
    New-Item -ItemType Directory -Force $out | Out-Null
    $pre = 60; $post = 150
    $total = $pre + ($CutMinutes * 60) + $post + 60 + 7200     # a safety CEILING only: the recorder stops on the stop file (8 Dec 2026 run: a fixed end closed before the cut did)
    $stop = "$out\stop"
    Remove-Item $stop -ErrorAction SilentlyContinue
    docker rm -f ff29-recorder 2>$null | Out-Null
    docker run -d --name ff29-recorder --network $net `
        --mount "type=volume,source=$vol,target=/pki/consumer,volume-subpath=consumer,readonly" `
        -v "$root\scripts:/t:ro" -v "${out}:/out" --entrypoint python3 $img /t/ff29_wan_cut.py record --out /out/rec.jsonl --seconds $total --stop-file /out/stop | Out-Null
    Write-Host "  recorder started (stops on the stop file after the recovery); $pre s of normal flow first"
    Start-Sleep -Seconds $pre

    $cutStart = [int](docker exec vigilimen-edge date +%s)
    docker network disconnect $net vigilimen-edge
    if ($LASTEXITCODE -ne 0) { Stop-Here "could not disconnect the edge from net_dmz" }
    Write-Host "  CUT at $cutStart (edge disconnected from net_dmz)"
    $clock = [Diagnostics.Stopwatch]::StartNew()

    Start-Sleep -Seconds 60
    Write-Host "  injecting START and Spike +8 (FF-26 phase alarm), then Clear all faults"
    docker cp "$root\scripts\ff26_stack_e2e.py" vigilimen-collector:/tmp/ff26.py | Out-Null
    docker exec -e VIGILIMEN_OPCUA_USER=engineer -e VIGILIMEN_OPCUA_PASSWORD=eng1neer-demo vigilimen-collector python /tmp/ff26.py --phase alarm --expect-link off 2>&1 | ForEach-Object { Write-Host "    $_" }
    $inj1 = $LASTEXITCODE
    Start-Sleep -Seconds 20
    docker exec -e VIGILIMEN_OPCUA_USER=engineer -e VIGILIMEN_OPCUA_PASSWORD=eng1neer-demo vigilimen-collector python /tmp/ff26.py --phase clear 2>&1 | ForEach-Object { Write-Host "    $_" }
    $inj2 = $LASTEXITCODE

    $left = ($CutMinutes * 60) - [int]$clock.Elapsed.TotalSeconds
    if ($left -gt 0) { Write-Host "  waiting $left s more inside the cut (wall clock $(Get-Date -Format 'HH:mm:ss'); do not click in this window)"; Start-Sleep -Seconds $left }
    # read, then reconnect at once, then print: a console that is paused on a Write-Host must not delay the reconnect
    $endStats = Edge-Py 'ff29_wan_cut.py' 'stats'
    $cutEnd = [int](docker exec vigilimen-edge date +%s)
    docker network connect $net vigilimen-edge
    if ($LASTEXITCODE -ne 0) { Stop-Here "could not reconnect the edge to net_dmz: docker network connect $net vigilimen-edge" }
    Write-Host "  queue at the end of the cut: $endStats"
    Write-Host "  RECONNECTED at $cutEnd (wall clock $(Get-Date -Format 'HH:mm:ss')); $post s of recovery"
    $over = ($cutEnd - $cutStart) - ($CutMinutes * 60)
    if ($over -gt 60) { Write-Host "  WARNING: the cut lasted $over s longer than planned ($($cutEnd - $cutStart) s). The run stays valid only if the recorder covers the recovery (verify checks it)." }
    Start-Sleep -Seconds $post
    $stJson = Edge-Py 'ff29_wan_cut.py' 'stats'
    Write-Host "  queue after recovery: $stJson"
    $st = $stJson | ConvertFrom-Json
    $drops = [int]$st.dropped_baseline + [int]$st.dropped_exception
    $depth = [int]$st.depth

    Write-Host "  stopping the recorder (stop file) and waiting for it to finish"
    New-Item -ItemType File -Force $stop | Out-Null
    docker wait ff29-recorder | Out-Null
    docker logs ff29-recorder 2>&1 | Select-Object -Last 4 | ForEach-Object { Write-Host "    $_" }
    docker rm ff29-recorder | Out-Null

    python "$root\scripts\ff29_wan_cut.py" verify --rec "$out\rec.jsonl" --cut-start $cutStart --cut-end $cutEnd --drops $drops --depth-end $depth --expect-spike --min-after ($post - 30)
    $ff29 = $LASTEXITCODE
    if ($inj1 -ne 0 -or $inj2 -ne 0) { Write-Host "  NOTE: the FF-26 injection returned ${inj1} / ${inj2}: the spike check above may fail for that reason, read the lines above first" }
    if ($ff29 -ne 0) { Stop-Here "FF-29 failed (recording: $out\rec.jsonl)" }
}

Write-Host "`n== 7. restore the design (no override) =="
docker compose up -d
Write-Host "`nAutomated part of the edge validation passed. Log: $log"
Stop-Transcript | Out-Null
