param(
    [string] $Python = (Get-Command python -ErrorAction Stop).Source,
    [string] $Runtime = (Join-Path $PSScriptRoot 'runtime'),
    [switch] $Preview
)

$ErrorActionPreference = 'Stop'
if ((Get-TimeZone).Id -ne 'Romance Standard Time') {
    throw 'Configura el equipo con la zona de Madrid antes de instalar las tareas. Las horas son locales.'
}
$pythonPath = (Resolve-Path -LiteralPath $Python).Path
$servingPath = Join-Path $PSScriptRoot 'serving.py'
$runtimePath = [IO.Path]::GetFullPath($Runtime)
$jobs = @(
    @{Name = 'Unit17 Madrid - Open-Meteo'; Command = 'capture-weather'; Hour = '05:25'},
    @{Name = 'Unit17 Madrid - Batch 0530'; Command = 'daily'; Hour = '05:30'}
)

foreach ($job in $jobs) {
    $argsText = '"{0}" --runtime "{1}" {2}' -f $servingPath, $runtimePath, $job.Command
    if ($Preview) {
        [pscustomobject]@{Task = $job.Name; LocalTime = $job.Hour; Executable = $pythonPath; Arguments = $argsText}
        continue
    }
    $action = New-ScheduledTaskAction -Execute $pythonPath -Argument $argsText -WorkingDirectory $PSScriptRoot
    $at = [DateTime]::ParseExact($job.Hour, 'HH:mm', [Globalization.CultureInfo]::InvariantCulture)
    $trigger = New-ScheduledTaskTrigger -Daily -At $at
    $settings = New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew -ExecutionTimeLimit (New-TimeSpan -Minutes 4)
    $identity = [Security.Principal.WindowsIdentity]::GetCurrent().Name
    $principal = New-ScheduledTaskPrincipal -UserId $identity -LogonType Interactive -RunLevel Limited
    Register-ScheduledTask -TaskName $job.Name -Action $action -Trigger $trigger -Settings $settings -Principal $principal -Force
}
