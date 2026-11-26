[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][string] $CheckoutPath,
    [Parameter(Mandatory = $true)][ValidatePattern('^[0-9a-f]{40}$')][string] $Commit,
    [Parameter(Mandatory = $true)][uint32] $Counter,
    [Parameter(Mandatory = $true)][string] $WorkDirectory
)

$ErrorActionPreference = 'Stop'

function Invoke-Checked {
    param([string] $Program, [string[]] $Arguments)
    & $Program @Arguments
    if ($LASTEXITCODE -ne 0) {
        throw "$Program failed with exit code $LASTEXITCODE."
    }
}

if (-not $Counter -or -not $env:TDESKTOP_API_ID -or -not $env:TDESKTOP_API_HASH) {
    throw 'Configure API credentials and a positive fork build counter.'
}
if ($env:VSCMD_ARG_TGT_ARCH -ne 'x64') {
    throw 'Run the worker from the x64 Native Tools environment.'
}
$checkout = (Resolve-Path -LiteralPath $CheckoutPath).Path
if (-not (Test-Path -LiteralPath (Join-Path (Split-Path $checkout -Parent) '.ayugram-ci-checkout'))) {
    throw 'The build checkout must be owned by the fork update worker.'
}
Push-Location -LiteralPath $checkout
try {
    $debugDirectory = Join-Path $checkout 'out\Debug'
    $executables = @('AyuGram.exe', 'Telegram.exe') | ForEach-Object { Join-Path $debugDirectory $_ }
    $running = Get-Process -Name AyuGram,Telegram -ErrorAction SilentlyContinue |
        Where-Object { $_.Path -in $executables }
    if ($running) {
        throw "Close the running checkout executable before building: $($running.Path -join ', ')"
    }
    Push-Location -LiteralPath (Join-Path $checkout 'Telegram')
    try {
        Invoke-Checked python @('configure.py', 'x64', '-D', "TDESKTOP_API_ID=$env:TDESKTOP_API_ID",
            '-D', "TDESKTOP_API_HASH=$env:TDESKTOP_API_HASH",
            '-D', "TDESKTOP_FORK_UPDATES_URL=$env:FORK_UPDATES_URL",
            '-D', "TDESKTOP_FORK_UPDATE_FEED=$env:FORK_UPDATE_FEED",
            '-D', "TDESKTOP_FORK_BUILD_COUNTER=$Counter",
            '-D', 'DESKTOP_APP_DISABLE_AUTOUPDATE=OFF')
    } finally {
        Pop-Location
    }
    Invoke-Checked cmake @('--build', (Join-Path $checkout 'out'), '--config', 'Debug', '--target', 'Telegram', 'Packer', 'test_update_verify', '--parallel', '6')

    Invoke-Checked (Join-Path $debugDirectory 'test_update_verify.exe') @()
    Invoke-Checked python @(
        (Join-Path $checkout 'Telegram/SourceFiles/test/fork_updates_test.py'))
    $executable = Join-Path $debugDirectory 'AyuGram.exe'
    if (-not (Test-Path -LiteralPath $executable)) {
        throw "Build completed without the expected executable: $executable"
    }
    $package = Join-Path $WorkDirectory ("payload-" + [Guid]::NewGuid().ToString("N"))
    if (Test-Path -LiteralPath $package) {
        throw "Package folder already exists: $package"
    }
    New-Item -ItemType Directory -Path $package | Out-Null
    Copy-Item -LiteralPath $executable -Destination $package
    Copy-Item -LiteralPath (Join-Path $debugDirectory 'Updater.exe') -Destination $package
    Get-ChildItem -LiteralPath $debugDirectory -Filter '*.dll' -File | Copy-Item -Destination $package
    foreach ($runtimeFolder in @('platforms', 'imageformats', 'styles', 'tls')) {
        $runtimePath = Join-Path $debugDirectory $runtimeFolder
        if (Test-Path -LiteralPath $runtimePath) {
            Copy-Item -LiteralPath $runtimePath -Destination $package -Recurse
        }
    }
    Set-Content -LiteralPath (Join-Path $package 'build.txt') -Encoding ASCII -Value @(
        "Commit: $Commit", 'Configuration: Windows x64 Debug', "Downloads: $env:FORK_UPDATES_URL"
    )
    $versionLine = Get-Content -LiteralPath (Join-Path $checkout 'Telegram/build/version') |
        Select-String '^AppVersion\s+(\d+)$'
    if (-not $versionLine) {
        throw 'Could not read the upstream base version.'
    }
    $baseVersion = $versionLine.Matches[0].Groups[1].Value
    $result = @{
        package = $package
        packer = Join-Path $debugDirectory 'Packer.exe'
        keys = Join-Path $checkout 'Telegram/Resources/fork-update'
        base = [uint32]$baseVersion
        counter = $Counter
        tag = "fork-$baseVersion-$Counter"
        commit = $Commit
    } | ConvertTo-Json
    [IO.File]::WriteAllText(
        (Join-Path $WorkDirectory 'build.json'), $result, [Text.UTF8Encoding]::new($false))
} finally {
    Pop-Location
}
