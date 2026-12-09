<#
Find the digest of every image FF-20 wants pinned, from the registry, on THIS machine.

    cd plant
    powershell -ExecutionPolicy Bypass -File tools\resolve-digests.ps1

Needs Docker and Internet. For each reference printed by `python scripts\pin_images.py --list` it runs `docker pull`
and reads the digest of the image index from `RepoDigests`, then writes plant\image-digests.json (commit it: it is the
record of what was pinned, and when). It does not edit any Dockerfile: run `python scripts\pin_images.py
plant\image-digests.json` next, read `git diff plant/`, then rebuild and re-run the validations.

Pinning today's digest freezes TODAY's content of each tag. It may differ from the image you built with last month; that is
exactly what a moving tag does, and why the rebuild and the validations must be run after pinning.
#>
$ErrorActionPreference = 'Continue'
$root = (Resolve-Path "$PSScriptRoot\..\..").Path
$refs = @(python "$root\scripts\pin_images.py" --list | Where-Object { $_.Trim() })
if (-not $refs.Count) { Write-Host "Nothing to resolve: no unpinned image."; exit 0 }
$out = "$root\plant\image-digests.json"
$map = [ordered]@{}
# keep what is already recorded: this file is the record of everything pinned, not only of this run
if (Test-Path $out) {
    $old = Get-Content $out -Raw | ConvertFrom-Json
    foreach ($p in $old.PSObject.Properties) { $map[$p.Name] = $p.Value }
}
$fail = 0
foreach ($ref in $refs) {
    Write-Host "pulling $ref"
    docker pull $ref | Out-Null
    if ($LASTEXITCODE -ne 0) { Write-Host "  FAIL  cannot pull $ref"; $fail++; continue }
    $repo = $ref.Split(':')[0]
    $rd = @((docker inspect $ref | ConvertFrom-Json).RepoDigests)
    $hit = $rd | Where-Object { $_ -like "$repo@sha256:*" -or $_ -like "docker.io/$repo@sha256:*" -or $_ -like "*/$repo@sha256:*" } | Select-Object -First 1
    if (-not $hit) { Write-Host "  FAIL  no RepoDigest for $ref (got: $($rd -join ', '))"; $fail++; continue }
    $d = $hit.Substring($hit.IndexOf('@') + 1)
    Write-Host "  $ref -> $d"
    $map[$ref] = $d
}
if ($fail) { Write-Host "`n$fail reference(s) could not be resolved. Nothing written."; exit 1 }
($map | ConvertTo-Json) | Set-Content -Path $out -Encoding ASCII
Write-Host "`nWrote $out"
Write-Host "Next: python scripts\pin_images.py plant\image-digests.json ; git diff plant/ ; docker compose build ; then the validations."
