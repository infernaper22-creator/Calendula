param([Parameter(Mandatory=$true)][int]$RootProcessId, [ValidateRange(5,300)][int]$Seconds=30)
$ErrorActionPreference = 'Stop'
$root = Get-Process -Id $RootProcessId
$rows = @()
$previous = @{}
$clock = [Diagnostics.Stopwatch]::StartNew()
$last = $null
$logical = [Environment]::ProcessorCount
while ($clock.Elapsed.TotalSeconds -lt $Seconds) {
    $all = @(Get-CimInstance Win32_Process | Select-Object ProcessId,ParentProcessId)
    $ids = @($RootProcessId)
    do {
        $count = $ids.Count
        $ids = @($ids + @($all | Where-Object { $_.ParentProcessId -in $ids } | ForEach-Object { [int]$_.ProcessId }) | Sort-Object -Unique)
    } while ($ids.Count -gt $count)
    $procs = @(Get-Process -Id $ids -ErrorAction SilentlyContinue)
    $now = $clock.Elapsed.TotalSeconds
    $cpu = 0.0
    $current = @{}
    foreach ($p in $procs) {
        try {
            $key = "$($p.Id):$($p.StartTime.Ticks)"
            $current[$key] = [double]$p.CPU
            if ($previous.ContainsKey($key)) { $cpu += [Math]::Max(0, $current[$key] - $previous[$key]) }
        } catch { }
    }
    $pct = $null
    if ($null -ne $last -and $now -gt $last) { $pct = [Math]::Round(100*$cpu/($now-$last)/$logical,2) }
    $rows += [pscustomobject]@{seconds=[Math]::Round($now,2); processes=$procs.Count; working_mib=[Math]::Round((($procs | Measure-Object WorkingSet64 -Sum).Sum)/1MB,2); private_mib=[Math]::Round((($procs | Measure-Object PrivateMemorySize64 -Sum).Sum)/1MB,2); cpu_percent_observed=$pct}
    $previous = $current
    $last = $now
    Start-Sleep -Seconds 1
}
[pscustomobject]@{root_pid=$RootProcessId; logical_processors=$logical; samples=$rows; caveat='CPU excludes new and exited processes between samples; working set may double count shared pages. Private bytes are not resident memory.'} | ConvertTo-Json -Depth 4
