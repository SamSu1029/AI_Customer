param([switch]$Stop)
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$recordPath = Join-Path $root 'logs\pg-tunnel-process.json'
$scriptPath = Join-Path $PSScriptRoot 'ssh_pg_tunnel.py'
$credentials = Join-Path $root '.cache\vm-connection.json'
$pythonPath = 'D:\Download\anaconda3\python.exe'
if ($Stop) {
    if (-not (Test-Path -LiteralPath $recordPath)) { throw 'No owned tunnel record.' }
    $record = Get-Content -LiteralPath $recordPath -Raw | ConvertFrom-Json
    $process = Get-Process -Id $record.pid -ErrorAction SilentlyContinue
    if (-not $process) { return }
    $info = Get-CimInstance Win32_Process -Filter "ProcessId = $($record.pid)"
    if ($info.ExecutablePath -ne $pythonPath -or -not $info.CommandLine.Contains($scriptPath) -or $process.StartTime.ToUniversalTime() -ne ([datetimeoffset]$record.started_at).UtcDateTime) {
        throw 'Tunnel process identity changed; refusing to stop it.'
    }
    Stop-Process -Id $record.pid
    return
}
if (Get-NetTCPConnection -LocalPort 18532 -State Listen -ErrorAction SilentlyContinue) { return }
if (-not (Test-Path -LiteralPath $credentials)) { throw 'Configure this project .cache/vm-connection.json first.' }
$process = Start-Process -FilePath $pythonPath -ArgumentList @('-B','-W','ignore','-u',$scriptPath,'--credentials',$credentials) -WorkingDirectory $root -WindowStyle Hidden -PassThru -RedirectStandardOutput (Join-Path $root 'logs\pg-tunnel.out.log') -RedirectStandardError (Join-Path $root 'logs\pg-tunnel.err.log')
@{pid=$process.Id;started_at=$process.StartTime.ToUniversalTime().ToString('o');executable=$pythonPath;port=18532} | ConvertTo-Json | Set-Content -LiteralPath $recordPath -Encoding UTF8
for ($attempt=0; $attempt -lt 20; $attempt++) {
    if (Get-NetTCPConnection -LocalPort 18532 -State Listen -ErrorAction SilentlyContinue) { return }
    if ($process.HasExited) { throw 'PostgreSQL tunnel exited; check pg-tunnel.err.log.' }
    Start-Sleep -Milliseconds 250
}
throw 'PostgreSQL tunnel startup timed out.'
