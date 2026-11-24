param(
  [switch]$EnableLive,
  [string]$ModelConfigPath = (Join-Path $PSScriptRoot 'config\model.env'),
  [string]$RuntimePath = '',
  [ValidatePattern('\S')][string]$LlmModel = 'qwen3.8-max'
)
$ErrorActionPreference = 'Stop'
$projectRoot = $PSScriptRoot
$projectPython = Join-Path $projectRoot '.venv\Scripts\python.exe'
if (!(Test-Path -LiteralPath $projectPython)) { throw '请先按README安装本项目.venv依赖' }
$env:PYTHONUTF8='1'
$env:OPINION_RUNTIME=if ($RuntimePath) { [IO.Path]::GetFullPath($RuntimePath) } else { Join-Path $projectRoot 'runtime' }
$env:OPINION_ALLOW_PAID='0'
$env:OPINION_MODEL_CONFIG=''
$env:OPINION_LLM_MODEL_OVERRIDE=$LlmModel
if ($EnableLive) {
  if (!(Test-Path -LiteralPath $ModelConfigPath)) { throw '指定的模型配置文件不存在' }
  $env:OPINION_MODEL_CONFIG=$ModelConfigPath
  $env:OPINION_ALLOW_PAID='1'
}
& $projectPython -c "import socket; s=socket.socket(); s.bind(('127.0.0.1',8765)); s.close()"
if ($LASTEXITCODE -ne 0) { throw '8765端口已使用；没有停止任何其他服务' }
$logs=Join-Path $projectRoot 'runtime\logs'
New-Item -ItemType Directory -Path $logs -Force | Out-Null
$apiProcess=Start-Process -FilePath $projectPython -ArgumentList @('-m','uvicorn','app.main:app','--host','127.0.0.1','--port','8765') -WorkingDirectory (Join-Path $projectRoot 'backend') -WindowStyle Hidden -RedirectStandardOutput (Join-Path $logs 'api.out.log') -RedirectStandardError (Join-Path $logs 'api.err.log') -PassThru
$workerProcess=Start-Process -FilePath $projectPython -ArgumentList @('-m','app.worker') -WorkingDirectory (Join-Path $projectRoot 'backend') -WindowStyle Hidden -RedirectStandardOutput (Join-Path $logs 'worker.out.log') -RedirectStandardError (Join-Path $logs 'worker.err.log') -PassThru
Start-Sleep -Milliseconds 500
$ownedProcesses=@($apiProcess,$workerProcess)
foreach ($parentProcess in @($apiProcess,$workerProcess)) {
  $children=Get-CimInstance Win32_Process -Filter "ParentProcessId = $($parentProcess.Id)"
  foreach ($child in $children) {
    if ($child.Name -eq 'python.exe') { $ownedProcesses+=Get-Process -Id $child.ProcessId }
  }
}
$processRecords=$ownedProcesses | ForEach-Object { @{ id=$_.Id; started=$_.StartTime.ToUniversalTime().Ticks.ToString(); path=$_.Path } }
$processRecords | ConvertTo-Json | Set-Content -LiteralPath (Join-Path $projectRoot 'runtime\processes.json') -Encoding utf8
Write-Output '本地工作台：http://127.0.0.1:8765'
Write-Output '演示账号 analyst / pr / admin，密码见README；默认回放。'
if ($EnableLive) { Write-Output '真实模型已启用：仅读指定配置的模型连接字段，密钥不输出，调用受任务预算约束。' }
