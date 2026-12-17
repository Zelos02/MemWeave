[CmdletBinding()]
param(
    [string]$Project,
    [string]$Clients,
    [string]$Wheelhouse,
    [string]$Python,
    [string]$ModelDir,
    [string]$HfMirror,
    [string]$ModelSource,
    [string]$Preset,
    [string]$Mode,
    [switch]$FastOnly,
    [switch]$Replace,
    [switch]$Yes,
    [switch]$Apply,
    [switch]$NoSetup
)

$ErrorActionPreference = 'Stop'
$installer = Join-Path $PSScriptRoot '_install.py'
$options = @()
$names = @{ ModelDir = 'model-dir'; HfMirror = 'hf-mirror'; ModelSource = 'model-source' }
foreach ($key in 'Project', 'Clients', 'Wheelhouse', 'ModelDir', 'HfMirror', 'ModelSource', 'Preset', 'Mode') {
    if ($PSBoundParameters.ContainsKey($key)) {
        if (-not $PSBoundParameters[$key]) { throw "Missing value for -$key" }
        $flag = if ($names.ContainsKey($key)) { $names[$key] } else { $key.ToLowerInvariant() }
        $options += '--' + $flag + '=' + $PSBoundParameters[$key]
    }
}
if ($Apply) { $options += '--apply' }
if ($NoSetup) { $options += '--no-setup' }
if ($FastOnly) { $options += '--fast-only' }
if ($Replace) { $options += '--replace' }
if ($Yes) { $options += '--yes' }

$candidates = @('py.exe', 'python.exe', 'python3.exe')
if ($PSBoundParameters.ContainsKey('Python')) {
    if (-not $Python) { throw 'Missing value for -Python' }
    $candidates = @($Python)
}
foreach ($name in $candidates) {
    $app = Get-Command -Name $name -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
    if (-not $app -or $app.Source -match '\\Microsoft\\WindowsApps\\python(3)?\.exe$') { continue }
    $prefix = @()
    if ($app.Name -eq 'py.exe') { $prefix = @('-3') }
    & $app.Source @prefix -I -B -c 'import sys; sys.exit(sys.version_info < (3, 11))'
    if ($LASTEXITCODE -eq 0) {
        & $app.Source @prefix -I -B $installer @options
        exit $LASTEXITCODE
    }
}
throw 'Python 3.11 or newer is required. Pass -Python with the path to python.exe.'
