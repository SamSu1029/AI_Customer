$ErrorActionPreference = 'Stop'
$projectRoot = Split-Path -Parent $PSScriptRoot
$recordPath = Join-Path $projectRoot 'logs\runtime-v1.json'
if (-not (Test-Path -LiteralPath $recordPath)) { throw 'No v1 runtime record found.' }
$record = Get-Content -LiteralPath $recordPath -Raw -Encoding UTF8 | ConvertFrom-Json
if ($record.project -ne $projectRoot) { throw 'Runtime record belongs to another project.' }

function Stop-PythonLauncherChildren($launcher, $process) {
    if ($launcher.Name -ne 'python.exe') { return }
    $commandPattern = '^\s*(?:"[^"]+"|[^\s"]+)\s+(?<args>.+)$'
    $arguments = [regex]::Match($launcher.CommandLine, $commandPattern)
    if (-not $arguments.Success) { return }

    $children = Get-CimInstance Win32_Process -Filter "ParentProcessId = $($process.Id) AND Name = 'python.exe'"
    foreach ($candidate in $children) {
        if ($candidate.Name -ne 'python.exe' -or $candidate.ParentProcessId -ne $process.Id) { continue }
        $childArguments = [regex]::Match($candidate.CommandLine, $commandPattern)
        if (-not $childArguments.Success -or $childArguments.Groups['args'].Value -cne $arguments.Groups['args'].Value) {
            continue
        }
        $child = Get-Process -Id $candidate.ProcessId -ErrorAction SilentlyContinue
        if (-not $child -or $child.Path -ne $candidate.ExecutablePath -or $child.StartTime -lt $process.StartTime) {
            continue
        }
        $current = Get-CimInstance Win32_Process -Filter "ProcessId = $($child.Id)"
        if ($current.Name -ne 'python.exe' -or $current.ParentProcessId -ne $process.Id -or
            $current.CreationDate -ne $candidate.CreationDate -or
            $current.ExecutablePath -ne $candidate.ExecutablePath -or $current.CommandLine -cne $candidate.CommandLine) {
            continue
        }
        Stop-Process -InputObject $child
    }
}

foreach ($entry in $record.processes) {
    $process = Get-Process -Id $entry.pid -ErrorAction SilentlyContinue
    if (-not $process) { continue }
    $info = Get-CimInstance Win32_Process -Filter "ProcessId = $($entry.pid)"
    $commandMatches = switch ($entry.name) {
        'api' { $info.CommandLine -like '*uvicorn app.main:create_app*--port 18500*' }
        'ingestion' {
            $info.CommandLine -like '*app.worker_app:celery_app*worker*-Q hub_ingestion *' -and
                $info.CommandLine -match '(?:^|\s)-P\s+(?:solo|threads)(?:\s|$)'
        }
        'query' { $info.CommandLine -like '*app.worker_app:celery_app*worker*-Q hub_query*-P solo*' }
        'beat' { $info.CommandLine -like '*app.worker_app:celery_app*beat*' }
        'frontend' { $info.CommandLine.Contains((Join-Path $projectRoot 'frontend\node_modules\vite\bin\vite.js')) }
        default { $false }
    }
    if (-not $commandMatches -or $info.ExecutablePath -ne $entry.executable -or $process.StartTime.ToUniversalTime() -ne ([datetimeoffset]$entry.started_at).UtcDateTime) {
        throw "Process identity changed for $($entry.name); refusing to stop it."
    }
    Stop-PythonLauncherChildren $info $process
    # A launcher may exit as soon as its Python child exits.
    if (-not $process.HasExited) {
        try { Stop-Process -InputObject $process }
        catch { if (-not $process.HasExited) { throw } }
    }
    Write-Output "Stopped owned $($entry.name) process."
}
