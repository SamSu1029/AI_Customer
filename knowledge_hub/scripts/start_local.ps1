$ErrorActionPreference = 'Stop'
$env:PYTHONIOENCODING = 'utf-8'
$projectRoot = Split-Path -Parent $PSScriptRoot
$backendRoot = Join-Path $projectRoot 'backend'
$pythonPath = Join-Path $backendRoot '.venv\Scripts\python.exe'
$logRoot = Join-Path $projectRoot 'logs'
$recordPath = Join-Path $logRoot 'runtime-v1.json'
foreach ($port in @(18500, 18510)) {
    if (Get-NetTCPConnection -State Listen -LocalPort $port -ErrorAction SilentlyContinue) {
        throw "Port $port is occupied. No process was stopped."
    }
}
if (Test-Path -LiteralPath $recordPath) {
    $oldRecord = Get-Content -LiteralPath $recordPath -Raw | ConvertFrom-Json
    foreach ($entry in $oldRecord.processes) {
        if (Get-Process -Id $entry.pid -ErrorAction SilentlyContinue) {
            throw 'A recorded process still exists. Check it before starting another runtime.'
        }
    }
}
New-Item -ItemType Directory -Force -Path $logRoot | Out-Null
$cacheRoot = Join-Path $projectRoot '.cache'
New-Item -ItemType Directory -Force -Path $cacheRoot | Out-Null
& (Join-Path $PSScriptRoot 'pg_tunnel.ps1')
Push-Location $backendRoot
try {
    & $pythonPath -m scripts.check_runtime
    if ($LASTEXITCODE -ne 0) { throw 'Runtime preflight failed.' }
} finally { Pop-Location }
$nodePath = (Get-Command node.exe).Source
$vitePath = Join-Path $projectRoot 'frontend\node_modules\vite\bin\vite.js'
if (-not (Test-Path -LiteralPath $vitePath)) { throw 'Install frontend dependencies first.' }
$items = @(
    @{name='api'; exe=$pythonPath; cwd=$backendRoot; args=@('-m','uvicorn','app.main:create_app','--factory','--host','127.0.0.1','--port','18500')},
    @{name='ingestion'; exe=$pythonPath; cwd=$backendRoot; args=@('-m','celery','-A','app.worker_app:celery_app','worker','-Q','hub_ingestion','-P','threads','--concurrency','2','--hostname','hub-ingestion@%h','-l','INFO','--without-gossip','--without-mingle')},
    @{name='query'; exe=$pythonPath; cwd=$backendRoot; args=@('-m','celery','-A','app.worker_app:celery_app','worker','-Q','hub_query','-P','solo','--concurrency','1','--hostname','hub-query@%h','-l','INFO','--without-gossip','--without-mingle')},
    @{name='beat'; exe=$pythonPath; cwd=$backendRoot; args=@('-m','celery','-A','app.worker_app:celery_app','beat','-l','INFO','--schedule',(Join-Path $cacheRoot 'hub-celerybeat'))},
    @{name='frontend'; exe=$nodePath; cwd=(Join-Path $projectRoot 'frontend'); args=@($vitePath,'--host','127.0.0.1','--port','18510','--strictPort')}
)
$started = @()
try {
    foreach ($item in $items) {
        $process = Start-Process -FilePath $item.exe -ArgumentList $item.args -WorkingDirectory $item.cwd -WindowStyle Hidden -PassThru -RedirectStandardOutput (Join-Path $logRoot ($item.name + '.out.log')) -RedirectStandardError (Join-Path $logRoot ($item.name + '.err.log'))
        $started += @{name=$item.name; pid=$process.Id; executable=$item.exe; started_at=$process.StartTime.ToUniversalTime().ToString('o')}
        @{project=$projectRoot; processes=$started} | ConvertTo-Json -Depth 4 | Set-Content -LiteralPath $recordPath -Encoding UTF8
    }
    Start-Sleep -Seconds 2
    foreach ($entry in $started) {
        if (-not (Get-Process -Id $entry.pid -ErrorAction SilentlyContinue)) { throw "Process $($entry.name) exited; check its log." }
    }
} catch {
    # Stop only processes launched in this invocation and still matching creation time.
    foreach ($entry in $started) {
        $process = Get-Process -Id $entry.pid -ErrorAction SilentlyContinue
        if ($process -and $process.StartTime.ToUniversalTime().ToString('o') -eq $entry.started_at) { Stop-Process -Id $entry.pid }
    }
    throw
}
Write-Output 'Knowledge Hub started: http://127.0.0.1:18510; API http://127.0.0.1:18500'
