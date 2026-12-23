<#
BayOne VALIQE: Windows Task Scheduler task that starts the portal at sign-in and restarts it when it fails. NOT run by
VALIQE. Run it once from an elevated PowerShell, either:
  - with -StartScript <home>\start-valiqe.ps1 (written by deploy\setup.ps1, which calls this with -RegisterTask), or
  - with -ValiqeDir and -DataDir (or the placeholders below replaced) to run the portal directly.
A scheduled task runs in a user's desktop session, so the recorder, the scan browser and headed runs keep working;
a Windows service (session 0) cannot show a browser.
#>
param(
    [string]$ValiqeDir = '<VALIQE_DIR>',
    [string]$DataDir = '<DATA_DIR>',
    [string]$User = '<SERVICE_USER>',
    [string]$StartScript = ''
)

if ($StartScript) {
    $action = New-ScheduledTaskAction -Execute 'powershell.exe' `
        -Argument "-NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File `"$StartScript`""
} else {
    $action = New-ScheduledTaskAction -Execute "$ValiqeDir\.venv\Scripts\python.exe" `
        -Argument "agent\intelligence\run_platform.py --data `"$DataDir`"" -WorkingDirectory $ValiqeDir
}
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $User
$settings = New-ScheduledTaskSettingsSet -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) `
    -ExecutionTimeLimit ([TimeSpan]::Zero) -StartWhenAvailable
Register-ScheduledTask -TaskName 'BayOne VALIQE' -Action $action -Trigger $trigger -Settings $settings -User $User
