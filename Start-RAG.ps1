param([switch]$Background)
$ErrorActionPreference = 'Stop'
$root = $PSScriptRoot
$profilePath = Join-Path $root 'rag_runtime.json'
if (-not (Test-Path -LiteralPath $profilePath)) {
    throw 'RAG runtime is not configured. See RAG_MULTI_AGENT.md.'
}
$runtime = Get-Content -LiteralPath $profilePath -Raw | ConvertFrom-Json
$healthUrl = 'http://127.0.0.1:' + $runtime.port + '/health'
try {
    $health = Invoke-RestMethod -Uri $healthUrl -TimeoutSec 2
    if ($health.model -ne $runtime.model_id) { throw 'The embedding port is occupied by a different model.' }
    Write-Output ('Embedding service is ready: ' + $health.model)
    exit 0
} catch {
    if ($_.Exception.Message -eq 'The embedding port is occupied by a different model.') { throw }
}
if (-not (Test-Path -LiteralPath $runtime.python) -or -not (Test-Path -LiteralPath $runtime.model_dir)) {
    throw 'The configured Python interpreter or embedding model directory is missing.'
}
$entry = Join-Path $root 'embedding_server.py'
if (-not $Background) {
    & $runtime.python -B $entry --model $runtime.model_dir --model-id $runtime.model_id --port $runtime.port
    exit $LASTEXITCODE
}
$logs = Join-Path $root '.migration'
New-Item -ItemType Directory -Path $logs -Force | Out-Null
$arguments = @('-B', ('"' + $entry + '"'), '--model', ('"' + $runtime.model_dir + '"'),
    '--model-id', $runtime.model_id, '--port', [string]$runtime.port)
$process = Start-Process -FilePath $runtime.python -ArgumentList $arguments -WindowStyle Hidden -PassThru `
    -RedirectStandardOutput (Join-Path $logs 'embedding.stdout.log') `
    -RedirectStandardError (Join-Path $logs 'embedding.stderr.log')
for ($attempt = 0; $attempt -lt 50; $attempt++) {
    if ($process.HasExited) { throw 'Embedding service exited. Check .migration/embedding.stderr.log.' }
    try {
        $health = Invoke-RestMethod -Uri $healthUrl -TimeoutSec 1
        if ($health.model -eq $runtime.model_id) {
            Write-Output ('Embedding service is ready: ' + $health.model)
            exit 0
        }
    } catch { }
    Start-Sleep -Milliseconds 700
}
throw 'Embedding startup is taking longer than expected. Check .migration/embedding.stderr.log.'
