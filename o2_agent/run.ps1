$ErrorActionPreference = 'Stop'
$agent = $PSScriptRoot
$root = Split-Path -Parent $agent
$bundledPython = Join-Path $root 'runtime\python.exe'
$python = if (Test-Path -LiteralPath $bundledPython -PathType Leaf) { $bundledPython } else { 'python' }
$env:PYTHONIOENCODING = 'utf-8'
$env:PYTHONNOUSERSITE = '1'
$vendor = Join-Path $agent '.vendor'
if (Test-Path -LiteralPath $vendor -PathType Container) {
    $env:PYTHONPATH = if ($env:PYTHONPATH) { "$vendor;$env:PYTHONPATH" } else { $vendor }
}
$entrypoints = @{
    engine = 'engine.py'
    prepare = 'prepare.py'
    benchmark = 'benchmark.py'
    workbench = 'workbench.py'
    acceptance = 'workbench_acceptance.py'
}
$mode = if ($args.Count) { $args[0] } else { 'workbench' }
if (!$entrypoints.ContainsKey($mode)) {
    throw "Unknown entrypoint $mode"
}
$remaining = @($args | Select-Object -Skip 1)
if ($mode -eq 'workbench' -and ($remaining.Count -eq 0 -or ($remaining.Count -eq 1 -and $remaining[0] -eq '--open-browser'))) {
    $remaining = @('--state', 'o2_agent/workbench-state', '--config', 'o2_agent/runs/release/config/config.json') + $remaining
}
Push-Location $root
try {
    & $python -B (Join-Path $agent $entrypoints[$mode]) @remaining
    exit $LASTEXITCODE
}
finally {
    Pop-Location
}
