# plan-b-hub.ps1 - PLAN B del hub de JELA-Mail en la finca (glorydeus).
#
# Desde 2026-10-23 el hub vive en la Mac Studio (100.64.0.10:8787) y la finca le
# hace de PUENTE (portproxy 100.64.0.11:8787 -> Mac). Este script cambia el hub de
# casa sin tocar el codigo: el codigo del hub sigue en jela-mail-hub\ (misma version).
#
#   -Accion prender : quita el puente, devuelve el nombre a hub-daemon.bat, apunta el
#                     poller de la finca a 127.0.0.1, habilita y arranca la tarea
#                     "JELA-Mail Hub Daemon" y comprueba /health.
#                     Si la Mac dejo el buzon en _entrante\ (lo hace bin/jela-mail-plan-b),
#                     lo mete en .jela-state antes de arrancar. Si la Mac esta caida, el
#                     hub arranca con el ultimo buzon que tenga la finca.
#   -Accion apagar  : para el hub de la finca, deja su buzon en _saliente\ para que la
#                     Mac lo recoja, vuelve a poner el puente (salvo -SinPuente) y apunta
#                     el poller de la finca a la Mac.
#
# Correr como la cuenta de servicio (administrador), por ssh o en la consola de la finca:
#   powershell -NoProfile -ExecutionPolicy Bypass -File C:\Users\agente\jela-mail-hub\plan-b-hub.ps1 -Accion prender
# Fichero solo ASCII a proposito: PowerShell 5 lee sin BOM como cp1252.
param(
    [Parameter(Mandatory = $true)][ValidateSet('prender', 'apagar')][string]$Accion,
    [switch]$SinPuente
)
$ErrorActionPreference = 'Stop'
$Home_   = 'C:\Users\agente'
$Dir     = "$Home_\jela-mail-hub"
$Estado  = "$Home_\.jela-state"
$Py      = "$Home_\AppData\Local\Programs\Python\Python312\python.exe"
$Tarea   = 'JELA-Mail Hub Daemon'
$IpFinca = '100.64.0.11'
$IpMac   = '100.64.0.10'
$Puerto  = 8787
$Marca   = '.apagado-20261023'

function Log($m) { Write-Output ("[plan-b " + (Get-Date -Format 'HH:mm:ss') + "] " + $m) }

function Matar-Hub {
    Stop-ScheduledTask -TaskName $Tarea -ErrorAction SilentlyContinue
    Get-CimInstance Win32_Process | Where-Object {
        $_.CommandLine -like '*hub-daemon.bat*' -or $_.CommandLine -like '*hub-supervisor.bat*' -or
        ($_.Name -eq 'python.exe' -and $_.CommandLine -like '*jela_mail_hub.py*') } |
        ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
    Start-Sleep -Seconds 3
}

function Relanzar-Poller {
    Get-CimInstance Win32_Process -Filter "Name='python.exe'" |
        Where-Object { $_.CommandLine -like '*jela_mail_poller.py*' } |
        ForEach-Object { Stop-Process -Id $_.ProcessId -Force }
    Log 'poller relanzado (su .bat lo levanta en 5 s)'
}

function Health {
    $t = (Get-Content "$Estado\hub-token" -Raw).Trim()
    try {
        $r = Invoke-WebRequest -UseBasicParsing -TimeoutSec 8 -Uri "http://127.0.0.1:$Puerto/health" -Headers @{ 'X-JELA-Token' = $t }
        return $r.Content
    } catch { return $null }
}

function Puente-Existe {
    return [bool](netsh interface portproxy show v4tov4 | Select-String -Pattern ('^' + [regex]::Escape($IpFinca) + '\s+' + $Puerto + '\s'))
}

if ($Accion -eq 'prender') {
    if (Puente-Existe) {
        netsh interface portproxy delete v4tov4 listenaddress=$IpFinca listenport=$Puerto | Out-Null
        Log 'puente quitado'
    }
    if (Test-Path "$Dir\_entrante\jela-mail.db") {
        Matar-Hub
        foreach ($f in 'jela-mail.db-wal', 'jela-mail.db-shm', 'jela-mail-archivo.db-wal', 'jela-mail-archivo.db-shm') {
            Remove-Item "$Estado\$f" -Force -ErrorAction SilentlyContinue
        }
        Move-Item "$Dir\_entrante\jela-mail.db" "$Estado\jela-mail.db" -Force
        Move-Item "$Dir\_entrante\jela-mail-archivo.db" "$Estado\jela-mail-archivo.db" -Force
        Log 'buzon de la Mac puesto en .jela-state'
    } else {
        Log 'sin buzon entrante: el hub arranca con el ultimo buzon de la finca'
    }
    foreach ($b in 'hub-daemon.bat', 'hub-supervisor.bat') {
        if (Test-Path "$Dir\$b$Marca") { Rename-Item "$Dir\$b$Marca" $b }
    }
    & $Py "$Dir\_hub_host.py" 127.0.0.1
    Enable-ScheduledTask -TaskName $Tarea | Out-Null
    Start-ScheduledTask -TaskName $Tarea
    Relanzar-Poller
    $h = $null
    for ($i = 0; $i -lt 10 -and -not $h; $i++) { Start-Sleep -Seconds 2; $h = Health }
    if ($h) { Log ('HUB EN LA FINCA OK: ' + $h.Substring(0, [Math]::Min(60, $h.Length))); exit 0 }
    Log 'FALLO: el hub de la finca no responde en :8787 (mira jela-mail-hub\hub.err)'; exit 1
}

if ($Accion -eq 'apagar') {
    Disable-ScheduledTask -TaskName $Tarea | Out-Null
    Matar-Hub
    foreach ($b in 'hub-daemon.bat', 'hub-supervisor.bat') {
        if (Test-Path "$Dir\$b") { Rename-Item "$Dir\$b" "$b$Marca" }
    }
    if (Health) { Log 'FALLO: algo sigue sirviendo :8787 en la finca'; exit 1 }
    & $Py "$Dir\_checkpoint.py" "$Estado" "$Dir\_saliente"
    if ($LASTEXITCODE -ne 0) { Log 'FALLO: no pude vaciar el WAL del buzon'; exit 1 }
    Log 'buzon de la finca en _saliente\ (la Mac lo recoge)'
    if (-not $SinPuente -and -not (Puente-Existe)) {
        netsh interface portproxy add v4tov4 listenaddress=$IpFinca listenport=$Puerto connectaddress=$IpMac connectport=$Puerto | Out-Null
        Log 'puente puesto (finca -> Mac)'
    }
    & $Py "$Dir\_hub_host.py" $IpMac
    Relanzar-Poller
    Log 'HUB DE LA FINCA APAGADO'
    exit 0
}
