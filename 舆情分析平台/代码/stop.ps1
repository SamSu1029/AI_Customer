$ErrorActionPreference='Stop'
$recordPath=Join-Path $PSScriptRoot 'runtime\processes.json'
if (!(Test-Path -LiteralPath $recordPath)) { Write-Output '没有本项目进程记录'; exit }
$records=@(Get-Content -LiteralPath $recordPath -Raw | ConvertFrom-Json)
[Array]::Reverse($records)
foreach ($record in $records) {
  $process=Get-Process -Id $record.id -ErrorAction SilentlyContinue
  if (!$process) { continue }
  if ($process.Path -eq $record.path -and $process.StartTime.ToUniversalTime().Ticks.ToString() -eq $record.started) {
    Stop-Process -Id $record.id
    Write-Output "已停止本项目进程 $($record.id)"
  } else { Write-Output "进程标识已变化，未停止 $($record.id)" }
}
