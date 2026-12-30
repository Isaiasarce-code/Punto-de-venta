# estado_pos.ps1 — Muestra si el punto de venta y el túnel están activos.
$puerto = if ($env:PORT) { [int]$env:PORT } else { 5000 }
$datos = Join-Path (Split-Path -Parent $MyInvocation.MyCommand.Path) "datos"
$local = $false
try {
    $r = Invoke-WebRequest "http://127.0.0.1:$puerto/salud" -UseBasicParsing -TimeoutSec 2
    if ($r.StatusCode -eq 200) { $local = $true }
} catch { }

$publica = $null
$archivo = Join-Path $datos "url_publica.txt"
if (Test-Path $archivo) { $publica = (Get-Content $archivo -ErrorAction SilentlyContinue | Select-Object -First 1) }

Write-Host ("Servidor local : " + ($(if ($local) { "✅ activo en http://127.0.0.1:$puerto" } else { "❌ detenido" })))
Write-Host ("Túnel público  : " + ($(if ($publica) { "✅ $publica" } else { "— no activo (revisa /conexion o datos\tunel-error.log)" })))
if (-not $local) { Write-Host "Para iniciarlo: ejecuta iniciar_pos.ps1" }
