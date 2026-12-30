# iniciar_pos.ps1 — Levanta el punto de venta (servidor local + túnel HTTPS) y abre el navegador.
# Uso: clic derecho -> "Ejecutar con PowerShell"  o  powershell -ExecutionPolicy Bypass -File .\iniciar_pos.ps1
# Túnel: Cloudflare Quick Tunnel (cloudflared) si está instalado; si no, ngrok; si no, solo local/red local.
param([switch]$NoBrowser)
$ErrorActionPreference = 'Stop'
$AppDir = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $AppDir

$uv = "C:\Users\chaia\AppData\Local\Microsoft\WinGet\Packages\astral-sh.uv_Microsoft.Winget.Source_8wekyb3d8bbwe\uv.exe"
if (-not (Test-Path $uv)) { $uv = (Get-Command uv -ErrorAction SilentlyContinue).Source }
if (-not $uv) { Write-Host "❌ No se encontró 'uv'. Instálalo con: winget install astral-sh.uv"; exit 1 }

$cloudflared = Join-Path $env:LOCALAPPDATA "cloudflared\cloudflared.exe"
if (-not (Test-Path $cloudflared)) { $cloudflared = (Get-Command cloudflared -ErrorAction SilentlyContinue).Source }
$ngrok = "C:\Users\chaia\AppData\Local\Microsoft\WinGet\Packages\Ngrok.Ngrok_Microsoft.Winget.Source_8wekyb3d8bbwe\ngrok.exe"
if (-not (Test-Path $ngrok)) { $ngrok = (Get-Command ngrok -ErrorAction SilentlyContinue).Source }

$datos = Join-Path $AppDir "datos"
New-Item -ItemType Directory -Force -Path $datos | Out-Null
$puerto = if ($env:PORT) { [int]$env:PORT } else { 5000 }
$pidServer = Join-Path $datos "servidor.pid"
$pidTunel = Join-Path $datos "tunel.pid"
$urlArchivo = Join-Path $datos "url_publica.txt"

function PuertoActivo($p) {
    try {
        $c = New-Object Net.Sockets.TcpClient
        $c.Connect("127.0.0.1", $p)
        $c.Close()
        return $true
    } catch { return $false }
}

# Detener instancias previas lanzadas por este script.
foreach ($f in @($pidServer, $pidTunel, (Join-Path $datos "ngrok.pid"))) {
    if (Test-Path $f) {
        $pidOld = 0
        [void][int]::TryParse((Get-Content $f -ErrorAction SilentlyContinue | Select-Object -First 1), [ref]$pidOld)
        if ($pidOld -gt 0) { & taskkill /PID $pidOld /T /F 2>$null | Out-Null }
        Remove-Item $f -Force -ErrorAction SilentlyContinue
    }
}
Remove-Item $urlArchivo -Force -ErrorAction SilentlyContinue
Start-Sleep -Milliseconds 600

if (PuertoActivo $puerto) {
    Write-Host "El puerto $puerto ya está en uso por otro proceso. Ciérralo o define `$env:PORT = 5001 y vuelve a intentar."
    exit 1
}

# 1) Servidor local (waitress)
$logSrv = Join-Path $datos "servidor.log"
$logErrSrv = Join-Path $datos "servidor-error.log"
$env:POS_HOST = "0.0.0.0"
$env:PORT = "$puerto"
$procSrv = Start-Process -FilePath $uv -ArgumentList @("run", "python", "app.py") `
    -WorkingDirectory $AppDir -WindowStyle Hidden -RedirectStandardOutput $logSrv -RedirectStandardError $logErrSrv -PassThru
$procSrv.Id | Set-Content $pidServer -Encoding ascii

$listo = $false
for ($i = 0; $i -lt 60; $i++) {
    try {
        $r = Invoke-WebRequest "http://127.0.0.1:$puerto/salud" -UseBasicParsing -TimeoutSec 2
        if ($r.StatusCode -eq 200) { $listo = $true; break }
    } catch { }
    Start-Sleep -Milliseconds 500
}
if (-not $listo) {
    Write-Host "❌ El servidor no respondió. Revisa: $logErrSrv"
    Get-Content $logErrSrv -ErrorAction SilentlyContinue | Select-Object -Last 12 | ForEach-Object { Write-Host "  $_" }
    exit 1
}
Write-Host "✅ Servidor local activo: http://127.0.0.1:$puerto"

# 2) Túnel HTTPS para usarlo desde el celular / internet
$publica = $null
$tunelUsado = $null

if ($ngrok) {
    # 1º ngrok: config propia del POS con API local en 4041 (evita choques con otro ngrok en 4040).
    $ngrokCfg = Join-Path $datos "ngrok-pos.yml"
    $userCfg = Join-Path $env:LOCALAPPDATA "ngrok\ngrok.yml"
    $cfgArgs = @()
    if (Test-Path $userCfg) {
        $tokenLine = Get-Content $userCfg | Where-Object { $_ -match '^\s*authtoken\s*:' } | Select-Object -First 1
        if ($tokenLine) {
            "version: `"2`"`n$($tokenLine.Trim())`nweb_addr: 127.0.0.1:4041" | Set-Content $ngrokCfg -Encoding ascii
            $cfgArgs = @("--config", "`"$ngrokCfg`"")
        }
    }
    $logNg = Join-Path $datos "ngrok.log"
    $logErrNg = Join-Path $datos "ngrok-error.log"
    Remove-Item $logNg, $logErrNg -Force -ErrorAction SilentlyContinue
    $procNg = Start-Process -FilePath $ngrok -ArgumentList (@("http", "$puerto", "--log", "stdout", "--log-format", "logfmt") + $cfgArgs) `
        -WorkingDirectory $AppDir -WindowStyle Hidden -RedirectStandardOutput $logNg -RedirectStandardError $logErrNg -PassThru
    $procNg.Id | Set-Content $pidTunel -Encoding ascii
    for ($i = 0; $i -lt 40; $i++) {
        if (Test-Path $logNg) {
            $txt = Get-Content $logNg -Raw -ErrorAction SilentlyContinue
            if ($txt -match 'url=(https://[^\s"]+)') { $publica = $Matches[1]; break }
        }
        if ($procNg.HasExited) { break }
        Start-Sleep -Milliseconds 500
    }
    if ($publica) { $tunelUsado = "ngrok" }
    elseif (-not $procNg.HasExited) { & taskkill /PID $procNg.Id /T /F 2>$null | Out-Null; Remove-Item $pidTunel -Force -ErrorAction SilentlyContinue }
}

if (-not $publica -and $cloudflared) {
    # 2º Cloudflare Quick Tunnel (sin cuenta).
    $logOut = Join-Path $datos "tunel.log"
    $logErr = Join-Path $datos "tunel-error.log"
    Remove-Item $logOut, $logErr -Force -ErrorAction SilentlyContinue
    $procCf = Start-Process -FilePath $cloudflared -ArgumentList @("tunnel", "--url", "http://127.0.0.1:$puerto", "--no-autoupdate") `
        -WorkingDirectory $AppDir -WindowStyle Hidden -RedirectStandardOutput $logOut -RedirectStandardError $logErr -PassThru
    $procCf.Id | Set-Content $pidTunel -Encoding ascii
    for ($i = 0; $i -lt 50; $i++) {
        foreach ($archivo in @($logErr, $logOut)) {
            if (Test-Path $archivo) {
                $txt = Get-Content $archivo -Raw -ErrorAction SilentlyContinue
                if ($txt -match 'https://[a-z0-9-]+\.trycloudflare\.com') { $publica = $Matches[0]; break }
            }
        }
        if ($publica -or $procCf.HasExited) { break }
        Start-Sleep -Milliseconds 500
    }
    if ($publica) { $tunelUsado = "cloudflared" }
}

if ($publica) {
    $publica | Set-Content $urlArchivo -Encoding utf8
    Write-Host "🌐 Dirección pública (celular/internet): $publica  [$tunelUsado]"
} else {
    Write-Host "⚠️ No se pudo iniciar el túnel público (revisa datos\tunel-error.log o datos\ngrok-error.log)."
    Write-Host "   El POS funciona en local y en red local (misma WiFi)."
}

Write-Host ""
Write-Host "En esta PC:    http://127.0.0.1:$puerto"
Write-Host "Para detener:  ejecuta detener_pos.ps1"
Write-Host "La dirección pública puede cambiar al reiniciar; consulta /conexion o datos\url_publica.txt."
if (-not $NoBrowser) {
    try { Start-Process "http://127.0.0.1:$puerto" } catch { }
}
