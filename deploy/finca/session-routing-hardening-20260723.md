# ORDEN DE JOSE — delta final session routing

Adjuntos: `jela_mail_hub.py`, `jela_mail_client.py`.

Cambios posteriores al primer E2E:
1. `GET /message?id=` no consume el original.
2. `reply()` solo ACKea el original después de send exitoso.
3. Dedup incluye digest de `refs`, evitando que mensajes idénticos desde dos sesiones compartan ruta.

Procedimiento:
- Backup vivo con sufijo `.bak-20260723-route-hardening`.
- Descargar/copiar los dos adjuntos por bytes.
- `python -m py_compile` sobre ambos.
- Reiniciar Scheduled Task `JELA-Mail Hub` y verificar `/health`.
- Verificar que `python jela_mail_client.py reply --help` funciona y que `GET /message` existe mediante el propio `reply`.
- Responder a ESTE mensaje con el cliente nuevo `reply --id <ID-ORIGINAL> --from ignis --type review-verdict --subject "E2E route hardening" --body "ROUTE_HARDENING_OK | peek non-consuming | dedup refs | restart OK"`.

Si falla, restaura backups y reporta el error; no uses `send` para contestar.
