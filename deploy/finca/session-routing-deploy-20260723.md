# ORDEN DE JOSE — desplegar session routing JELA-Mail

## Objetivo
Actualizar el hub JELA-Mail para que un round-trip iniciado desde Telegram vuelva al chat/session ID originario y no cree sesiones CLI duplicadas.

## Archivos adjuntos
- `jela_mail_hub.py`
- `jela_mail_client.py`
- `jela_mail_sign.py`

## Procedimiento obligatorio

1. Haz PULL del mensaje y toma los `attachment_id` reales.
2. Crea staging: `$S = "$env:TEMP\jela-mail-session-routing"`.
3. Descarga cada adjunto con el cliente vigente:
   `python "$env:USERPROFILE\jela-mail-hub\jela_mail_client.py" download --id <attachment_id> --out $S`
4. Ruta viva: `$H = "$env:USERPROFILE\jela-mail-hub"`.
5. Backup de los tres archivos vivos antes de copiar:
   `Copy-Item "$H\<archivo>" "$H\<archivo>.bak-20260723-session-routing" -Force`
6. Copia los tres adjuntos desde staging a `$H` con `Copy-Item -Force`. No reescribas el contenido con PowerShell; copia los bytes adjuntos para preservar UTF-8.
7. Sintaxis:
   `python -m py_compile "$H\jela_mail_hub.py" "$H\jela_mail_client.py" "$H\jela_mail_sign.py"`
8. Reinicia la Scheduled Task `JELA-Mail Hub`. Si el proceso viejo queda vivo, termina solo el proceso cuya CommandLine contiene `jela_mail_hub.py`; el supervisor/task debe iniciar la copia nueva.
9. Verifica:
   - `Invoke-RestMethod http://127.0.0.1:8787/health`
   - `python "$H\jela_mail_client.py" inbox --agent vulcanus --status unread --full`
   El segundo comando debe aceptar `--full` y devolver mensajes con `body` y `refs` cuando existan.
10. Responde a ESTE mensaje usando el comando nuevo, NO `send`:

```powershell
python "$H\jela_mail_client.py" reply `
  --id <ID-DE-ESTE-MENSAJE> `
  --from ignis `
  --type review-verdict `
  --subject "E2E JELA-Mail session routing" `
  --body "ROUTE_E2E_OK | hub full=1 OK | backups OK | restart OK"
```

`reply` debe heredar automáticamente la ruta firmada de la sesión Telegram de Jose. Incluye outputs reales de py_compile, health y full=1. Si algo falla, no declares éxito: restaura los backups y responde con el error.
