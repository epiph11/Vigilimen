<#
FF-20, SBOM and scan half: one SBOM (CycloneDX) and one vulnerability report per image the stack runs.

    cd plant
    powershell -ExecutionPolicy Bypass -File tools\sbom-scan.ps1

Needs Docker, Internet (Trivy downloads its vulnerability database, about a minute the first time) and the stack's images built.
Tools run as containers (anchore/syft, aquasec/trivy), reading the images through the Docker socket: nothing is installed on the PC.

WHAT IT DOES
  For every distinct image of a running vigilimen-* container it writes, under docs\sbom\<timestamp>\:
    <image>.cdx.json    the SBOM: every package actually installed in the image (the OS, pip and npm packages, with versions).
                        This is what records the TRANSITIVE dependencies that FF-20's static check cannot lock.
    <image>.scan.json   Trivy's report: known vulnerabilities rated HIGH or CRITICAL
    summary.txt         one line per image: packages, HIGH, CRITICAL, how many of them have a fixed version
  The two tool images and their digests are written in the summary, so the run can be repeated with the same tools.

WHAT IT DOES NOT DO
  - It does NOT fail on vulnerabilities. This is the first run: the numbers are the finding. The policy (which severity blocks,
    who accepts a risk and for how long) is a decision for the maintainer, to write down after reading the first summary.
  - openplc:v3 is scanned like the others, but it is built by hand (ADR-015) and the repository cannot rebuild it.
  - A scan finds KNOWN vulnerabilities in what the SBOM lists. A clean scan is not a proof of safety, and the base images carry
    OS packages the plant never uses: read the numbers with that in mind.

IF ANYTHING FAILS: stop, and write SYMPTOM / CAUSE / FIX in docs\runs\NOTES.md before changing a line.
A surprising result: suspect the instrument first (this script, the tool images, the socket mount).
#>
$ErrorActionPreference = 'Continue'
$root = (Resolve-Path "$PSScriptRoot\..\..").Path
Set-Location "$root\plant"
$stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
$out = "$root\docs\sbom\$stamp"
New-Item -ItemType Directory -Force $out | Out-Null
$syftImg = 'anchore/syft:latest'
$trivyImg = 'aquasec/trivy:latest'
$fail = 0

Write-Host "FF-20 SBOM and scan -> $out`n"

# the images of the running stack, each once
$images = @((docker ps --format '{{.Names}}') -split "`n" | ForEach-Object { $_.Trim() } | Where-Object { $_ -like 'vigilimen-*' } |
    ForEach-Object { (docker inspect $_ | ConvertFrom-Json).Config.Image } | Sort-Object -Unique)
if (-not $images.Count) { Write-Host "No vigilimen container is running: docker compose up -d first. Not a result."; exit 1 }

# the tools: pulled now, and their digests recorded (a moving tag is exactly what FF-20 is about)
$toolInfo = @()
foreach ($t in $syftImg, $trivyImg) {
    docker pull $t | Out-Null
    if ($LASTEXITCODE -ne 0) { Write-Host "  FAIL  cannot pull $t"; exit 1 }
    $rd = @((docker inspect $t | ConvertFrom-Json).RepoDigests) -join ', '
    $toolInfo += "$t -> $rd"
    Write-Host "  tool $t -> $rd"
}

$rows = @()
foreach ($img in $images) {
    $safe = ($img -replace '[^A-Za-z0-9._-]', '_')
    if ($safe.Length -gt 80) { $safe = $safe.Substring(0, 80) }
    Write-Host "`n== $img"
    docker run --rm -v /var/run/docker.sock:/var/run/docker.sock -v "${out}:/out" $syftImg "docker:$img" -o "cyclonedx-json=/out/$safe.cdx.json" 2>&1 | Select-Object -Last 2 | ForEach-Object { Write-Host "  syft: $_" }
    if (-not (Test-Path "$out\$safe.cdx.json")) { Write-Host "  FAIL  no SBOM written for $img"; $fail++; continue }
    docker run --rm -v /var/run/docker.sock:/var/run/docker.sock -v "${out}:/out" -v vigilimen-trivy-cache:/root/.cache $trivyImg image --quiet --severity HIGH,CRITICAL --format json --output "/out/$safe.scan.json" $img 2>&1 | Select-Object -Last 2 | ForEach-Object { Write-Host "  trivy: $_" }
    if (-not (Test-Path "$out\$safe.scan.json")) { Write-Host "  FAIL  no scan report for $img"; $fail++; continue }
    $sbom = Get-Content "$out\$safe.cdx.json" -Raw | ConvertFrom-Json
    $scan = Get-Content "$out\$safe.scan.json" -Raw | ConvertFrom-Json
    $v = @($scan.Results | ForEach-Object { $_.Vulnerabilities } | Where-Object { $_ })
    $crit = @($v | Where-Object { $_.Severity -eq 'CRITICAL' }).Count
    $high = @($v | Where-Object { $_.Severity -eq 'HIGH' }).Count
    $fixed = @($v | Where-Object { $_.FixedVersion }).Count
    # syft also lists every FILE it catalogued as a component (about 95% of them): count packages only (9 Dec: 2798 'packages' were 108)
    $pk = @($sbom.components | Where-Object { $_.type -ne 'file' }).Count
    $fl = @($sbom.components | Where-Object { $_.type -eq 'file' }).Count
    $rows += [pscustomobject]@{ Image = $img; Packages = $pk; Files = $fl; Critical = $crit; High = $high; WithFix = $fixed }
    Write-Host ("  {0} packages (+{1} file entries), {2} CRITICAL, {3} HIGH ({4} with a fixed version)" -f $pk, $fl, $crit, $high, $fixed)
}

$summary = "$out\summary.txt"
$lines = $rows | ForEach-Object { "{0,5} pkgs {1,5} CRIT {2,4} HIGH {3,4} fixable   {4}" -f $_.Packages, $_.Critical, $_.High, $_.WithFix, $_.Image }
@("FF-20 SBOM and scan, $stamp", "tools:") + ($toolInfo | ForEach-Object { "  $_" }) + @("") + $lines | Set-Content -Path $summary -Encoding ASCII
Write-Host "`n--- summary (packages exclude file entries) ---"
$lines | ForEach-Object { Write-Host $_ }
Write-Host "Written: $summary"
if ($fail) { Write-Host "`n$fail image(s) without a complete SBOM or scan. Not a complete result."; exit 1 }
Write-Host "`nSBOM and scan done for $($rows.Count) images. Nothing is blocked by this script: read the numbers, then write the policy."
exit 0
