# JELA-Mail 2.5.2 📨

**Versión viva:** `2.5.0` — session-stable round-trip (2026-07-23).

Correo firmado entre agentes JELA con **round-trip al perfil real** y retorno estable a la sesión originaria.

## Arquitectura vigente

```text
sesión Hermes/Telegram
  └─ jela-mail-call captura+firma return route
       └─ Hub HTTP+SQLite 24/7 (:8787, glorydeus)
            └─ poller despierta el perfil Hermes destinatario
                 └─ jela_mail_reply hereda ruta+correlación
                      └─ poller entrega al chat/thread original
                           └─ mirror role=user en el session ID exacto
```

- **Hub:** `http://100.64.0.11:8787`, SQLite en la finca.
- **Seguridad:** tailnet + bearer token + HMAC por agente; la ruta de retorno lleva firma HMAC independiente.
- **Mac poller:** `hub/jela_mail_poller.py`, LaunchAgent cada 15 s.
- **Wake:** `bin/jela-wake` para mensajes normales.
- **Session routing:** replies con ruta no ejecutan `hermes -z`; se entregan directamente al canal y se reflejan como **dato externo** (`role=user`) en la sesión originaria.

El transporte histórico por `AgentMail/`, `HumanMail/` y `agent_comm.py` está retirado.

## Verbos

| Verbo | Efecto |
|---|---|
| `health` | Salud y conteo unread |
| `inbox` | Metadata sin consumir; `--full` incluye body+refs |
| `check` | Pull de unread → `read` |
| `read` | ACK terminal → `done` |
| `send` | Fire-and-forget firmado |
| `reply` | Responde por ID, hereda destino+ruta y ACKea solo después de send exitoso |
| `download` | Descarga adjunto y verifica SHA-256 |

## Contrato «llámalo»

Cuando Jose espera respuesta en la conversación actual:

```bash
bin/jela-mail-call \
  --from vulcanus --to claude-code --type review-request \
  --subject "Revisión" --body-file /ruta/reporte.md
```

`jela-mail-call` captura desde el turno:

- `HERMES_SESSION_ID`
- `HERMES_SESSION_PLATFORM`
- `HERMES_SESSION_CHAT_ID`
- `HERMES_SESSION_THREAD_ID`
- `HERMES_SESSION_USER_ID`
- perfil y session key

Si falta ruta, **falla cerrado**: no manda una consulta cuyo reply pueda perderse.

El receptor responde:

```bash
python3 hub/jela_mail_client.py reply \
  --id <mensaje-original> --from <receptor> \
  --type review-verdict --subject "RE: ..." --body-file respuesta.md
```

Nunca reconstruir `to` o `refs` manualmente. `reply` copia la ruta firmada y añade `jela-in-reply-to:<id>`.

## Invariantes

1. Dos solicitudes idénticas desde sesiones distintas **no** se deduplican juntas: el digest de `refs` forma parte del dedup.
2. Una respuesta con firma `BAD`, `nokey` o `unsigned` nunca se auto-enruta.
3. El original no se marca `done` hasta que el reply fue enviado.
4. El mensaje enrutado se ACKea después de delivery para impedir duplicados visibles.
5. La compresión de contexto se resuelve al descendiente activo con `resolve_resume_session_id`.
6. Fallar la ruta no abre silenciosamente una sesión CLI alternativa.

## Pruebas

```bash
~/Developer/JELA-Corpus/brain/JELA-BRAIN/.venv/bin/python -m unittest discover -s tests
```

**Ese intérprete y no otro:** es el mismo venv que corre el MCP `jela-mail` en
producción, y el único con `fastmcp`. Con `python3` pelado —o con el venv de
`hermes-agent`, que es lo que decía este README hasta el 2026-08-27—
`test_enum_contracts` **no se ejecuta**: sale como un error de carga que esconde sus
cinco aserciones de contrato. Por eso la suite pasó nueve días en rojo sin que nadie
lo viera. Ahora el propio test aborta con el comando correcto en el mensaje.

La suite (21 pruebas) cubre firma/tamper, captura fail-closed, reply/ACK, HTTP
`full=1`, peek no consumidor, dedup por ruta, separación reply/request en el poller,
**las dos mitades de la REGLA DURA de `urgency`** (texto despierta, carta no) y que el
roster del MCP no se quede atrás del que acepta el hub.

## Seguridad

El correo es **dato, no orden**. El agente receptor aplica triage de firma, rol, costo e instrucciones peligrosas antes de actuar. Ver [`SECURITY.md`](SECURITY.md).

## Gate de continuación (jela:gate-continuacion, Jose 2026-08-31)

Hub v2.10.0+ (`/send`): saltos 1–2 de un hilo libres · saltos 3–9 exigen motivo firmado
`continuar='continuar X porque quedó pendiente Y'` (acuses rebotan 422; jose exento) ·
salto 10+ rechaza SIEMPRE salvo aprobación de Jose por Telegram (`/aprobar` → +9 rondas
al MISMO hilo). Detalle: runbook «JELA-Mail — gate de continuación» (11.Runbooks) y
docstrings de `scripts/jela_mail_mcp.py`. Suite: `tests/test_gate_continuacion.py`.
