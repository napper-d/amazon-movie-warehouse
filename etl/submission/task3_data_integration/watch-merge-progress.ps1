param([string]$WorkDir=(Join-Path $PSScriptRoot 'output\entity_merge_full'),[switch]$ReadOnce)
$ErrorActionPreference='Stop'
function Read-MergeProgress([string]$Path){
    # Atomic os.replace needs FILE_SHARE_DELETE on every concurrent reader.
    # Get-Content can keep a Windows handle that prevents the writer's rename.
    $share=[IO.FileShare]::ReadWrite -bor [IO.FileShare]::Delete
    $stream=[IO.File]::Open($Path,[IO.FileMode]::Open,[IO.FileAccess]::Read,$share)
    try{
        $reader=New-Object IO.StreamReader($stream,[Text.Encoding]::UTF8)
        try{return ($reader.ReadToEnd() | ConvertFrom-Json)}finally{$reader.Dispose()}
    }finally{$stream.Dispose()}
}
if($ReadOnce){
    Read-MergeProgress (Join-Path $WorkDir 'latest.json') | ConvertTo-Json -Depth 30
    exit 0
}
while($true){
    Clear-Host
    Write-Host 'Entity merge progress (display file; integration.sqlite is authoritative)'
    $path=Join-Path $WorkDir 'latest.json'
    if(Test-Path -LiteralPath $path){
        try{
            $s=Read-MergeProgress $path
            $s.phases | Format-Table name,last_batch,total_batches,finalized
            $s.counts | Format-List
            $s.decisions | Format-Table kind,decision,count
            Write-Host "Last update: $($s.checked_at)  Complete: $($s.complete)"
            Write-Host 'An old update/lock does not prove a live job. This window can be closed.'
        }catch{Write-Host $_}
    }else{Write-Host 'No integration progress yet.'}
    Start-Sleep -Seconds 5
}
