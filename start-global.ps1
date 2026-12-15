# UmamusumePS Global: sincroniza master.mdb y arranca el launcher oficial del proyecto.
# Los catálogos del panel (Umas, supports, gacha/banners) heredarán esta misma DB.
Set-Location $PSScriptRoot

# Propaga --game-dir al detector para que pueda localizar la DB antes del launcher.
for ($i = 0; $i -lt $args.Count; $i++) {
    if ($args[$i] -eq '--game-dir' -and ($i + 1) -lt $args.Count) {
        $env:UMA_GAME_DIR = $args[$i + 1]
        break
    }
}

$pythonExe = $null
$pythonPrefix = @()
foreach ($candidate in @(@('py', '-3'), @('python'), @('python3'))) {
    $exe = $candidate[0]
    if (-not (Get-Command $exe -ErrorAction SilentlyContinue)) { continue }
    $prefix = @($candidate | Select-Object -Skip 1)
    & $exe @prefix -c 'import sys; sys.exit(sys.version_info < (3, 11))' 2>$null
    if ($LASTEXITCODE -eq 0) { $pythonExe = $exe; $pythonPrefix = $prefix; break }
}
if (-not $pythonExe) {
    Write-Host 'Python 3.11 o superior es obligatorio.' -ForegroundColor Red
    Read-Host 'Pulsa Enter para cerrar'
    exit 1
}

$updater = Join-Path $PSScriptRoot 'auto_update_master.py'
if (Test-Path $updater) {
    Write-Host ''
    Write-Host '=== Sincronizando master.mdb de Steam con UmamusumePS ===' -ForegroundColor Cyan
    & $pythonExe @pythonPrefix $updater
    if ($LASTEXITCODE -ne 0) {
        Write-Host 'La sincronizacion no se pudo completar. Se cancela el arranque para evitar cargar una DB incorrecta.' -ForegroundColor Red
        Read-Host 'Pulsa Enter para cerrar'
        exit $LASTEXITCODE
    }
}

$serverMdb = Join-Path $PSScriptRoot 'master.mdb'
if (-not (Test-Path $serverMdb)) {
    Write-Host "No existe $serverMdb. No se puede iniciar el servidor." -ForegroundColor Red
    Read-Host 'Pulsa Enter para cerrar'
    exit 2
}
# launcher.py respetará esta ruta; los workers del panel heredan MASTER_MDB_PATH.
$env:MASTER_MDB_PATH = $serverMdb
$env:UMA_REGION = 'global'

foreach ($candidate in @(@('py', '-3'), @('python'), @('python3'))) {
    $exe = $candidate[0]
    if (-not (Get-Command $exe -ErrorAction SilentlyContinue)) { continue }
    $prefix = @($candidate | Select-Object -Skip 1)
    & $exe @prefix -c 'import sys; sys.exit(sys.version_info < (3, 11))' 2>$null
    if ($LASTEXITCODE -eq 0) {
        & $exe @prefix server/launcher.py --region global @args
        if ($LASTEXITCODE -ne 0) { Read-Host 'Pulsa Enter para cerrar' }
        exit $LASTEXITCODE
    }
}
Write-Host 'Python 3.11 o superior es obligatorio.' -ForegroundColor Red
Read-Host 'Pulsa Enter para cerrar'
exit 1
