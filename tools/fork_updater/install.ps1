[CmdletBinding()]
param(
    [string] $Repository = 'Vovka1759/AyuGramDesktop',
    [string] $Branch = 'dev',
    [string] $StateRoot = (Join-Path $env:LOCALAPPDATA 'AyuGramFork'),
    [string] $BuildRoot,
    [string] $ApiId,
    [string] $ApiHash
)

$ErrorActionPreference = 'Stop'
$repositoryRoot = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '../..')).Path
$state = [IO.Path]::GetFullPath($StateRoot)
if (-not $BuildRoot) {
    $BuildRoot = Split-Path $repositoryRoot -Parent
}
$BuildRoot = [IO.Path]::GetFullPath($BuildRoot)
$python = (Get-Command python).Source
$git = (Get-Command git).Source
$gh = (Get-Command gh).Source
$cache = Join-Path $repositoryRoot 'out/CMakeCache.txt'
if (-not $ApiId -or -not $ApiHash) {
    if (-not (Test-Path -LiteralPath $cache)) {
        throw 'Provide API credentials or configure the local app build first.'
    }
    $cacheLines = Get-Content -LiteralPath $cache
    if (-not $ApiId) {
        $ApiId = ($cacheLines | Select-String '^TDESKTOP_API_ID:[^=]+=(.*)$').Matches[0].Groups[1].Value
    }
    if (-not $ApiHash) {
        $ApiHash = ($cacheLines | Select-String '^TDESKTOP_API_HASH:[^=]+=(.*)$').Matches[0].Groups[1].Value
    }
}
if ($ApiId -notmatch '^[1-9][0-9]*$' -or $ApiHash -notmatch '^[0-9a-fA-F]{32}$') {
    throw 'Invalid Telegram API credentials.'
}
$signingKey = Join-Path $state 'signing/update-private.pem'
if (-not (Test-Path -LiteralPath $signingKey)) {
    throw 'Initialize the fork signing keys before installing the worker.'
}
foreach ($dependency in @('ThirdParty', 'Libraries')) {
    if (-not (Test-Path -LiteralPath (Join-Path $BuildRoot $dependency))) {
        throw "Missing prepared $dependency under the build root."
    }
}
$vswhere = Join-Path ([Environment]::GetEnvironmentVariable('ProgramFiles(x86)')) 'Microsoft Visual Studio/Installer/vswhere.exe'
$vcvars = & $vswhere -latest -products '*' -find 'VC/Auxiliary/Build/vcvars64.bat'
if ($LASTEXITCODE -ne 0 -or -not $vcvars) {
    throw 'Visual C++ x64 build tools are required.'
}
$tools = (Resolve-Path -LiteralPath (Join-Path (Split-Path $vcvars -Parent) '../../..')).Path
$cmake = Join-Path $tools 'Common7/IDE/CommonExtensions/Microsoft/CMake/CMake/bin'
$ninja = Join-Path $tools 'Common7/IDE/CommonExtensions/Microsoft/CMake/Ninja'
$utf8 = [Text.UTF8Encoding]::new($false)
$queue = Join-Path $state 'queue'
New-Item -ItemType Directory -Path $queue -Force | Out-Null
$ownership = Join-Path $state 'worker-owner.json'
if (Test-Path -LiteralPath $ownership) {
    if ((Get-Content -LiteralPath $ownership -Raw | ConvertFrom-Json).repository -ne $Repository) {
        throw 'The existing worker belongs to another repository.'
    }
} elseif (Test-Path -LiteralPath (Join-Path $state 'worker-config.json')) {
    throw 'Refusing to replace an unowned worker configuration.'
}
[IO.File]::WriteAllText($ownership, (@{ repository = $Repository } | ConvertTo-Json), $utf8)
$configuration = @{
    repository = $Repository
    branch = $Branch
    state_root = $state
    build_root = $BuildRoot
    api_id = $ApiId
    api_hash = $ApiHash
    python = $python
    signing_key = $signingKey
} | ConvertTo-Json
[IO.File]::WriteAllText((Join-Path $state 'worker-config.json'), $configuration, $utf8)
foreach ($file in @('worker.py', 'scheduler.py')) {
    Copy-Item -LiteralPath (Join-Path $PSScriptRoot $file) -Destination (Join-Path $state $file)
}
$lines = @(
    '@echo off',
    ('call "' + $vcvars + '" -vcvars_ver=14.44'),
    'if errorlevel 1 exit /b %errorlevel%',
    ('set "PATH=' + $cmake + ';' + $ninja + ';' + (Split-Path $git -Parent) + ';' + (Split-Path $gh -Parent) + ';%PATH%"'),
    ('"' + $python + '" "' + (Join-Path $state 'worker.py') + '" --config "' + (Join-Path $state 'worker-config.json') + '"'),
    'exit /b %errorlevel%'
)
[IO.File]::WriteAllText((Join-Path $state 'native-worker.cmd'), ($lines -join [Environment]::NewLine), $utf8)
$startCode = @'
$parameters = @{
    FilePath = $env:ComSpec
    ArgumentList = @('/d', '/c', ('"' + (Join-Path $PSScriptRoot 'native-worker.cmd') + '"'))
    WindowStyle = 'Hidden'
    Wait = $true
    PassThru = $true
    RedirectStandardOutput = Join-Path $PSScriptRoot 'worker.log'
    RedirectStandardError = Join-Path $PSScriptRoot 'worker-error.log'
}
$process = Start-Process @parameters
exit $process.ExitCode
'@
$startup = Join-Path $state 'start-worker.ps1'
[IO.File]::WriteAllText($startup, $startCode, $utf8)
$taskName = 'AyuGramForkUpdateWorker'
$existing = Get-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue
if ($existing -and $existing.Actions.Arguments -notmatch [Regex]::Escape($startup)) {
    throw 'An unrelated scheduled task already uses the worker task name.'
}
$identity = [Security.Principal.WindowsIdentity]::GetCurrent().Name
$action = New-ScheduledTaskAction -Execute 'powershell.exe' -Argument (
    '-NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File "' + $startup + '"')
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $identity
$principal = New-ScheduledTaskPrincipal -UserId $identity -LogonType Interactive -RunLevel Limited
$settingsParameters = @{
    ExecutionTimeLimit = [TimeSpan]::Zero
    MultipleInstances = 'IgnoreNew'
    StartWhenAvailable = $true
    RestartCount = 999
    RestartInterval = [TimeSpan]::FromMinutes(1)
    AllowStartIfOnBatteries = $true
    DontStopIfGoingOnBatteries = $true
}
$settings = New-ScheduledTaskSettingsSet @settingsParameters
$registration = @{
    TaskName = $taskName
    Action = $action
    Trigger = $trigger
    Principal = $principal
    Settings = $settings
    Force = $true
}
Register-ScheduledTask @registration | Out-Null
Start-ScheduledTask -TaskName $taskName
[IO.File]::WriteAllText((Join-Path $PSScriptRoot '.env'),
    ('FORK_UPDATE_QUEUE=' + $queue.Replace('\', '/') + [Environment]::NewLine), $utf8)
Write-Output 'Windows build worker installed; Docker controls its update schedule.'
