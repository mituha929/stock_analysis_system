param(
    [Parameter(Mandatory = $true)][string]$Database,
    [Parameter(Mandatory = $true)][string]$Calendar,
    [ValidateRange(1, 300)][int]$Interval = 1,
    [switch]$OpenData,
    [string]$ApprovedSources,
    [string]$Coverage
)

$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$projectRoot = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '..')).Path
Set-Location -LiteralPath $projectRoot
$logFolder = Join-Path $projectRoot 'output\market_data_task'
New-Item -ItemType Directory -Path $logFolder -Force | Out-Null
$log = Join-Path $logFolder 'latest.log'
"Started $((Get-Date).ToString('o'))" | Set-Content -LiteralPath $log -Encoding UTF8

$runner = @('-B', '-X', 'utf8', '-m', 'scripts.run_market_data', 'scheduled', '--run', '--live',
    '--apply-mysql', '--confirm-database', $Database, '--calendar', $Calendar, '--interval', $Interval, '--limit', '50')
if ($OpenData) {
    $runner += '--open-data'
} else {
    $runner += @('--approved-sources', $ApprovedSources, '--coverage', $Coverage)
}

try {
    $ErrorActionPreference = 'Continue'
    & (Join-Path $projectRoot '.venv\Scripts\python.exe') @runner 2>&1 |
        Out-File -LiteralPath $log -Append -Encoding UTF8
    $result = $LASTEXITCODE
} catch {
    $_.Exception.GetType().Name | Add-Content -LiteralPath $log -Encoding UTF8
    $result = 1
}
"Finished $((Get-Date).ToString('o')) with exit $result" | Add-Content -LiteralPath $log -Encoding UTF8
exit $result
