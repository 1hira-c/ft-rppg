[CmdletBinding()]
param(
    [ValidateRange(60, 600)]
    [int]$DurationSeconds = 120,

    [ValidateRange(12, 120)]
    [int]$WindowSeconds = 30,

    [ValidateRange(20, 300)]
    [int]$ExerciseStartSeconds = 30,

    [ValidateRange(20, 500)]
    [int]$ExerciseEndSeconds = 60,

    [ValidatePattern('^[A-Za-z0-9_-]+$')]
    [string]$RunName = (Get-Date -Format 'yyyyMMdd-HHmmss'),

    [switch]$NoDashboard,

    [switch]$DryRun
)

$ErrorActionPreference = 'Stop'

if ($ExerciseStartSeconds -ge $ExerciseEndSeconds) {
    throw 'ExerciseStartSeconds must be before ExerciseEndSeconds.'
}
if ($ExerciseEndSeconds -ge $DurationSeconds) {
    throw 'ExerciseEndSeconds must be before DurationSeconds.'
}
if ($WindowSeconds -ge $DurationSeconds) {
    throw 'WindowSeconds must be shorter than DurationSeconds.'
}
if (-not $DryRun -and [string]::IsNullOrWhiteSpace($env:PULSOID_ACCESS_TOKEN)) {
    throw 'PULSOID_ACCESS_TOKEN is not set in this PowerShell session.'
}

$projectRoot = Split-Path -Parent $PSScriptRoot
$pythonPath = Join-Path $projectRoot '.venv\Scripts\python.exe'
$dashboardPythonPath = Join-Path $projectRoot '.venv\Scripts\pythonw.exe'
if (-not (Test-Path -LiteralPath $pythonPath -PathType Leaf)) {
    throw "Virtual-environment Python was not found: $pythonPath"
}
if (-not (Test-Path -LiteralPath $dashboardPythonPath -PathType Leaf)) {
    $dashboardPythonPath = $pythonPath
}

$dataDirectory = Join-Path $projectRoot 'data'
$resultsDirectory = Join-Path $projectRoot 'results'
New-Item -ItemType Directory -Force -Path $dataDirectory, $resultsDirectory | Out-Null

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
        Pulsoid = $true
    }
)

$workerSpecifications = foreach ($channel in $channels) {
    $stem = "$RunName-$($channel.Name)"
    $arguments = @(
        '-m', 'pt_bpm', 'analyze', $channel.Source,
        '--mode', 'gray',
        '--window', $WindowSeconds,
        '--duration', $DurationSeconds,
        '--emit-candidates',
        '--record', (Join-Path $dataDirectory "$stem.avi"),
        '--output', (Join-Path $resultsDirectory "$stem.json"),
        '--csv', (Join-Path $resultsDirectory "$stem.csv"),
        '--trace-csv', (Join-Path $resultsDirectory "$stem-trace.csv")
    )
    foreach ($roi in $channel.Rois) {
        $arguments += @('--roi', $roi)
    }
    if ($channel.Pulsoid) {
        $arguments += @(
            '--pulsoid',
            '--pulsoid-csv', (Join-Path $resultsDirectory "$RunName-pulsoid.csv")
        )
    }
    [pscustomobject]@{
        Name = $channel.Name
        Arguments = $arguments
        Stdout = Join-Path $resultsDirectory "$stem.stdout.log"
        Stderr = Join-Path $resultsDirectory "$stem.stderr.log"
    }
}

$fusionArguments = @(
    '-m', 'pt_bpm', 'fuse-traces',
    '--face', (Join-Path $resultsDirectory "$RunName-face-trace.csv"),
    '--left-eye', (Join-Path $resultsDirectory "$RunName-left-eye-trace.csv"),
    '--right-eye', (Join-Path $resultsDirectory "$RunName-right-eye-trace.csv"),
    '--mode', 'gray',
    '--window', $WindowSeconds,
    '--reference-pulsoid', (Join-Path $resultsDirectory "$RunName-pulsoid.csv"),
    '--csv', (Join-Path $resultsDirectory "$RunName-fused.csv"),
    '--output', (Join-Path $resultsDirectory "$RunName-fused.json")
)

$dashboardArguments = @(
    '-m', 'pt_bpm', 'dashboard',
    '--face-csv', (Join-Path $resultsDirectory "$RunName-face.csv"),
    '--left-eye-csv', (Join-Path $resultsDirectory "$RunName-left-eye.csv"),
    '--right-eye-csv', (Join-Path $resultsDirectory "$RunName-right-eye.csv"),
    '--history', 120,
    '--refresh', 0.25,
    '--duration', $DurationSeconds,
    '--stale-exit', 3,
    '--run-name', $RunName
)

Write-Host "Run: $RunName"
Write-Host "Protocol: rest 0-$ExerciseStartSeconds s; planned stationary exercise $ExerciseStartSeconds-$ExerciseEndSeconds s; recovery $ExerciseEndSeconds-$DurationSeconds s"

if ($DryRun) {
    foreach ($worker in $workerSpecifications) {
        Write-Host "$($worker.Name): $pythonPath $($worker.Arguments -join ' ')"
    }
    if (-not $NoDashboard) {
        Write-Host "dashboard: $dashboardPythonPath $($dashboardArguments -join ' ')"
    }
    Write-Host "fusion: $pythonPath $($fusionArguments -join ' ')"
    exit 0
}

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

    if (-not $NoDashboard) {
        $dashboardProcess = Start-Process `
            -FilePath $dashboardPythonPath `
            -ArgumentList $dashboardArguments `
            -WorkingDirectory $projectRoot `
            -RedirectStandardOutput (Join-Path $resultsDirectory "$RunName-dashboard.stdout.log") `
            -RedirectStandardError (Join-Path $resultsDirectory "$RunName-dashboard.stderr.log") `
            -PassThru
    }

    $timer = [System.Diagnostics.Stopwatch]::StartNew()
    $exerciseAnnounced = $false
    $recoveryAnnounced = $false
    Write-Host 'START: sit still and avoid speaking.'

    while (@($workers | Where-Object { -not $_.Process.HasExited }).Count -gt 0) {
        $elapsed = $timer.Elapsed.TotalSeconds
        if (-not $exerciseAnnounced -and $elapsed -ge $ExerciseStartSeconds) {
            $exerciseAnnounced = $true
            [Console]::Beep(880, 250)
            Write-Host 'MOVE: begin the planned stationary exercise; keep the head and face as still as practical.'
        }
        if (-not $recoveryAnnounced -and $elapsed -ge $ExerciseEndSeconds) {
            $recoveryAnnounced = $true
            [Console]::Beep(660, 250)
            Write-Host 'RECOVER: stop moving and remain seated and quiet.'
        }
        Start-Sleep -Milliseconds 200
    }

    $failed = @()
    foreach ($worker in $workers) {
        $worker.Process.WaitForExit()
        if ($worker.Process.ExitCode -ne 0) {
            $failed += "$($worker.Name)=$($worker.Process.ExitCode)"
        }
    }
    if ($failed.Count -gt 0) {
        throw "Capture worker failure: $($failed -join ', '). Check results\$RunName-*.stderr.log"
    }
    if ($null -ne $dashboardProcess -and -not $dashboardProcess.HasExited) {
        [void]$dashboardProcess.WaitForExit(4000)
    }
    if ($null -ne $dashboardProcess -and $dashboardProcess.HasExited -and $dashboardProcess.ExitCode -ne 0) {
        Write-Warning "Dashboard exited with code $($dashboardProcess.ExitCode). Check results\$RunName-dashboard.stderr.log"
    }
    Write-Host 'FUSING: selecting cross-camera candidates and rejecting motion-contaminated windows.'
    & $pythonPath @fusionArguments
    if ($LASTEXITCODE -ne 0) {
        throw "Trace fusion failed with exit code $LASTEXITCODE."
    }
    [Console]::Beep(1040, 300)
    Write-Host "DONE: results are under results\$RunName-* and data\$RunName-*"
}
finally {
    foreach ($worker in $workers) {
        if (-not $worker.Process.HasExited) {
            Stop-Process -Id $worker.Process.Id
        }
    }
    if ($null -ne $dashboardProcess -and -not $dashboardProcess.HasExited) {
        Stop-Process -Id $dashboardProcess.Id
    }
}
