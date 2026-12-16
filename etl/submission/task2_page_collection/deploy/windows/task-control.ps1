param(
    [Parameter(Mandatory=$true)][ValidateSet('Identity','Register','Ensure','Query','Run')][string]$Action,
    [string]$Spec = ''
)
$ErrorActionPreference = 'Stop'
try {
    if ($Action -eq 'Identity') {
        @{sid=[Security.Principal.WindowsIdentity]::GetCurrent().User.Value} | ConvertTo-Json -Compress
        exit 0
    }
    $item = Get-Content -LiteralPath $Spec -Raw -Encoding UTF8 | ConvertFrom-Json
    if ($item.task_name -notmatch '^HW1-[A-Za-z0-9_-]+$') { throw 'Invalid task name' }
    $existing = Get-ScheduledTask -TaskName $item.task_name -TaskPath '\' -ErrorAction SilentlyContinue
    if ($existing -and $existing.Description -ne $item.description) { throw 'Unrelated task exists' }
    if ($existing -and $Action -ne 'Register') {
        if (@($existing.Actions).Count -ne 1) { throw 'Task action count changed' }
        $owner = $existing.Principal.UserId
        if ($owner -notmatch '^S-1-') { $owner = ([Security.Principal.NTAccount]$owner).Translate([Security.Principal.SecurityIdentifier]).Value }
        if ($owner -ne $item.sid -or $existing.Principal.RunLevel -ne 'Limited' -or $existing.Principal.LogonType -ne 'Interactive') { throw 'Task principal changed' }
        $legacy = ($existing.Actions.Execute -eq $item.legacy_python -and $existing.Actions.Arguments -eq $item.arguments)
        if (($existing.Actions.Execute -ne $item.python -or $existing.Actions.Arguments -ne $item.arguments) -and -not $legacy) { throw 'Task definition changed' }
    }
    if ($Action -eq 'Register') {
        if ($existing -and $existing.State -in @('Running','Queued')) { throw 'Task is active' }
        $principal = New-ScheduledTaskPrincipal -UserId $item.sid -LogonType Interactive -RunLevel Limited
        $options = @{
            ExecutionTimeLimit=[TimeSpan]::Zero
            MultipleInstances='IgnoreNew'
            AllowStartIfOnBatteries=$true
            DontStopIfGoingOnBatteries=$true
        }
        $settings = New-ScheduledTaskSettingsSet @options
        $taskAction = New-ScheduledTaskAction -Execute $item.python -Argument $item.arguments -WorkingDirectory $item.working_directory
        $task = New-ScheduledTask -Action $taskAction -Principal $principal -Settings $settings -Description $item.description
        Register-ScheduledTask -TaskName $item.task_name -TaskPath '\' -InputObject $task -Force | Out-Null
        @{registered=$item.task_name} | ConvertTo-Json -Compress
    } elseif ($Action -eq 'Ensure') {
        if (-not $existing) { throw 'Task not installed' }
        if ($existing.State -in @('Running','Queued')) { throw 'Task is active' }
        if ($legacy) {
            $taskAction = New-ScheduledTaskAction -Execute $item.python -Argument $item.arguments -WorkingDirectory $item.working_directory
            Set-ScheduledTask -TaskName $item.task_name -TaskPath '\' -Action $taskAction | Out-Null
        }
        @{hidden=$true;upgraded=[bool]$legacy} | ConvertTo-Json -Compress
    } elseif ($Action -eq 'Query') {
        if (-not $existing) { @{exists=$false} | ConvertTo-Json -Compress; exit 0 }
        $info = Get-ScheduledTaskInfo -TaskName $item.task_name -TaskPath '\'
        @{exists=$true;state=$existing.State.ToString();last_result=$info.LastTaskResult;last_run=$info.LastRunTime.ToString('o');needs_hidden_upgrade=[bool]$legacy} | ConvertTo-Json -Compress
    } else {
        if (-not $existing) { throw 'Task not installed' }
        if ($existing.Actions.Execute -ne $item.python -or $existing.Actions.Arguments -ne $item.arguments) { throw 'Task definition changed' }
        Start-ScheduledTask -TaskName $item.task_name -TaskPath '\'
        @{submitted=$item.task_name} | ConvertTo-Json -Compress
    }
    exit 0
} catch {
    @{failed='windows_task_api_failed';error_type=$_.Exception.GetType().Name} | ConvertTo-Json -Compress
    exit 1
}
