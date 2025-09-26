param(
    [string]$TaskName = "IDMSClaimPoller",
    [string]$PythonPath = "C:\\Python311\\python.exe",
    [string]$ProjectDir = "D:\\Projects\\Python\\Infotech\\IDMSClaimStatus",
    [string]$EnvPath = "",
    [string]$DbPath = ""
)

# Resolve defaults
if (-not $EnvPath -or $EnvPath.Trim() -eq "") {
    $EnvPath = Join-Path $ProjectDir ".env"
}
if (-not $DbPath -or $DbPath.Trim() -eq "") {
    $DbPath = Join-Path $ProjectDir "data\\idms.sqlite"
}
$ScriptPath = Join-Path $ProjectDir "main.py"

if (-not (Test-Path $PythonPath)) { Write-Error "Python not found: $PythonPath"; exit 1 }
if (-not (Test-Path $ScriptPath)) { Write-Error "Script not found: $ScriptPath"; exit 1 }

# Build arguments. Use absolute DB path to avoid Task Scheduler working dir issues.
$Arguments = "`"$ScriptPath`" poll --env `"$EnvPath`" --db `"$DbPath`""

# Create action and trigger (repeat every 10 minutes indefinitely)
$Action = New-ScheduledTaskAction -Execute $PythonPath -Argument $Arguments
$Trigger = New-ScheduledTaskTrigger -Once -At (Get-Date).Date.AddMinutes(1) -RepetitionInterval (New-TimeSpan -Minutes 10) -RepetitionDuration ([TimeSpan]::MaxValue)

# Principal: current user, interactive logon. Use -RunLevel Highest if needed.
$Principal = New-ScheduledTaskPrincipal -UserId $env:USERNAME -LogonType Interactive -RunLevel LeastPrivilege

Register-ScheduledTask -TaskName $TaskName -Action $Action -Trigger $Trigger -Principal $Principal -Force | Out-Null

Write-Host "Scheduled task '$TaskName' registered." -ForegroundColor Green
Write-Host "Action: $PythonPath $Arguments"

