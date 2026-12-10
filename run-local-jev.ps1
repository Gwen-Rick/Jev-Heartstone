param(
    [string] $ServerExe = (Join-Path $PSScriptRoot 'log\local-jev\llama-b13099-vulkan\llama-server.exe'),
    [string] $Model = (Join-Path $PSScriptRoot 'log\local-jev\Qwen3.5-2B-Q4_K_M.gguf'),
    [string] $PythonExe = (Join-Path $PSScriptRoot '.venv\Scripts\python.exe'),
    [ValidateRange(0, 99)] [int] $GpuLayers = 99,
    [string] $Device = 'Vulkan0',
    [switch] $Web
)

$ErrorActionPreference = 'Stop'
$modelAlias = 'qwen3.5-2b-local'
$modelFile = 'Qwen3.5-2B-Q4_K_M.gguf'
$baseUrl = 'http://127.0.0.1:8766'
$serverProcess = $null
$previousBackend = $env:HS_DECISION_BACKEND
$logDir = Join-Path $PSScriptRoot 'log\local-jev'

function Test-LocalJev {
    try {
        $health = Invoke-RestMethod -Uri "$baseUrl/health" -TimeoutSec 2
        return $health.status -eq 'ok'
    } catch {
        return $false
    }
}

Push-Location -LiteralPath $PSScriptRoot
try {
    if (-not (Test-Path -LiteralPath $PythonExe -PathType Leaf) -and -not $PSBoundParameters.ContainsKey('PythonExe')) {
        $availablePython = Get-Command python -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
        if ($availablePython) { $PythonExe = $availablePython.Source }
    }
    if (-not (Test-Path -LiteralPath $PythonExe -PathType Leaf)) {
        throw 'Project Python was not found. Install the Python 3.12 dependencies or pass -PythonExe.'
    }
    if (-not (Test-LocalJev)) {
        if (-not (Test-Path -LiteralPath $ServerExe -PathType Leaf)) {
            throw 'llama-server.exe was not found. See the local Jev setup in README.md.'
        }
        if (-not (Test-Path -LiteralPath $Model -PathType Leaf)) {
            throw 'Qwen3.5-2B-Q4_K_M.gguf was not found. See the local Jev setup in README.md.'
        }
        $serverPath = (Resolve-Path -LiteralPath $ServerExe).ProviderPath
        $modelPath = (Resolve-Path -LiteralPath $Model).ProviderPath
        New-Item -Path $logDir -ItemType Directory -Force | Out-Null
        $serverArgs = @(
            '-m', ('"' + $modelPath + '"'), '--alias', $modelAlias,
            '--host', '127.0.0.1', '--port', '8766', '--jinja', '--no-webui', '--offline',
            '-c', '8192', '-np', '1', '-ngl', $GpuLayers
        )
        $serverArgs += @('--device', $(if ($GpuLayers -eq 0) { 'none' } else { $Device }))
        $serverProcess = Start-Process -FilePath $serverPath -ArgumentList $serverArgs `
            -WorkingDirectory (Split-Path -Parent $serverPath) -PassThru -WindowStyle Hidden `
            -RedirectStandardOutput (Join-Path $logDir 'launcher-server.out.log') `
            -RedirectStandardError (Join-Path $logDir 'launcher-server.err.log')
        Write-Host 'Loading local Qwen3.5-2B...'
        $deadline = [DateTime]::UtcNow.AddSeconds(90)
        while (-not (Test-LocalJev)) {
            if ($serverProcess.HasExited -or [DateTime]::UtcNow -ge $deadline) {
                throw "Local model failed to start. See $logDir\launcher-server.err.log"
            }
            Start-Sleep -Milliseconds 350
        }
    }

    $models = Invoke-RestMethod -Uri "$baseUrl/v1/models" -TimeoutSec 3
    if (-not ($models.data | Where-Object { $_.id -eq $modelAlias -or $_.id -like "*$modelFile" })) {
        throw 'Port 8766 is serving a different model. Start the Qwen3.5-2B server on that port.'
    }
    if ($serverProcess) {
        Write-Host 'Warming up local inference...'
        $warmup = @{
            prompt = ('Choose the best numbered option given the current board. ' * 5) + 'Best answer: ['
            n_predict = 1
            n_probs = 1
            temperature = 0
        } | ConvertTo-Json -Compress
        Invoke-RestMethod -Uri "$baseUrl/completion" -Method Post -ContentType 'application/json' `
            -Body $warmup -TimeoutSec 75 | Out-Null
    }
    $env:HS_DECISION_BACKEND = 'local_jev'
    $appArgs = @('main.py')
    if ($Web) { $appArgs += '--web' }
    & $PythonExe @appArgs
    if ($LASTEXITCODE -ne 0) { throw "Desktop pet exited with code $LASTEXITCODE" }
} finally {
    $env:HS_DECISION_BACKEND = $previousBackend
    if ($serverProcess -and -not $serverProcess.HasExited) {
        Stop-Process -InputObject $serverProcess
    }
    Pop-Location
}
