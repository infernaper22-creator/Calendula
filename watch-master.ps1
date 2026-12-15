# Vigila la master.mdb de Steam y actualiza la copia del servidor.
Set-Location $PSScriptRoot
$py = Get-Command py -ErrorAction SilentlyContinue
if (-not $py) {
    Write-Host "No se encuentra py.exe. Instala Python o ejecuta el script manualmente con Python 3."
    Read-Host "Pulsa Enter para salir"
    exit 1
}
& py -3 (Join-Path $PSScriptRoot "auto_update_master.py") --watch
