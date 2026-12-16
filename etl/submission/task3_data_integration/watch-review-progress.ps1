param([string]$WorkDir=(Join-Path $PSScriptRoot 'output\review_clean_v2_full'),[switch]$ReadOnce)
$ErrorActionPreference='Stop'
function Read-ReviewProgress([string]$path=(Join-Path $WorkDir 'latest.json')) {
    $share=[IO.FileShare]::ReadWrite -bor [IO.FileShare]::Delete
    $stream=[IO.File]::Open($path,[IO.FileMode]::Open,[IO.FileAccess]::Read,$share)
    try{$r=New-Object IO.StreamReader($stream,[Text.Encoding]::UTF8);try{$r.ReadToEnd() | ConvertFrom-Json}finally{$r.Dispose()}}finally{$stream.Dispose()}
}
if($ReadOnce){Read-ReviewProgress | ConvertTo-Json -Depth 10;exit 0}
while($true){
    Clear-Host
    Write-Host 'Review ETL monitor. This window can be closed; keep the job window open.'
    try{
        $s=Read-ReviewProgress
        $connectionPath=Join-Path $WorkDir 'connection_state.json'
        if(Test-Path -LiteralPath $connectionPath){
            $connection=Read-ReviewProgress $connectionPath
            Write-Host "Last DB connection event: $($connection.state)  Attempt: $($connection.attempt)  Wait seconds: $($connection.wait_seconds)  Updated: $($connection.at)"
        }
        $powerPath=Join-Path $WorkDir 'power_request.json'
        if(Test-Path -LiteralPath $powerPath){
            $share=[IO.FileShare]::ReadWrite -bor [IO.FileShare]::Delete
            $stream=[IO.File]::Open($powerPath,[IO.FileMode]::Open,[IO.FileAccess]::Read,$share)
            try{$reader=New-Object IO.StreamReader($stream,[Text.Encoding]::UTF8);try{$power=$reader.ReadToEnd() | ConvertFrom-Json}finally{$reader.Dispose()}}finally{$stream.Dispose()}
            $owner=Get-Process -Id ([int]$power.pid) -ErrorAction SilentlyContinue
            $live=$owner -and $owner.StartTime.ToUniversalTime().ToFileTimeUtc().ToString() -eq [string]$power.created
            Write-Host "Job owner alive: $([bool]$live)  Power lease: $($power.state) (valid only while owner is alive)"
        }elseif(-not (Test-Path -LiteralPath (Join-Path $WorkDir 'active.lock'))){Write-Host 'No active job lock. Display may be from a stopped job; inspect the job log.' -ForegroundColor Yellow}
        $s | Select-Object stage,total,processed,mapped,logical_count,changed,quality_rows,batch_no,complete,checked_at | Format-List
        Write-Host ('Result GiB: {0:N2}  Free GiB: {1:N2}' -f ($s.disk.result_bytes/1GB),($s.disk.free_bytes/1GB))
        Write-Host 'Display only. reviews.sqlite is authoritative. Old progress does not prove a live job.'
    }catch{Write-Host $_.Exception.Message}
    Start-Sleep -Seconds 5
}
