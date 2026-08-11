[CmdletBinding()]
param(
    [ValidateRange(12, 120)]
    [int]$WindowSeconds = 30,

    [ValidateRange(30, 600)]
    [int]$HistorySeconds = 120,

    [switch]$NoPulsoid,

    [switch]$DryRun
)

$ErrorActionPreference = 'Stop'

$projectRoot = Split-Path -Parent $PSScriptRoot
$pythonPath = Join-Path $projectRoot '.venv\Scripts\python.exe'
$dashboardPythonPath = Join-Path $projectRoot '.venv\Scripts\pythonw.exe'
if (-not (Test-Path -LiteralPath $pythonPath -PathType Leaf)) {
    throw "Virtual-environment Python was not found: $pythonPath"
}
if (-not (Test-Path -LiteralPath $dashboardPythonPath -PathType Leaf)) {
    $dashboardPythonPath = $pythonPath
}

$liveRoot = [System.IO.Path]::GetFullPath((Join-Path $projectRoot '.live'))
$sessionName = 'monitor-' + [guid]::NewGuid().ToString('N')
$sessionDirectory = [System.IO.Path]::GetFullPath((Join-Path $liveRoot $sessionName))
if (-not $sessionDirectory.StartsWith($liveRoot + [System.IO.Path]::DirectorySeparatorChar)) {
    throw 'Resolved live-monitor directory is outside the project live-data root.'
}

$pulsoidEnabled = -not $NoPulsoid -and -not [string]::IsNullOrWhiteSpace($env:PULSOID_ACCESS_TOKEN)
if (-not $NoPulsoid -and -not $pulsoidEnabled) {
    Write-Warning 'PULSOID_ACCESS_TOKEN is not set; monitoring will continue without Pulsoid.'
}

$channels = @(
    [pscustomobject]@{
        Name = 'face'
        Source = 'papertracker:face'
        Rois = @('0.27,0.35,0.18,0.27', '0.55,0.35,0.18,0.27', '0.36,0.64,0.28,0.30')
        Pulsoid = $false
    },
    [pscustomobject]@{
        Name = 'left-eye'
        Source = 'papertracker:left-eye'
        Rois = @('0.05,0.18,0.40,0.23', '0.05,0.58,0.40,0.34', '0.48,0.70,0.22,0.22')
        Pulsoid = $false
    },
    [pscustomobject]@{
        Name = 'right-eye'
        Source = 'papertracker:right-eye'
        Rois = @('0.55,0.18,0.40,0.23', '0.55,0.58,0.40,0.34', '0.30,0.70,0.22,0.22')
        Pulsoid = $pulsoidEnabled
    }
)

$workerSpecifications = foreach ($channel in $channels) {
    $csvPath = Join-Path $sessionDirectory "$($channel.Name).csv"
    $arguments = @(
        '-m', 'pt_bpm', 'analyze', $channel.Source,
        '--mode', 'gray',
        '--window', $WindowSeconds,
        '--update', 1,
        '--quiet',
        '--rolling-only',
        '--emit-candidates',
        '--csv', $csvPath
    )
    foreach ($roi in $channel.Rois) {
        $arguments += @('--roi', $roi)
    }
    if ($channel.Pulsoid) {
        $arguments += '--pulsoid'
    }
    [pscustomobject]@{
        Name = $channel.Name
        Csv = $csvPath
        Arguments = $arguments
        Stdout = Join-Path $sessionDirectory "$($channel.Name).stdout.log"
        Stderr = Join-Path $sessionDirectory "$($channel.Name).stderr.log"
    }
}

$dashboardArguments = @(
    '-m', 'pt_bpm', 'dashboard',
    '--face-csv', ($workerSpecifications | Where-Object Name -eq 'face').Csv,
    '--left-eye-csv', ($workerSpecifications | Where-Object Name -eq 'left-eye').Csv,
    '--right-eye-csv', ($workerSpecifications | Where-Object Name -eq 'right-eye').Csv,
    '--history', $HistorySeconds,
    '--refresh', 0.25,
    '--run-name', 'continuous-monitor'
)

if ($DryRun) {
    Write-Host 'Continuous monitor dry run (no recording, no trace output, no fusion):'
    foreach ($worker in $workerSpecifications) {
        Write-Host "$($worker.Name): $pythonPath $($worker.Arguments -join ' ')"
    }
    Write-Host "dashboard: $dashboardPythonPath $($dashboardArguments -join ' ')"
    exit 0
}

New-Item -ItemType Directory -Force -Path $sessionDirectory | Out-Null
$workers = @()
$dashboardProcess = $null
try {
    foreach ($worker in $workerSpecifications) {
        $process = Start-Process `
            -FilePath $pythonPath `
            -ArgumentList $worker.Arguments `
            -WorkingDirectory $projectRoot `
            -WindowStyle Hidden `
            -RedirectStandardOutput $worker.Stdout `
            -RedirectStandardError $worker.Stderr `
            -PassThru
        $workers += [pscustomobject]@{ Name = $worker.Name; Process = $process }
    }

    $dashboardProcess = Start-Process `
        -FilePath $dashboardPythonPath `
        -ArgumentList $dashboardArguments `
        -WorkingDirectory $projectRoot `
        -RedirectStandardOutput (Join-Path $sessionDirectory 'dashboard.stdout.log') `
        -RedirectStandardError (Join-Path $sessionDirectory 'dashboard.stderr.log') `
        -PassThru

    Write-Host 'MONITORING: no video or experiment results are being saved.'
    Write-Host 'Close the graph with Q, Esc, or the window close button to stop monitoring.'
    while (-not $dashboardProcess.HasExited) {
        $failedWorker = $workers | Where-Object { $_.Process.HasExited } | Select-Object -First 1
        if ($null -ne $failedWorker) {
            throw "Monitor worker stopped unexpectedly: $($failedWorker.Name)=$($failedWorker.Process.ExitCode)"
        }
        Start-Sleep -Milliseconds 250
    }
    if ($dashboardProcess.ExitCode -ne 0) {
        throw "Dashboard exited with code $($dashboardProcess.ExitCode)."
    }
}
finally {
    if ($null -ne $dashboardProcess -and -not $dashboardProcess.HasExited) {
        Stop-Process -Id $dashboardProcess.Id
    }
    foreach ($worker in $workers) {
        if (-not $worker.Process.HasExited) {
            Stop-Process -Id $worker.Process.Id
        }
    }
    if (Test-Path -LiteralPath $sessionDirectory) {
        Remove-Item -LiteralPath $sessionDirectory -Recurse -Force
    }
}
