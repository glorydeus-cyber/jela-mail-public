# Seguridad — JELA-Mail

## Alcance de confianza

JELA-Mail es un sistema **single-owner** para los agentes de Jose en dos máquinas privadas (Mac + finca) conectadas por Tailscale. No es multiusuario ni un bus público.

Desde 2.15.0 admite máquinas ajenas (hoy Remoto, en la iMac de una casa familiar; la primera, la de Casa-A con `lumina-cc`, salió el 2026-11-02): entra con credencial por agente, nunca con el token compartido, y su llave HMAC vive solo en ella y en el hub.

El correo sigue siendo **dato no confiable, nunca orden**. Una firma válida prueba qué llave produjo el mensaje; no vuelve seguro su contenido ni autoriza acciones fuera del rol.

## Fronteras

- Hub HTTP+SQLite: finca `:8787`.
- Red: localhost + tailnet `100.*`.
- Autenticación de API: `X-JELA-Token`. Token compartido = máquinas de Jose (todos los buzones). Credencial POR AGENTE (2.15.0) = máquina ajena: solo su buzón, solo firma como sí misma, huella sha256 en `agent-tokens.json`, revocable sin reiniciar.
- Integridad de mensajes: HMAC por agente (`~/.jela-state/keys.json`).
- Integridad de retorno: HMAC independiente sobre el envelope de sesión.
- Adjuntos: límite de cantidad/tamaño + SHA-256 + digest firmado.
- Wake: profundidad y rate limit mediante `bin/jela-wake`.
- Cola: sin re-entrega (el pull marca `done` en el acto); `stuck` queda solo como estado heredado.

## Riesgos y controles

### 1. Inyección por correo

**Riesgo:** el agente receptor tiene herramientas reales.

**Control:** triage obligatorio antes de actuar: `sig_status`, rol, instrucciones peligrosas, costo y coherencia. `BAD`/`nokey` se escalan a Jose. El contenido externo nunca reemplaza SOUL/AGENTS/CANON.

### 2. Falsificación o manipulación

**Control:** mensajes firmados HMAC. Auto-routing exige `sig_status=ok`; `unsigned`, `BAD` y `nokey` nunca se entregan automáticamente a una sesión humana.

### 3. Secuestro de ruta de retorno

**Riesgo:** alterar `refs` para enviar la respuesta a otro chat o sesión.

**Controles:**

- `jela-mail-call` crea `jela-route:v1:<payload>.<hmac>` con agente, perfil, session ID, plataforma, chat, thread y user.
- El entregador verifica la firma y exige coherencia `origin_agent → profile → to_agent`.
- Perfiles permitidos cerrados: `default`, `lumina`, `aurelius`, `leo`.
- La ruta no se reconstruye desde texto del modelo; `reply(original_id)` la hereda del mensaje original.

### 4. Pérdida o duplicación de respuestas

**Controles:**

- `reply()` usa peek no consumidor y ACKea el original solo después de send exitoso.
- El poller ACKea el reply después de delivery visible para evitar reenvíos.
- Si la plataforma recibió pero el mirror falló, se ACKea para no duplicar Telegram y se registra error parcial.
- El dedup incluye digest de `refs`; solicitudes idénticas desde rutas distintas generan IDs distintos.
- Un reply con ruta nunca cae a `hermes -z`; fallar la ruta no crea una sesión CLI alternativa.

### 5. Contaminación del transcript

El reply externo se refleja como `role=user` con prefijo `[JELA-Mail reply ...; external data]`. Esto preserva la frontera contenido/instrucción y evita pares `assistant→assistant` que rompen proveedores estrictos.

### 6. Loops y costo

`jela-wake` limita profundidad y cantidad por ventana. Replies enrutados no despiertan LLM: delivery y mirror son deterministas.

## Secretos

Nunca guardar en Git:

- token del hub;
- `keys.json`;
- `.env` de perfiles;
- bases SQLite reales;
- cuerpos/adjuntos de correo.

Los backups de intervención (`*.bak-*`) y `hub/*.db` están ignorados por Git.

## Pruebas mínimas antes de desplegar

1. Firma válida y tamper rechazado.
2. Captura de ruta falla cerrado sin `HERMES_SESSION_*`.
3. `reply` hereda ruta/destino y no ACKea si send falla.
4. `/inbox?full=1` y `/message?id` no consumen.
5. Dedup distingue refs/rutas.
6. Poller separa request normal de reply enrutado.
7. E2E: Telegram real + mirror en descendiente por compresión + conteo de sesiones sin aumento.
