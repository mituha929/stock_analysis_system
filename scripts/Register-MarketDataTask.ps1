[CmdletBinding(SupportsShouldProcess)]
param(
    [string]$ApprovedSources,
    [string]$Coverage,
    [Parameter(Mandatory = $true)][string]$Calendar,
    [Parameter(Mandatory = $true)][ValidatePattern('^[A-Za-z0-9_]+$')][string]$Database,
    [ValidateRange(1, 300)][int]$Interval = 1,
    [switch]$OpenData,
    [switch]$Install
)

$ErrorActionPreference = 'Stop'
$projectRoot = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '..')).Path
$powershell = Join-Path $env:WINDIR 'System32\WindowsPowerShell\v1.0\powershell.exe'
$runner = Join-Path $PSScriptRoot 'Invoke-MarketDataTask.ps1'
$calendarPath = (Resolve-Path -LiteralPath $Calendar).Path
$taskName = 'Capital Market Data Reports'
$arguments = '-NoProfile -NonInteractive -WindowStyle Hidden -ExecutionPolicy RemoteSigned -File "{0}" -Database {1} -Calendar "{2}" -Interval {3}' -f @(
    $runner, $Database, $calendarPath, $Interval
)
if ($OpenData) {
    $arguments += ' -OpenData'
} elseif (-not $ApprovedSources -or -not $Coverage) {
    throw 'Supply -OpenData or both -ApprovedSources and -Coverage.'
} else {
    $sourcesPath = (Resolve-Path -LiteralPath $ApprovedSources).Path
    $coveragePath = (Resolve-Path -LiteralPath $Coverage).Path
    $arguments += ' -ApprovedSources "{0}" -Coverage "{1}"' -f $sourcesPath, $coveragePath
}
$times = foreach ($hour in @(9, 18, 20, 21, 22)) {
    foreach ($minute in @(0, 5, 10)) { '{0:D2}:{1:D2}' -f $hour, $minute }
}

if (-not $Install) {
    [pscustomobject]@{
        TaskName = $taskName
        Execute = $powershell
        Arguments = $arguments
        WorkingDirectory = $projectRoot
        TriggerTimesTaipei = $times
    }
    return
}

if ((Get-TimeZone).Id -ne 'Taipei Standard Time') {
    throw 'The Windows host must use Taipei Standard Time for these wall-clock triggers.'
}
if (Get-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue) {
    throw "Scheduled task already exists: $taskName"
}
if ($PSCmdlet.ShouldProcess($taskName, 'Register scheduled task')) {
    $action = New-ScheduledTaskAction -Execute $powershell -Argument $arguments -WorkingDirectory $projectRoot
    $triggers = foreach ($time in $times) {
        New-ScheduledTaskTrigger -Daily -At ([datetime]::ParseExact($time, 'HH:mm', [Globalization.CultureInfo]::InvariantCulture))
    }
    $settings = New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew -ExecutionTimeLimit (New-TimeSpan -Minutes 90)
    Register-ScheduledTask -TaskName $taskName -Action $action -Trigger $triggers -Settings $settings
}
