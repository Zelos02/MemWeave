[CmdletBinding()]
param(
    [switch]$CheckOnly,
    [switch]$NoOpen,
    [switch]$Disable
)

$ErrorActionPreference = 'Stop'
$ProjectRoot = Split-Path -Parent $PSScriptRoot
$ProjectPython = Join-Path $ProjectRoot '.venv\Scripts\python.exe'
$DotenvPath = Join-Path $ProjectRoot '.env'
$ConfigWriter = Join-Path $ProjectRoot 'integrations\codex\install_config.py'
$Launcher = Join-Path $ProjectRoot 'integrations\codex\launcher.py'

function Find-Python {
    foreach ($candidate in 'py.exe', 'python.exe') {
        $command = Get-Command $candidate -ErrorAction SilentlyContinue
        if (-not $command) { continue }
        $options = @()
        if ($candidate -eq 'py.exe') { $options = @('-3') }
        & $command.Source @options -c 'import sys; sys.exit(sys.version_info < (3, 11))' 2>$null
        if ($LASTEXITCODE -eq 0) {
            return @{ Path = $command.Source; Options = $options }
        }
    }
    throw 'Install Python 3.11 or newer from https://www.python.org/downloads/windows/ and run setup again.'
}

function Test-Dependencies {
    if (-not (Test-Path -LiteralPath $ProjectPython -PathType Leaf)) { return $false }
    $probe = @'
import sys
from pathlib import Path
try:
    import fastapi, httpx, portalocker, pydantic, dotenv, tiktoken, uvicorn, memweave
    import os
    if (os.getenv('MEMWEAVE_MODE') or dotenv.dotenv_values('.env').get('MEMWEAVE_MODE')) != 'local':
        import qdrant_client
except ImportError:
    sys.exit(1)
source = Path(sys.argv[1]) / 'src' / 'memweave'
sys.exit(not Path(memweave.__file__).resolve().is_relative_to(source.resolve()))
'@
    & $ProjectPython -B -c $probe $ProjectRoot 2>$null
    return ($LASTEXITCODE -eq 0)
}

function Initialize-Python {
    if (Test-Dependencies) { return }
    if ($CheckOnly) { throw 'The project Python environment is not ready. Run Start MemWeave.cmd to set it up.' }

    if (-not (Test-Path -LiteralPath $ProjectPython -PathType Leaf)) {
        $python = Find-Python
        $options = $python.Options
        Write-Host 'Creating the project Python environment...'
        & $python.Path @options -m venv (Join-Path $ProjectRoot '.venv')
        if ($LASTEXITCODE -ne 0) { throw 'Python could not create the project environment.' }
    }

    Write-Host 'Installing MemWeave and its dependencies...'
    $installOptions = @()
    if ($env:MEMWEAVE_MODE -eq 'local' -or
        (-not $env:MEMWEAVE_MODE -and (Select-String -LiteralPath $DotenvPath -Quiet -Pattern '^\s*(export\s+)?MEMWEAVE_MODE\s*=\s*["'']?local["'']?\s*(#.*)?$'))) {
        # Local installation may use a pre-populated offline wheel directory.
        $installOptions = @('--no-index')
        if (Test-Path -LiteralPath (Join-Path $ProjectRoot 'wheelhouse') -PathType Container) {
            $installOptions += @('--find-links', (Join-Path $ProjectRoot 'wheelhouse'))
        }
    }
    & $ProjectPython -m pip --disable-pip-version-check install @installOptions --editable $ProjectRoot
    if ($LASTEXITCODE -ne 0 -or -not (Test-Dependencies)) { throw 'MemWeave dependencies did not install successfully.' }
}

function ConvertTo-DotenvValue([string]$Value) {
    if ($Value -match '[\r\n]') { throw 'Model settings must be entered on one line.' }
    return "'" + $Value.Replace('\', '\\').Replace("'", "\'") + "'"
}

function Write-NewDotenv([string]$Contents) {
    $stream = [IO.File]::Open($DotenvPath, [IO.FileMode]::CreateNew, [IO.FileAccess]::Write)
    try {
        $writer = [IO.StreamWriter]::new($stream, [Text.UTF8Encoding]::new($false))
        try { $writer.WriteLine($Contents) }
        finally { $writer.Dispose() }
    }
    finally { $stream.Dispose() }
    Write-Host 'Created the project .env.'
}

function New-DotenvFile {
    Write-Host '[1] Local mode (offline SQLite, no model API key)'
    Write-Host '[2] OpenAI-compatible API provider'
    $choice = (Read-Host 'Select 1 or 2').Trim()
    if ($choice -eq '1') {
        Write-NewDotenv 'MEMWEAVE_MODE=local'
        return
    }
    if ($choice -ne '2') { throw 'Select 1 for Local mode or 2 for an API provider.' }
    Write-Host 'Enter settings for an OpenAI-compatible provider for Chat, consolidation, and embeddings.'
    $baseUrl = (Read-Host 'API base URL, including /v1 where required').Trim()
    $endpoint = $null
    if (-not [Uri]::TryCreate($baseUrl, [UriKind]::Absolute, [ref]$endpoint) -or $endpoint.Scheme -notin @('http', 'https')) {
        throw 'Enter a valid http:// or https:// model API base URL.'
    }
    $chatModel = (Read-Host 'Chat model name, also used for consolidation').Trim()
    $embeddingModel = (Read-Host 'Embedding model name').Trim()
    if (-not $chatModel -or -not $embeddingModel) { throw 'Both model names are required.' }

    $apiKeyBstr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR((Read-Host 'API key' -AsSecureString))
    try {
        $apiKey = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($apiKeyBstr).Trim()
        if (-not $apiKey) { throw 'An API key is required.' }
        $quotedUrl = ConvertTo-DotenvValue $baseUrl
        $quotedKey = ConvertTo-DotenvValue $apiKey
        $quotedChat = ConvertTo-DotenvValue $chatModel
        $quotedEmbedding = ConvertTo-DotenvValue $embeddingModel
        $contents = @(
            'MEMWEAVE_MODE=openai'
            "CHAT_BASE_URL=$quotedUrl"
            "CHAT_API_KEY=$quotedKey"
            "CHAT_MODEL=$quotedChat"
            "CONSOLIDATION_BASE_URL=$quotedUrl"
            "CONSOLIDATION_API_KEY=$quotedKey"
            "CONSOLIDATION_MODEL=$quotedChat"
            "EMBEDDING_BASE_URL=$quotedUrl"
            "EMBEDDING_API_KEY=$quotedKey"
            "EMBEDDING_MODEL=$quotedEmbedding"
        ) -join "`n"
        Write-NewDotenv $contents
    }
    finally { [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($apiKeyBstr) }
}

function Confirm-ModelSettings {
    $probe = @'
from sys import exit
from memweave.config import Settings
try:
    settings = Settings.from_env()
except (OSError, TypeError, ValueError):
    print('Invalid settings in .env. Check the keys and formats in .env.example.')
    exit(1)
if settings.mode == 'local':
    print('Local SQLite mode. No provider credentials required.')
    exit(0)
if settings.mode == 'openai':
    for prefix in ('CHAT', 'CONSOLIDATION', 'EMBEDDING'):
        try:
            getattr(settings, prefix.lower()).require(prefix)
        except ValueError:
            print(f'{prefix}_BASE_URL, {prefix}_API_KEY and {prefix}_MODEL are required.')
            exit(1)
print(f'Model settings checked locally (mode: {settings.mode}).')
'@
    & $ProjectPython -B -c $probe
    if ($LASTEXITCODE -ne 0) { throw 'Correct the project model settings and run setup again.' }
}

function Test-CodexDesktop {
    if (Test-Path 'Registry::HKEY_CLASSES_ROOT\codex\shell\open\command') { return $true }
    $packageCommand = Get-Command Get-AppxPackage -ErrorAction SilentlyContinue
    return [bool]($packageCommand -and (Get-AppxPackage -Name OpenAI.Codex -ErrorAction SilentlyContinue))
}

function New-DesktopShortcut([string]$Uri) {
    $desktop = [Environment]::GetFolderPath('DesktopDirectory')
    if (-not $desktop -or -not (Test-Path -LiteralPath $desktop -PathType Container)) { return }

    $name = Join-Path $desktop 'MemWeave - Codex.url'
    if (Test-Path -LiteralPath $name) {
        Write-Host 'An existing MemWeave desktop shortcut was kept.'
        return
    }
    try {
        $stream = [IO.File]::Open($name, [IO.FileMode]::CreateNew, [IO.FileAccess]::Write)
        try {
            $writer = [IO.StreamWriter]::new($stream, [Text.Encoding]::ASCII)
            try {
                $writer.WriteLine('[InternetShortcut]')
                $writer.WriteLine("URL=$Uri")
            }
            finally { $writer.Dispose() }
        }
        finally { $stream.Dispose() }
        Write-Host 'Created the MemWeave - Codex desktop shortcut.'
    }
    catch { Write-Warning 'Could not create the desktop shortcut. You can open the project from the Codex sidebar.' }
}

Push-Location -LiteralPath $ProjectRoot
try {
    if ($Disable) {
        if ($CheckOnly -or $NoOpen) { throw '-Disable must be used on its own.' }
        if (Test-Path -LiteralPath $ProjectPython -PathType Leaf) {
            & $ProjectPython -B $ConfigWriter --disable
            if ($LASTEXITCODE -ne 0) { throw 'Could not disable the Codex registration.' }
            & $ProjectPython -B $Launcher stop
            if ($LASTEXITCODE -ne 0) { throw 'Auto-start is disabled, but the isolated MemWeave service could not be stopped.' }
        }
        else {
            $python = Find-Python
            $options = $python.Options
            & $python.Path @options -B $ConfigWriter --disable
            if ($LASTEXITCODE -ne 0) { throw 'Could not disable the Codex registration.' }
        }
        Write-Host 'MemWeave Codex integration is disabled. Local memory data was kept.'
        exit 0
    }
    if (-not (Test-Path -LiteralPath $DotenvPath -PathType Leaf)) {
        if ($CheckOnly) { throw 'No project .env found. Run Start MemWeave.cmd to choose a mode.' }
        New-DotenvFile
    }
    Initialize-Python
    Confirm-ModelSettings
    if ($CheckOnly) {
        & $ProjectPython -B $ConfigWriter --check
    }
    else {
        & $ProjectPython -B $ConfigWriter
    }
    if ($LASTEXITCODE -ne 0) { throw 'Codex project registration is not ready. Check the message above.' }
    if ($CheckOnly -or $NoOpen) { exit 0 }

    if (-not (Test-CodexDesktop)) {
        throw 'Install Codex Desktop for Windows and sign in, then run this launcher again.'
    }
    & $ProjectPython -B $Launcher ensure
    if ($LASTEXITCODE -ne 0) { throw 'MemWeave did not start. Check the service message above.' }

    $uri = 'codex://new?path=' + [Uri]::EscapeDataString($ProjectRoot)
    New-DesktopShortcut $uri
    Write-Host 'Opening the project in Codex.'
    Write-Host 'First use: in the MemWeave project, open Settings > Hooks and review its three hooks.'
    Start-Process $uri
}
catch {
    [Console]::Error.WriteLine($_.Exception.Message)
    exit 1
}
finally { Pop-Location }
