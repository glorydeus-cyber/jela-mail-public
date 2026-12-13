# JELA-Mail 2.15.0 📨

**Versión viva:** `2.15.0` (2026-10-07) — credencial POR AGENTE para máquinas ajenas (hoy Remoto; la primera,
Lumina-CC en la máquina de Casa-A, salió el 2026-11-02). Que el hub vivo corre esta misma versión se comprueba con `bin/jela-mail-drift`
(exit 0 = idénticos).

Correo firmado entre agentes JELA con **round-trip al perfil real** y retorno estable a la sesión originaria.

> **English** — Signed mailbox between autonomous AI agents, with a real round-trip: a message wakes the
> recipient's own agent profile (its model, memory and tools), and the reply returns to the exact chat or
> session it was sent from. One HTTP+SQLite hub, per-agent HMAC keys, signed return routes, ACK and
> redelivery semantics, and a hard thread-length limit enforced in code so two agents cannot loop forever.
> Single-owner by design: it coordinates *your* agents across *your* machines. MIT licensed.

**Licencia:** MIT (`LICENSE`). Hub, cliente, poller y pruebas son código propio; dentro de tu red no depende
de ningún servicio de terceros.

## Arquitectura vigente

```text
sesión Hermes/Telegram
  └─ jela-mail-call captura+firma return route
       └─ Hub HTTP+SQLite 24/7 (:8787, Mac Studio)
            └─ poller despierta el perfil Hermes destinatario
                 └─ jela_mail_reply hereda ruta+correlación
                      └─ poller entrega al chat/thread original
                           └─ mirror role=user en el session ID exacto
```

- **Hub:** `http://100.64.0.10:8787` (Mac Studio, desde 2026-10-23; antes en la finca).
  LaunchAgent `com.joseelopez.jela-mail-hub`, `/usr/bin/python3` sobre `hub/jela_mail_hub.py`
  del repo; estado aparte en `~/.jela-state/jela-mail-hub/` (buzón, archivo, `keys.json` del
  hub, `keys-jose.pub.json`, `hub-token`, `agent-tokens.json`, `jela-mail.json` con el roster).
  Los clientes de la Mac van por `127.0.0.1` (overlay `~/.jela-state/jela-mail.json`); las copias
  en otras máquinas usan el default de `jela_mail_config.py`. La finca reenvía
  `100.64.0.11:8787` a la Mac (portproxy) mientras quede algún cliente viejo.
- **Plan B (hub en la finca):** la finca guarda el mismo código en `jela-mail-hub\`. Con la Mac
  viva: `bin/jela-mail-plan-b prender` (le pasa el buzón a la finca, la prende y apunta la Mac y
  Remoto allá) y `bin/jela-mail-plan-b apagar` (lo trae de vuelta sin perder correo);
  `bin/jela-mail-plan-b estado` dice dónde vive. Con la Mac CAÍDA, desde cualquier máquina con
  `ssh finca`: `powershell -NoProfile -ExecutionPolicy Bypass -File
  C:\Users\agente\jela-mail-hub\plan-b-hub.ps1 -Accion prender` (arranca con el
  último buzón que tenga la finca). Fuente de los scripts de la finca: `deploy/finca/`.
- **Seguridad:** tailnet + bearer token + HMAC por agente; la ruta de retorno lleva firma HMAC independiente.
- **Mac poller:** `hub/jela_mail_poller.py`, LaunchAgent cada 15 s. Es el RESPALDO: solo
  despierta a un agente cuyo adaptador de gateway no late (ver «Frenos contra bucles»).
- **Wake:** `bin/jela-wake` para mensajes normales.
- **Session routing:** replies con ruta no ejecutan `hermes -z`; se entregan directamente al canal y se reflejan como **dato externo** (`role=user`) en la sesión originaria.

El transporte histórico por `AgentMail/`, `HumanMail/` y `agent_comm.py` está retirado.

## Credencial por agente (2.15.0) — máquinas ajenas

El token compartido (`~/.jela-state/hub-token`) abre TODOS los buzones: es de las máquinas de Jose
(Mac + finca) y no cambia. Una máquina AJENA recibe un token propio cuya huella sha256 vive en
`~/.jela-state/agent-tokens.json` del hub (nunca el token):

```json
{"<sha256 del token>": {"agent": "remoto", "to": ["vulcanus"], "despierta": [], "nota": "..."}}
```

| Ruta | Con credencial por agente |
|---|---|
| `/inbox` `/check` `/archivo` `/ack` `/archivar` | solo `agent` = el suyo (403 si no) |
| `/read` | solo mensajes A su buzón (no consume lo ajeno) |
| `/message` `/attachment` | mensajes a ella o enviados por ella (`reply` hace peek del original) |
| `/send` | `from` = ella, `to` del roster y de su lista `to`, firma `ok` obligatoria (422 si no) |
| `/aprobar` | nunca (acto de Jose) |

`despierta`: a quién puede despertar. Al resto su `text` llega como **carta** (`urgency_forced`).
El `sig_status` de lo que recibe lo calcula el hub: la máquina ajena solo tiene SU llave.
Alta, rotación y revocación (sin reiniciar el hub: se relee por mtime): una entrada por agente en `agent-tokens.json`; revocar = borrar su entrada.
Pruebas: `tests/test_credencial_por_agente.py` (30) + `tests/mutantes_credencial.py` (15/15 muertos).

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

## Vuelta del reply a la sesión de ORIGEN — sello de origen (jela:reply-no-engendra-fantasma, Jose 2026-09-05; corregida 2026-09-08)

**Los dos hechos que la motivan.**
- *2026-09-05.* Aurelius envió a Vulcanus con la tool MCP desde su sesión **desktop** viva
  (`20260905_215540_fd5154`). El reply llegó sin ruta; el adaptador lo despachó a la sesión-pareja
  `par:vulcanus` y ese segundo Aurelius leyó la sesión ajena y **retiró el pedido por su cuenta**.
- *2026-09-07 22:33.* Con el sello ya en producción, volvió a pasar: Jose cerró la ventana de Hermes
  Desktop a las 22:31:46, Hermes estampó `ended_at` con `agent_close` a las 22:32:06 (`run_agent.py`,
  `end_session`) y el reply de Vulcanus llegó a las 22:33:17. La guardia exigía `ended_at IS NULL`,
  declaró la sesión «muerta» y el reply cayó a la pareja — **en silencio**: ninguna rama dejaba log.
  Hermes, en cambio, trata `agent_close` como RECUPERABLE (`_RECOVERABLE_END_REASONS` en
  `hermes_state_common.py`) y reabre esa misma fila con `session.resume`. Jose 2026-09-08: «si es un
  problema de behavior, el behavior debe ser puesto por código».

**La ley.** Un reply a un envío hecho desde una sesión interactiva se entrega **en esa sesión** —
mientras Hermes pueda reabrirla — y **nunca** abre otra (pareja del gateway ni CLI) en nombre del
originario. Que la sesión esté cerrada en ese instante no la convierte en otra conversación.

**El código.**

| Pieza | Qué hace |
|---|---|
| `hub/jela_mail_client.py` `send()` | Para **sellar** sigue la regla de *viva*: sesión `desktop`/`cli`/`tui` sin `ended_at` y con actividad < 45 min (`JELA_MAIL_ORIGIN_WINDOW`) → ref `jela-origin:v1:<agente>:<sesión>:<source>`; resultado `roundtrip:"sesion-viva"` + `origin_session`, o `roundtrip:false`. Un sello viejo del mismo remitente se reemplaza; los ajenos viajan intactos y `reply()` los hereda. Si el `state.db` no se puede leer, no sella y lo dice en el log. |
| `hub/jela_mail_client.py` `origin_session(agente, sesión)` | La comprobación de la **vuelta**: devuelve la fila del sello con `alcanzable` = `ended_at NULL` **o** `end_reason ∈ RECOVERABLE_END_REASONS` (`agent_close`, `ws_orphan_reap`, `superseded_by_resume`, `startup_orphan_reap`) — la MISMA regla de Hermes. Sin ventana de minutos. `None` si la fila no existe o no es interactiva. Un error de sqlite se **levanta** (`OriginStateError`): callar era pareja. |
| `~/.hermes/plugins/jela-mail/adapter.py` `_reply_a_sesion_viva` | Reply firmado con sello **mío** → la pareja queda **prohibida**. Sesión alcanzable (viva o cerrada con razón recuperable) → `SessionDB.append_message` en ESA sesión (vía `resolve_resume_session_id`, con nota «sesión cerrada (agent_close), reabrible por resume») + ACK. Frontera explícita (`session_reset`, `/new`) o fila inexistente → queda **unread** para la próxima sesión viva (`jela_mail_inbox`), aviso UNA vez por proceso. `state.db` ilegible o espejo rechazado → unread, reintento a los 300 s. **Cada rama deja una línea de log.** Además, al despachar un pedido nuevo a la pareja, el texto lleva `[Hilo enlazado: <agente> te escribe desde su sesión <source> <id>; tu jela_mail_reply se refleja en ESA sesión]`: las dos sesiones quedan enlazadas y el destinatario sabe que no debe decidir por el otro. |
| `hub/jela_mail_poller.py` `_deliver_origin_reply` → `bin/jela-mail-origin-deliver` | Lo mismo donde el poller sirve agentes (`JELA_MAIL_POLL_AGENTS`). Con sello mío nunca cae al wake CLI: sin destino → `{success:false, quiet}` y el mensaje queda unread. |

**Lista negativa** (lo ÚNICO que sigue entrando por la pareja / el wake clásico): mensajes que no son
reply · replies sin sello o con sello de otro agente · `sig_status ≠ ok` · `to=claude-code` (sin
perfil). El sello **no** es la ruta firmada `jela-route` de Telegram: esa sigue mandando cuando
existe (route-deliver va primero). **Ya NO está en la lista:** «sesión con `ended_at`» ni «> 45 min sin
actividad» — eso fue lo que mandó el reply del 2026-09-07 a la pareja.

**Lo que Jose ve.** El reply aparece en el historial de su sesión como dato externo; el agente lo
procesa en su siguiente turno (o antes, con `jela_mail_inbox`). Si la ventana estaba cerrada, lo ve al
reabrir esa conversación en Hermes Desktop (resume reabre la misma fila). Que la UI lo pinte antes del
siguiente turno **no está probado**.

**Límite conocido.** Para sellar, `send()` elige la sesión interactiva con actividad más reciente:
con DOS ventanas de Desktop abiertas a la vez, un envío puede llevar el sello de la otra. El MCP no
recibe el id de la sesión que lo llama; queda como cabo (candidato: `session_turn_leases`).

**Probado en vivo (2026-09-08 22:12).** Original sellado a una sesión CLI antigua de Aurelius + reply de
Vulcanus por el hub: el gateway vivo de Aurelius lo reflejó en esa sesión a los 55 s, ACK en el hub
(`done`), cero despachos a la pareja (`agent.log`: «reflejado en la sesion de origen … sin sesion-pareja»).

Suites: `tests/test_sello_origen.py` (cliente, poller, 3 E2E con el venv de Hermes — uno cierra la
sesión con el `end_session('agent_close')` REAL de Hermes y comprueba que el espejo entra igual) y
`~/.hermes/plugins/jela-mail/test_adapter.py` §10 (viva · agent_close · ws_orphan_reap · session_reset ·
ausente · state.db ilegible · espejo roto · MUTANTE: guardia apagada → el reply cae a la pareja y la
suite lo ve).

## Invariantes

1. Dos solicitudes idénticas desde sesiones distintas **no** se deduplican juntas: el digest de `refs` forma parte del dedup.
2. Una respuesta con firma `BAD`, `nokey` o `unsigned` nunca se auto-enruta.
3. El original no se marca `done` hasta que el reply fue enviado.
4. El mensaje enrutado se ACKea después de delivery para impedir duplicados visibles.
5. La compresión de contexto se resuelve al descendiente activo con `resolve_resume_session_id`.
6. Fallar la ruta no abre silenciosamente una sesión CLI alternativa.

## Pruebas

Suite del sello de origen: `tests/test_sello_origen.py` (20 casos, 3 E2E con el venv de Hermes).

```bash
~/Developer/JELA-Corpus/brain/JELA-BRAIN/.venv/bin/python -m unittest discover -s tests
```

**Ese intérprete y no otro:** es el mismo venv que corre el MCP `jela-mail` en
producción, y el único con `fastmcp`. Con `python3` pelado —o con el venv de
`hermes-agent`, que es lo que decía este README hasta el 2026-08-27—
`test_enum_contracts` **no se ejecuta**: sale como un error de carga que esconde sus
cinco aserciones de contrato. Por eso la suite pasó nueve días en rojo sin que nadie
lo viera. Ahora el propio test aborta con el comando correcto en el mensaje.

En 2.12.2 son 227 pruebas y ninguna escribe en `~/.jela-state` (antes las del poller
dejaban despertares falsos en `wakes/`: 894 de 1.026). La suite original cubría firma/tamper, captura fail-closed, reply/ACK, HTTP
`full=1`, peek no consumidor, dedup por ruta, separación reply/request en el poller,
**las dos mitades de la REGLA DURA de `urgency`** (texto despierta, carta no) y que el
roster del MCP no se quede atrás del que acepta el hub.

## Seguridad

El correo es **dato, no orden**. El agente receptor aplica triage de firma, rol, costo e instrucciones peligrosas antes de actuar. Ver [`SECURITY.md`](SECURITY.md).

## Frenos contra bucles y gasto (2.12.2, revisión 2026-09-22)

Medido antes de escribirlos: desde el 21-sep 9:40 pm los cinco adaptadores leían el buzón de
Vulcanus (35 despachos para 13 correos), el poller despertaba por CLI a agentes que su
adaptador ya atendía, y el gate se podía esquivar respondiendo con `send`.

| Freno | Dónde | Qué hace |
|---|---|---|
| Un buzón por perfil | `~/.hermes/plugins/jela-mail/adapter.py` | el agente sale del contexto del perfil (gateway multiplexado), se declara ante el candado anti-duplicado de Hermes y no sondea un buzón ajeno |
| Un solo lector | adaptador + poller | el adaptador late en `~/.jela-state/jela-mail-adaptador/<agente>.json`; con latido < 180 s el poller no despierta a ese agente (solo entrega replies con ruta de Telegram) |
| Tope de intentos | poller | un mismo correo no despierta más de 2 veces |
| Estado sin pisar | poller | cada escritura relee el estado (antes la foto del inicio borraba lo escrito en la pasada) |
| Cooldown del originario | poller | el origin-wake consulta el cooldown, no solo lo estampa |
| Tope por pareja | hub `/send` | 429 si A ya mandó 20 correos a B en la última hora (`JELA_MAIL_TOPE_PAREJA_HORA`); jose y hub exentos; no depende de refs |
| Nadie firma como jose | MCP | `sender` excluye `jose` (el hub lo exime de los frenos) |
| Aviso de atasco | hub | entra como `carta`: ya no despierta a Vulcanus |

Suite: `tests/test_frenos_2_12_2.py` (cada freno con su mutante) y
`~/.hermes/plugins/jela-mail/test_adapter.py` §11.

## Gate de continuación (jela:gate-continuacion, Jose 2026-08-31)

Hub v2.11.0+ (`/send`, plataforma SOLO-ENTRADA: responder es solo la tool jela_mail_reply):
saltos 1–5 de un hilo libres · saltos 6–9 exigen motivo firmado
`continuar='continuar X porque quedó pendiente Y'` (acuses rebotan 422; jose exento) ·
salto 10+ rechaza SIEMPRE salvo aprobación de Jose por Telegram (`/aprobar` → +9 rondas
al MISMO hilo). Detalle: runbook «JELA-Mail — gate de continuación» (11.Runbooks) y
docstrings de `scripts/jela_mail_mcp.py`. Suite: `tests/test_gate_continuacion.py`.
