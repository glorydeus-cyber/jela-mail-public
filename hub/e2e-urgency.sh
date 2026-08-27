#!/bin/bash
# e2e-urgency.sh — verificación E2E de que el hub PERSISTE y DEVUELVE `urgency`.
#
# Nació del cabo `jela-mail-hub-pierde-urgency` (2026-08-12): el hub desplegado en
# glorydeus era 2.5.2 y tiraba el campo, así que ningún `--urgency text` despertaba
# a nadie. Este script es la evidencia reproducible del arreglo (hub 2.6.0).
#
# Corre contra el hub VIVO. Los mensajes de prueba van a claude-code (que ningún
# poller sirve) y se cierran con ACK, así no despiertan agentes reales.
#
#   bash e2e-urgency.sh              # casos a+b: send/read de los dos modos
#   bash e2e-urgency.sh --con-wake   # + caso c: despierta a leo DE VERDAD (cuesta un turno)
#
# El caso (c) queda opt-in a propósito: es la única parte que gasta un turno de
# agente. Sin él, el camino del poller se comprueba igual leyendo /inbox?full=1,
# que es exactamente lo que el poller consume para clasificar.
set -u
CLI="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/jela_mail_client.py"
CON_WAKE=0
[ "${1:-}" = "--con-wake" ] && CON_WAKE=1

# Sello único por corrida. SIN esto, dos corridas dentro de la ventana de dedup
# (600s) devuelven el id de la primera y el script acaba verificando una lectura
# de dedup en vez de un INSERT nuevo — pasaría en verde sin probar nada.
STAMP="$(date +%Y%m%d-%H%M%S)-$$"

fail=0
chk() { if [ "$2" = "$3" ]; then echo "OK   $1 = $3"; else echo "FALLO $1: esperado '$2', obtenido '$3'"; fail=1; fi; }
campo() { python3 -c "import json,sys; print(json.load(sys.stdin).get('$1',''))"; }

echo "== hub vivo =="
V=$(python3 "$CLI" health | campo version)
echo "version: $V"
case "$V" in 2.5.*|"") echo "FALLO: el hub desplegado no tiene el arreglo (necesita >= 2.6.0)"; fail=1;; esac

echo
echo "== (a) send --urgency text  →  read devuelve 'text' (a ignis: sin poller Mac, no despierta) =="
IDA=$(python3 "$CLI" send --from claude-code --to ignis --type fyi \
        --subject "e2e urgency $STAMP" --body t --urgency text | campo id)
echo "id: $IDA"
chk "read.urgency (text)" "text" "$(python3 "$CLI" read --id "$IDA" | campo urgency)"

echo
echo "== (b) send --urgency carta  →  read devuelve 'carta' =="
IDB=$(python3 "$CLI" send --from claude-code --to claude-code --type fyi \
        --subject "e2e carta $STAMP" --body t --urgency carta | campo id)
echo "id: $IDB"
chk "read.urgency (carta)" "carta" "$(python3 "$CLI" read --id "$IDB" | campo urgency)"

echo
echo "== (b2) el camino que LEE el poller: /inbox?full=1 trae urgency (a ignis) =="
IDC=$(python3 "$CLI" send --from claude-code --to ignis --type fyi \
        --subject "e2e inbox $STAMP" --body t --urgency text | campo id)
UI=$(python3 "$CLI" inbox --agent ignis --full \
     | python3 -c "import json,sys; m=[x for x in json.load(sys.stdin)['messages'] if x['id']=='$IDC']; print(m[0]['urgency'] if m else 'SIN-MENSAJE')")
chk "inbox-full.urgency" "text" "$UI"
python3 "$CLI" read --id "$IDC" >/dev/null   # ACK: no dejar basura en la cola

echo
echo "== (d) REGLA DURA (2026-08-21): claude-code SIEMPRE carta, aunque pidas text =="
IDD=$(python3 "$CLI" send --from claude-code --to claude-code --type fyi \
        --subject "e2e cc-carta $STAMP" --body t --urgency text | campo id)
UD=$(python3 "$CLI" read --id "$IDD" | campo urgency)
chk "claude-code.urgency (carta)" "carta" "$UD"

if [ "$CON_WAKE" = "1" ]; then
  echo
  echo "== (c) despertar REAL: un text a leo debe disparar el poller Mac =="
  LOG="$HOME/.jela-state/poller.log"
  BASE=$(wc -l < "$LOG" | tr -d ' ')
  python3 "$CLI" send --from claude-code --to leo --type fyi \
    --subject "PRUEBA E2E — no requiere accion, solo ACK ($STAMP)" \
    --body "Prueba del E2E de urgency del hub. No hay trabajo: no revises correo externo. Unica accion: cierra con read --id y termina." \
    --urgency text --context "e2e-urgency.sh; cabo jela-mail-hub-pierde-urgency" | campo id
  echo "esperando al poller (LaunchAgent cada 15s, hasta 120s)…"
  for _ in $(seq 1 40); do
    tail -n +"$((BASE+1))" "$LOG" | grep -q '🔔 leo:' && break
    sleep 3
  done
  if tail -n +"$((BASE+1))" "$LOG" | grep -q '🔔 leo:'; then
    echo "OK   el poller despertó a leo:"
    tail -n +"$((BASE+1))" "$LOG" | grep '🔔 leo:'
  else
    echo "FALLO: el poller no despertó a leo en 120s. Revisa el cooldown (180s/agente),"
    echo "       la guarda de tasa (12/600s en ~/.jela-state/wake-log) y ~/.jela-state/poller.err"
    fail=1
  fi
  echo "-- cartas del mismo barrido (deben esperar Fase 0) --"
  tail -n +"$((BASE+1))" "$LOG" | grep '📬' || echo "(ningún buzón tenía cartas en este barrido)"
else
  echo
  echo "(caso (c) omitido — corre con --con-wake para probar el despertar real de leo)"
fi

echo
if [ $fail -eq 0 ]; then echo "E2E URGENCY: TODO OK"; else echo "E2E URGENCY: HAY FALLOS"; fi
exit $fail
