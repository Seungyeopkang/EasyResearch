$ErrorActionPreference = 'Stop'
$image = 'easyresearch/research-cpu:torch-2.10.0'
$context = Join-Path $PSScriptRoot 'research-runtime'
docker build --tag $image $context
if ($LASTEXITCODE) { throw "Docker research runtime build failed ($LASTEXITCODE)." }
$digest = docker image inspect $image --format '{{.Id}}'
if ($LASTEXITCODE -or $digest -notmatch '^sha256:[0-9a-f]{64}$') {
    throw 'The local research image did not return an immutable image ID.'
}
$settings = Join-Path (Split-Path -Parent $PSScriptRoot) '.env.research-runtime.json'
$json = @{ image_digest = $digest; name = 'PyTorch 2.10.0 CPU' } | ConvertTo-Json -Compress
[IO.File]::WriteAllText($settings, $json, (New-Object Text.UTF8Encoding($false)))
Write-Output "EasyResearch CPU runtime ready. $digest"
