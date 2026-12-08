param(
    [string]$DataDirectory = (Join-Path $env:LOCALAPPDATA 'FreelanceKit\postgres')
)

$ErrorActionPreference = 'Stop'
$pgCtl = (Get-Command pg_ctl.exe).Source
$dataPath = (Resolve-Path -LiteralPath $DataDirectory).Path
if (-not (Test-Path -LiteralPath (Join-Path $dataPath 'PG_VERSION') -PathType Leaf)) {
    throw "PostgreSQL data directory is not initialized: $dataPath"
}

$workDirectory = Split-Path -Parent $dataPath
$logPath = Join-Path $workDirectory 'postgres.log'
$taskName = 'FreelanceKit PostgreSQL'
$user = [Security.Principal.WindowsIdentity]::GetCurrent().Name
$powershell = Join-Path $env:WINDIR 'System32\WindowsPowerShell\v1.0\powershell.exe'

# pg_ctl status returns 3 when the server is stopped. Other failures need attention.
$startCommand = @'
& '{0}' status -D '{1}' > $null
$status = $LASTEXITCODE
if ($status -eq 0) {{ exit 0 }}
if ($status -ne 3) {{ exit $status }}
& '{0}' start -D '{1}' -l '{2}' -w -t 60
exit $LASTEXITCODE
'@ -f $pgCtl.Replace("'", "''"), $dataPath.Replace("'", "''"), $logPath.Replace("'", "''")

$arguments = '-NoLogo -NoProfile -NonInteractive -WindowStyle Hidden -Command "' + ($startCommand -replace '\r?\n', '; ') + '"'
$action = New-ScheduledTaskAction -Execute $powershell -Argument $arguments -WorkingDirectory $workDirectory
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $user
$principal = New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Limited
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
    -StartWhenAvailable -ExecutionTimeLimit (New-TimeSpan -Minutes 5) -MultipleInstances IgnoreNew

Register-ScheduledTask -TaskName $taskName -Action $action -Trigger $trigger -Principal $principal `
    -Settings $settings -Description 'Starts the existing FreelanceKit PostgreSQL instance at Windows sign-in.' -Force | Out-Null
Start-ScheduledTask -TaskName $taskName
