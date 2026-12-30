# detener_pos.ps1 — Detiene el servidor local y el túnel HTTPS iniciados por iniciar_pos.ps1.
$datos = Join-Path (Split-Path -Parent $MyInvocation.MyCommand.Path) "datos"
foreach ($nombre in @("servidor.pid", "tunel.pid", "ngrok.pid")) {
    $archivo = Join-Path $datos $nombre
    if (Test-Path $archivo) {
        $procId = 0
        [void][int]::TryParse((Get-Content $archivo -ErrorAction SilentlyContinue | Select-Object -First 1), [ref]$procId)
        if ($procId -gt 0) {
            & taskkill /PID $procId /T /F 2>$null | Out-Null
            Write-Host "Detenido PID $procId ($nombre)"
        }
        Remove-Item $archivo -Force -ErrorAction SilentlyContinue
    }
}
Remove-Item (Join-Path $datos "url_publica.txt") -Force -ErrorAction SilentlyContinue
Write-Host "Listo: punto de venta detenido."
