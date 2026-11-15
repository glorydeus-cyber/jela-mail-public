#!/usr/bin/env python3
"""
jela_mail_hub — el HUB de JELA-Mail (Fase A).

HTTP + SQLite, stdlib PURO (http.server + sqlite3 + hmac). Corre en la Mac Studio
desde 2026-10-23 (antes en glorydeus, que hoy solo le hace de puente). Es la ÚNICA fuente de verdad de los
buzones: Mac y finca hablan con él por Tailscale.

Gate de seguridad:
  • bearer token compartido (header X-JELA-Token) — ~/.jela-state/hub-token
    → abre TODOS los buzones: es de las máquinas de Jose (Mac + finca)
  • credencial POR AGENTE (2.15.0) — mismo header, huella sha256 en
    ~/.jela-state/agent-tokens.json → abre SOLO el buzón de ese agente: inbox/check/
    read/ack/archivo/message/attachment de lo suyo, /send solo como sí mismo, firmado
    (sig ok) y a un buzón del roster; /aprobar nunca. Para máquinas AJENAS (hoy Remoto,
    en la iMac de una casa familiar; Lumina-CC salió el 2026-11-02). `despierta` limita a quién puede despertar: al resto su
    correo llega como carta (no despierta; se lee en la Fase 0 del agente).
  • allowlist de red: solo localhost + rango Tailscale 100.64.0.0/10
  • firma HMAC del remitente verificada y registrada por mensaje (sig_status lo
    calcula el hub: quien recibe no necesita las llaves de los demás)

Rutas:
  GET  /health                      → {ok, version, agents, unread, desalojados_7d, fuentes(sha256 de
                                       los .py del hub: el candado de deriva repo<->hub vivo), archivo}
  POST /send   {from,to,type,subject,body,refs,sig,attachments[,urgency,context,continuar]}
                                       → {id, status, sig_status, attachments, urgency, saltos}
                                       attachments=[{name,mime,data(b64)[,sha256]}]
                                       urgency: 'text'|'carta' — default 'text' si falta
                                       continuar: motivo FIRMADO para hilos hondos —
                                       gate de continuación: >5 saltos entre agentes
                                       exige motivo de sustancia (422 si falta o es
                                       acuse); >techo (9 + 9 por aprobación de Jose)
                                       = 422 SIEMPRE (pedir OK a Jose por Telegram)
                                       tope por pareja (2.12.2): 429 si from ya mando
                                       JELA_MAIL_TOPE_PAREJA_HORA (20) correos a `to`
                                       en la ultima hora (jose y hub exentos)
  POST /aprobar {id,aprobado_por:'jose',nota,orden_ref,ts,firma} → registra el OK de Jose:
                                       el hilo de ese mensaje gana 9 rondas más (cada una con
                                       motivo). Desde 2.13.0 exige la PRUEBA de la orden
                                       (orden_ref) y la FIRMA RSA de Jose sobre
                                       (id,nota,orden_ref,ts); 422 si falta (el token no basta)
  POST /send con from=jose            → 422 salvo firma RSA de Jose (2.13.0)
  GET  /inbox?agent=X[&status=unread][&full=1]       → peek (full=body+refs, NO consume)
                                       + desalojados_sin_leer_7d: cuantos correos SIN LEER le
                                       saco el tope del buzon en 7 dias (viven en el archivo)
  GET  /message?id=<id>              → mensaje completo, NO consume
  POST /check  {agent}              → trae no-leídos CON cuerpo + metadata de adjuntos, los marca 'done' (PULL: leer=leído)
  POST /read   {id[,agent]}         → mensaje completo + metadata de adjuntos, lo marca 'done'
  GET  /attachment?id=<att_id>      → bytes del adjunto (b64), NO consume
  GET  /archivo?agent=X[&q=texto][&desde=YYYY-MM-DD][&limite=N]
                                    → EL ARCHIVO: la unica puerta a lo ya pasado.
                                       /inbox NO lo devuelve nunca, ni con status=all
  POST /archivar {[agent]}          → barrido forzado del archivo, ahora mismo

Uso:  python jela_mail_hub.py            (bind/puerto desde jela_mail_config)
"""
import json, os, sqlite3, sys, datetime, threading, base64, hashlib, hmac, time, ipaddress
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import jela_mail_config as C
import jela_mail_sign as S

_LOCK = threading.Lock()
VERSION = "2.15.0"

# ── CREDENCIAL POR AGENTE (2.15.0, Jose 2026-10-07) ──────────────────────────
# «jela-mail para esa Lumina en la Dell, que se comunique con los míos si hace falta».
# Con el token compartido, quien lo tenga lee CUALQUIER buzón y escribe como cualquiera;
# y la Dell de Casa-A es una máquina AJENA. La credencial por agente la encierra en SU
# buzón: lo que no es suyo se rechaza aquí, en el hub, no en la buena fe del cliente.
# LISTA NEGATIVA: no cambia NADA para el token compartido (los agentes de Jose siguen
# exactamente igual); no sustituye a la firma HMAC (la exige además); no valida el
# contenido (el correo sigue siendo dato, no orden); no tapa /health, que es público
# dentro del tailnet y solo da conteos, nunca cuerpos.
CREDENCIAL_AJENA = (
    "[CREDENCIAL POR AGENTE jela-mail] {que}. Tu token es el de '{agente}': abre SOLO tu "
    "buzón y firma SOLO como tú. CAMINO CORRECTO: lee y responde lo tuyo (inbox/check/read/"
    "reply con agent='{agente}') y escribe como '{agente}', firmado con tu llave. Si de verdad "
    "necesitas algo de otro buzón, pídeselo a ese agente por correo o díselo a Jose.")


def _sha_fuentes():
    """sha256 de cada .py del directorio del hub. Sale por /health.

    EL CANDADO DE DERIVA (Jose 2026-09-22: «unir en codigo estos dos mail de manera
    que no se pueda cambiar uno sin el otro»). El hub vivo corre en la finca desde
    una COPIA del repo, sin sync: el 22-sep el repo estaba en 2.12.0 y el hub vivo
    en 2.11.0, y nadie lo sabia hasta preguntar. Con esto el hub publica la huella
    exacta de lo que esta ejecutando y `bin/jela-mail-drift` la compara con el
    repo: distinto = rojo. No es doctrina: es un comando con exit code."""
    d = os.path.dirname(os.path.abspath(__file__))
    out = {}
    for n in sorted(os.listdir(d)):
        if n.endswith(".py"):
            try:
                with open(os.path.join(d, n), "rb") as f:
                    out[n] = hashlib.sha256(f.read()).hexdigest()
            except OSError:
                pass
    return out


FUENTES = _sha_fuentes()

# ── gate de continuación (Jose 2026-08-31) ───────────────────────────────────
# Un eco agente↔agente vive de respuestas automáticas: A responde a B, B a A,
# toda la noche (caso vivo: gilgamesh↔vulcanus 2026-08-30/31, ~700 mensajes,
# el reply de cierre del turno viajaba aunque dijera «hilo detenido»). La cura
# no es doctrina sino código: los primeros GATE_SALTOS_LIBRES saltos de un hilo
# fluyen libres (5 desde v2.11.0: el reply automático del adaptador se apagó y
# responder es un acto deliberado por tool — el modelo ANALIZA si responder);
# pasado ese margen el hub RECHAZA la respuesta salvo que
# venga con `continuar` — un motivo FIRMADO de sustancia («continuar X porque
# quedó pendiente Y»). Un acuse no sostiene un hilo. Jose queda exento: un
# humano no hace eco. Y pasado GATE_TECHO_JOSE saltos el hub BLOQUEA el hilo
# aunque el motivo sea válido (Jose 2026-08-31: «a 9+ no deben hablar tanto —
# si necesitan más yo tengo que aprobarlo, que me envíen un Telegram»): un
# modelo que aprenda a fabricar motivos tampoco sostiene el bucle, y un hilo
# de 10 saltos es señal de que la tarea necesita a Jose, no otro reply.
# Con su OK (por Telegram) el hilo MISMO sigue: /aprobar registra la
# aprobación por hilo y el techo sube GATE_RONDAS_POR_APROBACION saltos —
# cada ronda de la extensión sigue exigiendo su motivo firmado. Registrar
# una aprobación sin el OK real de Jose es falsificación y queda en el log.
# ── tope por PAREJA y hora (revision 2026-09-22, v2.12.2) ────────────────────
# El gate de continuacion cuenta PROFUNDIDAD por los marcadores `jela-in-reply-to` que
# pone el CLIENTE: un agente que contesta con `send` en vez de `reply` abre hilo nuevo con
# 0 saltos, y un mismo correo contestado por varios agentes se ramifica y cada rama tiene
# su techo. Este tope no depende de refs ni de la buena fe de nadie: cuenta los envios
# ACEPTADOS de A a B en la ultima hora, en el hub. Medido para no morder el trabajo real:
# el pico honrado del 22-sep fue ignis->vulcanus, 7 correos en una hora; el eco de agosto,
# ~700 en una noche (>60/h).
# LISTA NEGATIVA: no cuenta a jose ni al hub (un humano y el dead-letter no hacen eco); no
# cuenta un reenvio que el dedup devuelve como {dup:true}; no mira asunto ni cuerpo; no
# sustituye al gate de continuacion, se suma a el.
GATE_TOPE_PAREJA_HORA = int(os.environ.get("JELA_MAIL_TOPE_PAREJA_HORA", "20"))
GATE_SALTOS_LIBRES = int(os.environ.get("JELA_MAIL_GATE_SALTOS_LIBRES", "5"))
GATE_TECHO_JOSE = int(os.environ.get("JELA_MAIL_GATE_TECHO_JOSE", "9"))
GATE_RONDAS_POR_APROBACION = int(os.environ.get("JELA_MAIL_GATE_RONDAS_POR_APROBACION", "9"))
APROBAR_VENTANA_S = 900
APROBAR_SIN_ORDEN = (
    "[APROBACIÓN DE JOSE jela-mail] NO se registró. Una aprobación es un acto de Jose y viaja "
    "con su PRUEBA y su FIRMA: orden_ref (telegram:<id de su mensaje> | session:<id> | "
    "mail:<id>) y la firma de su llave sobre (id, nota, orden_ref, ts). El token del hub no "
    "basta. CAMINO CORRECTO: la tool jela_mail_aprobar_hilo(message_id, nota, orden_ref) — "
    "verifica la orden en la Mac y firma. Si no tienes la orden de Jose, pídesela por "
    "Telegram; sin ella, el silencio cierra el hilo.")


def _hilo_root(refs, propio_id=None):
    """Identidad estable del hilo: el PRIMER marcador jela-in-reply-to de refs
    apunta al mensaje original (reply() hereda en orden y appenda al final).
    Un mensaje sin marcadores ES la raíz de su hilo (propio_id)."""
    for x in refs or []:
        if isinstance(x, str) and x.startswith("jela-in-reply-to:"):
            return x[len("jela-in-reply-to:"):]
    return propio_id or ""

# LISTA NEGATIVA (sin contraejemplo, un «SIEMPRE» repetido gana): el motivo se
# rechaza SOLO si EMPIEZA por un acuse — mismo contrato que _ACUSES_DEL_GATEWAY
# del adaptador. Un motivo real que MENCIONE «recibido» más adentro pasa.
_ACUSES_NO_MOTIVO = (
    "recibido", "recibí", "recibi", "entendido", "enterado", "gracias",
    "ok", "okay", "vale", "ack", "confirmado", "confirmo", "de acuerdo",
    "perfecto", "listo", "noted", "acknowledged", "got it", "roger",
    "hilo detenido", "sin más", "sin mas", "nada más", "nada mas",
)
# El motivo debe decir POR QUÉ se levanta el hilo otra vez: sin conector causal
# o de pendiente, es un acuse con más palabras.
_CAUSALES_MOTIVO = (
    "porque", "pendiente", "falta", "queda", "quedó", "quedo", "para que",
    "sin resolver", "todavía", "todavia", "aún", "aun no", "because",
    "pending", "remains", "so that", "unresolved",
)


# Todo rechazo del gate lleva este preámbulo (Jose 2026-08-31): el 422 no puede
# ser un número pelado — le explica al MODELO qué es la medida, por qué existe,
# y que parar sin enviar nada es una salida correcta y completa.
_GATE_QUE_ES = (
    "[GATE DE CONTINUACIÓN jela-mail] Tu mensaje NO se envió y NO hace falta "
    "reintentarlo tal cual. Esta medida existe porque las respuestas automáticas "
    "entre agentes crearon ecos infinitos (dos agentes contestándose «recibido» "
    "toda una noche, ~700 correos): pasadas las respuestas libres de un hilo, "
    "continuar deja de ser un reflejo y pasa a ser una decisión que se firma. "
)
_GATE_SALIDA = (
    "TIENES DOS SALIDAS, LAS DOS CORRECTAS: (a) si queda TRABAJO REAL pendiente, "
    "reenvía con continuar='continuar <qué> porque <qué quedó pendiente>'; "
    "(b) si no queda nada que hacer —o solo ibas a acusar recibo—, PARA AQUÍ y "
    "no envíes nada: el silencio cierra el hilo limpiamente, nadie espera un "
    "acuse, y no perjudicas ningún trabajo."
)


def _gate_continuar(motivo, saltos):
    """Veredicto del gate de continuación. None = pasa; str = error que se
    devuelve al remitente (422). El mensaje de error ES el camino correcto:
    explica la medida, el porqué (anti-eco), cómo seguir — y que parar sin
    enviar nada es una salida válida y completa."""
    m = (motivo or "").strip()
    ayuda = (
        f"{_GATE_QUE_ES}Este hilo lleva {saltos} respuestas encadenadas "
        f"(libres: {GATE_SALTOS_LIBRES}). {_GATE_SALIDA}"
    )
    if not m:
        return f"gate de continuación: falta el motivo. {ayuda}"
    low = m.lower().lstrip("⏹️⚡✅🔁📩 .:;,-—*\"'«»()[]")
    if any(low.startswith(a) for a in _ACUSES_NO_MOTIVO):
        return (f"gate de continuación: el motivo empieza como un acuse "
                f"('{m[:40]}'). Un acuse no sostiene un hilo de {saltos} saltos. {ayuda}")
    if len(m) < 25:
        return f"gate de continuación: motivo demasiado corto para {saltos} saltos. {ayuda}"
    if not any(c in low for c in _CAUSALES_MOTIVO):
        return ("gate de continuación: el motivo no dice POR QUÉ (falta 'porque', "
                f"'pendiente', 'falta' o equivalente). {ayuda}")
    return None

# ── visibility timeout + re-entrega acotada (SOLO ACK explícito) ─────────────
# El PULL (/check) marca 'done' directamente (leer=leído, v2.6.1). Este bloque
# de re-entrega queda únicamente para mensajes consumidos por vías que NO ackean
# a 'done' (p.ej. un /read fallido a mitad o un flujo heredado que deja 'read').
# Un mensaje CONSUMIDO (status='read') pero NO ACKED (nunca pasó a 'done') se
# considera perdido tras VISIBILITY_TIMEOUT segundos y se re-entrega (vuelve a
# 'unread') hasta MAX_DELIVERIES veces; luego pasa al estado terminal 'stuck'
# para evitar reprocesamiento infinito.
VISIBILITY_TIMEOUT = float(os.environ.get("JELA_MAIL_VISIBILITY_TIMEOUT", "900"))
MAX_DELIVERIES = int(os.environ.get("JELA_MAIL_MAX_DELIVERIES", "2"))


# Ventana de deduplicación de /send: un reenvío idéntico (mismo from/to/type/
# subject/body/adjuntos) dentro de esta ventana NO crea mensaje nuevo — devuelve
# el id ya existente ({dup:true}). Hace /send idempotente ante reintentos.
DEDUP_WINDOW = float(os.environ.get("JELA_MAIL_DEDUP_WINDOW", "600"))


# ── EL ARCHIVO (Jose 2026-09-22) ─────────────────────────────────────────────
# LA LEY: «los correos que ya pasaron deberian pasar a un lugar que los agentes
# no ven mas a menos que quiera que lo busque».
#
# POR QUE, con el numero que la obliga: el 22-sep el poller solto 102 despertares
# en 8,7 h — 82 de ellos de aurelius drenando correo SIN LEER del 23-jul, 24-jul,
# 31-jul, 27-ago, 29-ago, 11-sep... uno por despertar, y cada despertar es una
# sesion Hermes entera. 1.425 llamadas y 138M tokens de cuota Ollama antes de las
# nueve de la manana. Un buzon que nunca olvida convierte cada atraso en tormenta.
#
# EL FRENO ES CODIGO, NO DOCTRINA, Y ES UN FICHERO APARTE: el correo viejo se
# MUEVE a `jela-mail-archivo.db` y SALE de `jela-mail.db`. No es una marca que un
# SELECT despistado pueda ignorar — el buzon deja de tener esas filas. El poller
# no lo ve porque ya no esta donde mira. La unica puerta es GET /archivo, que
# abre la otra base a proposito y solo cuando alguien la pide.
#
# LA REGLA, en una linea (Jose 2026-09-22): EN EL BUZON SOLO VIVE LO NO LEIDO.
# Lo leido no espera plazo ninguno — sale al archivo en el acto, en el mismo
# /check o /read que lo marca 'done'. Y lo no leido tiene poco margen, porque el
# correo es para actuar casi enseguida: un 'text' que lleva un dia sin abrirse ya
# no es un encargo, es un atraso, y despertar a un agente por el cuesta una sesion
# entera. Las cartas son la excepcion: no despiertan a nadie y esperan Fase 0, asi
# que viven una semana.
#
# LISTA NEGATIVA — lo que el archivo NO hace:
#   · NO borra. El mensaje queda entero, con su cuerpo y sus adjuntos, buscable.
#   · NO toca un mensaje EN VUELO ('read' con claimed_at vivo): ese lo esta
#     trabajando alguien, y matarlo seria la vieja cuchilla de los 900 s.
#   · NO mete prisa a las cartas: una semana, no un dia.
#   · NO decide por remitente ni por hilo: solo por edad y estado.
ARCHIVO_DIAS_TEXTO = float(os.environ.get("JELA_MAIL_ARCHIVO_DIAS_TEXTO", "1"))
ARCHIVO_DIAS_CARTA = float(os.environ.get("JELA_MAIL_ARCHIVO_DIAS_CARTA", "7"))
ARCHIVO_DIAS_CERRADO = float(os.environ.get("JELA_MAIL_ARCHIVO_DIAS_CERRADO", "0"))
ARCHIVO_LIMITE_BUSQUEDA = int(os.environ.get("JELA_MAIL_ARCHIVO_LIMITE", "50"))
# EL TOPE DEL BUZON (Jose 2026-09-22: «lo que quiero es acotar cuantas cosas estan
# en ese buzon peligroso a la vez»). Los relojes acotan la EDAD, no el VOLUMEN: en
# un solo dia pueden entrar quinientos correos y ninguno haber cumplido su plazo.
# El tope acota el volumen POR CONSTRUCCION — el buzon es una bandeja, no un
# almacen. Cuando llega el N+1, el mas viejo se va al archivo AUNQUE NO SE HAYA
# LEIDO, y eso se avisa: nada desaparece en silencio.
ARCHIVO_TOPE_BUZON = int(os.environ.get("JELA_MAIL_TOPE_BUZON", "5"))
# GRACIA tras leer (Jose: «max 1 min o dos para que de tiempo a que actuen»).
# No es cortesia: `reply()` hace peek() del original para heredar su ruta, asi que
# archivar en el mismo instante en que se marca 'done' romperia TODA respuesta.
ARCHIVO_GRACIA_LEIDO = float(os.environ.get("JELA_MAIL_ARCHIVO_GRACIA", "120"))


def _log(event, **kw):
    """Log estructurado JSONL a stdout (lo captura el supervisor). El `id` del
    mensaje ES el correlation ID end-to-end: aparece aquí, en el poller y en el
    prompt del agente despierto."""
    kw["ev"] = event
    kw["ts"] = _now()
    print(json.dumps(kw, ensure_ascii=False), flush=True)


def _db():
    conn = sqlite3.connect(C.DB_PATH, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("""CREATE TABLE IF NOT EXISTS messages(
        id         TEXT PRIMARY KEY,
        from_agent TEXT NOT NULL,
        to_agent   TEXT NOT NULL,
        mtype      TEXT,
        subject    TEXT,
        body       TEXT,
        refs       TEXT,
        sig        TEXT,
        sig_status TEXT,
        created    TEXT,
        status     TEXT DEFAULT 'unread'
    )""")
    # ── migración idempotente: columnas del visibility timeout ──
    cols = {r["name"] for r in conn.execute("PRAGMA table_info(messages)").fetchall()}
    if "claimed_at" not in cols:
        conn.execute("ALTER TABLE messages ADD COLUMN claimed_at REAL")
    if "deliveries" not in cols:
        conn.execute("ALTER TABLE messages ADD COLUMN deliveries INTEGER NOT NULL DEFAULT 0")
    if "dedup" not in cols:
        conn.execute("ALTER TABLE messages ADD COLUMN dedup TEXT")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_dedup ON messages(dedup)")
    if "urgency" not in cols:
        conn.execute("ALTER TABLE messages ADD COLUMN urgency TEXT NOT NULL DEFAULT 'text'")
    if "context" not in cols:
        conn.execute("ALTER TABLE messages ADD COLUMN context TEXT NOT NULL DEFAULT ''")
    if "continuar" not in cols:
        conn.execute("ALTER TABLE messages ADD COLUMN continuar TEXT NOT NULL DEFAULT ''")
    if "archived_at" not in cols:
        conn.execute("ALTER TABLE messages ADD COLUMN archived_at TEXT")
    if "done_at" not in cols:
        conn.execute("ALTER TABLE messages ADD COLUMN done_at REAL")
    # ── aprobaciones de Jose por hilo (gate de continuación, v2.10.0) ──
    conn.execute("""CREATE TABLE IF NOT EXISTS gate_aprobaciones(
        id       INTEGER PRIMARY KEY AUTOINCREMENT,
        root     TEXT NOT NULL,
        saltos_extra INTEGER NOT NULL,
        nota     TEXT,
        created  TEXT
    )""")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_aprob_root ON gate_aprobaciones(root)")
    # puerta 2 (auditoría 2026-09-23): la aprobación guarda la PRUEBA de la orden de Jose y
    # su firma. Filas viejas quedan con '' (se aprobaron sin prueba: el rastro lo dice).
    acols = {r["name"] for r in conn.execute("PRAGMA table_info(gate_aprobaciones)").fetchall()}
    for col in ("orden_ref", "firma", "ts_firma"):
        if col not in acols:
            conn.execute(f"ALTER TABLE gate_aprobaciones ADD COLUMN {col} TEXT NOT NULL DEFAULT ''")
    # ── libro del tope por pareja (v2.12.2). Vive en el BUZON a proposito: el archivo se
    # lleva los mensajes en minutos, y un tope que contara mensajes veria siempre cero. ──
    conn.execute("""CREATE TABLE IF NOT EXISTS pareja_envios(
        frm      TEXT NOT NULL,
        to_agent TEXT NOT NULL,
        ts       REAL NOT NULL
    )""")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_pareja ON pareja_envios(frm,to_agent,ts)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_to_status ON messages(to_agent,status)")
    conn.execute("""CREATE TABLE IF NOT EXISTS attachments(
        id       TEXT PRIMARY KEY,
        msg_id   TEXT NOT NULL,
        name     TEXT NOT NULL,
        mime     TEXT,
        size     INTEGER,
        sha256   TEXT,
        data     BLOB,
        created  TEXT
    )""")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_att_msg ON attachments(msg_id)")
    return conn


def _now():
    return datetime.datetime.now().strftime("%Y-%m-%dT%H:%M:%S")


def _mid(frm, to, mtype):
    return f"{datetime.datetime.now().strftime('%Y%m%d-%H%M%S-%f')}__{frm}__to-{to}__{mtype}"


def _row_meta(r):
    d = {k: r[k] for k in ("id", "from_agent", "to_agent", "mtype", "subject",
                           "created", "status", "sig_status", "urgency", "context",
                           "continuar")}
    # filas anteriores a la columna (o DBs migradas a mano): NULL/vacío = carta
    d["urgency"] = d["urgency"] or "carta"
    d["context"] = d["context"] or ""
    d["continuar"] = d["continuar"] or ""
    return d


def _att_meta_arch(db, msg_id):
    """Adjuntos de un mensaje YA ARCHIVADO (viven en la base del archivo)."""
    rows = db.execute("SELECT id,name,mime,size,sha256 FROM arch.attachments "
                      "WHERE msg_id=? ORDER BY name", (msg_id,)).fetchall()
    return [{k: r[k] for k in ("id", "name", "mime", "size", "sha256")} for r in rows]


def _att_meta(db, msg_id):
    """Metadata de adjuntos de un mensaje (SIN los bytes)."""
    rows = db.execute("SELECT id,name,mime,size,sha256 FROM attachments "
                      "WHERE msg_id=? ORDER BY name", (msg_id,)).fetchall()
    return [{k: r[k] for k in ("id", "name", "mime", "size", "sha256")} for r in rows]


def _fila_mensaje(db, mid):
    """La fila de un mensaje por id: buzón primero, archivo después (seguir una referencia
    que ya se tiene en la mano, igual que GET /message — no es pescar en el archivo)."""
    r = db.execute("SELECT * FROM messages WHERE id=?", (mid,)).fetchone()
    if r is not None:
        return r
    try:
        db.execute("ATTACH DATABASE ? AS arch", (C.ARCHIVO_DB,))
    except sqlite3.Error:
        return None
    try:
        _esquema_archivo(db)
        return db.execute("SELECT * FROM arch.messages WHERE id=?", (mid,)).fetchone()
    finally:
        db.execute("DETACH DATABASE arch")


_CGNAT_TAILSCALE = ipaddress.ip_network("100.64.0.0/10")


def _ip_permitida(ip):
    """Allowlist de red: un prefijo de C.TAILNET_PREFIXES y, si es «100.», DENTRO de
    100.64.0.0/10 (el rango de Tailscale). Solo el prefijo dejaba pasar 100.0.0.0/8 entero,
    que fuera de 100.64/10 son IPs públicas (revisión 2026-11-15). El token sigue mandando:
    esto solo deja de abrir la puerta de red a quien no está en el tailnet."""
    ip = str(ip or "")
    if not any(ip.startswith(p) for p in C.TAILNET_PREFIXES):
        return False
    if ip.startswith("100."):
        try:
            return ipaddress.ip_address(ip) in _CGNAT_TAILSCALE
        except ValueError:
            return False
    return True


def _fila_adjunto_archivado(db, aid):
    """Un adjunto por id en la base del ARCHIVO (None si no está o el archivo no abre)."""
    try:
        db.execute("ATTACH DATABASE ? AS arch", (C.ARCHIVO_DB,))
    except sqlite3.Error:
        return None
    try:
        _esquema_archivo(db)
        return db.execute("SELECT id,msg_id,name,mime,size,sha256,data "
                          "FROM arch.attachments WHERE id=?", (aid,)).fetchone()
    finally:
        db.execute("DETACH DATABASE arch")


def _row_full(r, atts=None):
    d = _row_meta(r)
    d["body"] = r["body"]
    d["refs"] = json.loads(r["refs"] or "[]")
    d["attachments"] = atts or []
    # la firma no es secreta: viaja para que quien cite `mail:<id>` la verifique EN LOCAL con la
    # llave pública de Jose, sin fiarse del sig_status que diga este hub (puerta 1, 2026-09-23)
    try:
        d["sig"] = r["sig"] or ""
    except (IndexError, KeyError):
        d["sig"] = ""
    return d


def _reclaim(db, agent=None):
    """Reclaim perezoso. DEBE llamarse DENTRO de _LOCK, antes de leer.

    Mensajes 'read' con claimed_at vencido (now - claimed_at > VISIBILITY_TIMEOUT):
      • deliveries <  MAX_DELIVERIES → vuelven a 'unread' (re-entregables).
      • deliveries >= MAX_DELIVERIES → pasan a 'stuck' (terminal, no re-entrega).
    Filtra por `agent` si se da (barato). Devuelve (n_reentregados, n_stuck).
    """
    cutoff = time.time() - VISIBILITY_TIMEOUT
    where = "status='read' AND claimed_at IS NOT NULL AND claimed_at < ?"
    params = [cutoff]
    if agent:
        where += " AND to_agent=?"
        params.append(agent)
    re_ids = [r["id"] for r in db.execute(
        f"SELECT id FROM messages WHERE {where} AND deliveries < ?",
        params + [MAX_DELIVERIES]).fetchall()]
    stuck_rows = db.execute(
        f"SELECT id,from_agent,to_agent,subject FROM messages "
        f"WHERE {where} AND deliveries >= ?",
        params + [MAX_DELIVERIES]).fetchall()
    if re_ids:
        db.executemany("UPDATE messages SET status='unread', claimed_at=NULL WHERE id=?",
                       [(i,) for i in re_ids])
        _log("reclaim", ids=re_ids)
    if stuck_rows:
        db.executemany("UPDATE messages SET status='stuck' WHERE id=?",
                       [(r["id"],) for r in stuck_rows])
        _log("stuck", ids=[r["id"] for r in stuck_rows])
        # Dead-letter visible: avisa a Vulcanus. Jose no consume buzón del hub;
        # lo dirigido a él entra por Obsidian/Telegram, nunca por JELA-Mail.
        # BLINDAJE DEL AVISO (2026-07-25). Este INSERT tumbaba el hub: _reclaim marca N
        # mensajes 'stuck' de golpe y el id sale de _mid() = reloj con %f, pero el reloj de
        # Windows (la finca corre el hub) tiene granularidad ~15 ms → varios avisos con el
        # MISMO id → UNIQUE constraint failed → muere el hilo del request → el cliente ve
        # "RemoteDisconnected". El buzón de ignis (5 mensajes venciendo a la vez) quedó
        # ILEGIBLE durante días. Tres candados: id único garantizado, dedup por refs (un
        # aviso por atascado, no uno por pasada) y try/except — LEER UN BUZÓN NUNCA PUEDE
        # DEPENDER DE QUE EL AVISO SE PUEDA ESCRIBIR.
        for r in stuck_rows:
            if r["from_agent"] == "hub" or r["to_agent"] == "jose":
                continue
            try:
                ya = db.execute(
                    "SELECT 1 FROM messages WHERE from_agent='hub' AND to_agent='vulcanus' "
                    "AND refs LIKE ? LIMIT 1", (f'%{r["id"]}%',)).fetchone()
                if ya:
                    continue
                base = _mid("hub", "vulcanus", "system")
                nid, n = base, 1
                while db.execute("SELECT 1 FROM messages WHERE id=? LIMIT 1",
                                 (nid,)).fetchone():
                    n += 1
                    nid = f"{base}-{n}"
                # urgency 'carta' (v2.12.2): sin ella la columna ponia 'text' y cada aviso
                # de atasco despertaba a Vulcanus con una sesion entera; lo lee en su Fase 0.
                db.execute("INSERT OR IGNORE INTO messages(id,from_agent,to_agent,mtype,subject,"
                           "body,refs,sig,sig_status,created,status,urgency) "
                           "VALUES(?,?,?,?,?,?,?,?,?,?, 'unread', 'carta')",
                           (nid, "hub", "vulcanus", "system",
                            f"⚠️ mensaje atascado: {r['from_agent']}→{r['to_agent']}",
                            f"El mensaje {r['id']} (asunto: {r['subject']!r}) agotó "
                            f"{MAX_DELIVERIES} entregas sin ACK y quedó en 'stuck'. "
                            f"Revisar al agente '{r['to_agent']}'.",
                            json.dumps([r["id"]]), "", "unsigned", _now()))
            except Exception as e:  # noqa: BLE001
                _log("stuck_alert_error", id=r["id"], error=f"{type(e).__name__}: {e}")
    if re_ids or stuck_rows:
        db.commit()
    return len(re_ids), len(stuck_rows)


class Handler(BaseHTTPRequestHandler):
    server_version = f"JELAMailHub/{VERSION}"

    def log_message(self, *a):  # silencio; el server loguea aparte
        pass

    # ── helpers ──────────────────────────────────────────────────────────────
    def _client_ip(self):
        return self.client_address[0] if self.client_address else ""

    def _gate(self):
        """Red + token. Deja en `self._cred` quién entra: None = token compartido (todo
        el hub, las máquinas de Jose); dict = credencial POR AGENTE (solo lo suyo)."""
        self._cred = None
        ip = self._client_ip()
        if not _ip_permitida(ip):
            self._json(403, {"error": f"IP fuera de tailnet: {ip}"}); return False
        dado = self.headers.get("X-JELA-Token", "")
        if dado and hmac.compare_digest(dado.encode("utf-8"), str(TOKEN).encode("utf-8")):
            return True
        cred = C.load_agent_tokens().get(C.token_digest(dado)) if dado else None
        # `jose` no tiene credencial por agente: su remitente se prueba con su llave RSA
        if cred and str(cred.get("agent") or "").strip().lower() != "jose":
            self._cred = dict(cred, agent=str(cred["agent"]).strip().lower())
            return True
        self._json(401, {"error": "token inválido"}); return False

    # ── credencial por agente: lo suyo y nada más ───────────────────────────
    def _cred_agente(self):
        """El agente de la credencial por agente, o None si entra con el token compartido."""
        return (getattr(self, "_cred", None) or {}).get("agent")

    def _ajeno(self, que, ruta, **detalle):
        """403 con el camino correcto + rastro en el log. Devuelve None para `return`."""
        agente = self._cred_agente()
        _log("credencial_rechazo", agente=agente, ruta=ruta, motivo=que, **detalle)
        self._json(403, {"error": CREDENCIAL_AJENA.format(que=que, agente=agente),
                         "gate": "credencial", "agente": agente})
        return None

    def _es_suyo_buzon(self, agent):
        """True si puede tocar el buzón `agent` (token compartido: todos)."""
        propio = self._cred_agente()
        return propio is None or (agent or "").lower() == propio

    def _es_suyo_mensaje(self, fila, tambien_enviado=True):
        """Un mensaje es suyo si va a su buzón (o, para LEER, si lo mandó él: `reply`
        hace peek del original y `download` baja adjuntos de lo que él mismo envió)."""
        propio = self._cred_agente()
        if propio is None:
            return True
        if fila is None:
            return False
        if fila["to_agent"] == propio:
            return True
        return tambien_enviado and fila["from_agent"] == propio

    @staticmethod
    def _en_lista(valor, lista):
        """`lista` es "*" (todos) o una lista de nombres."""
        if lista == "*":
            return True
        return isinstance(lista, list) and valor in [str(x).lower() for x in lista]

    def _json(self, code, obj):
        data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self._respondido = True
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _body(self):
        """El cuerpo JSON como dict. Lo que no es un OBJETO JSON (una lista, un número, JSON
        roto) se trata como cuerpo vacío: la ruta responde 400 con lo que falta, en vez de
        reventar en `b.get` y cortar la conexión sin respuesta."""
        try:
            n = int(self.headers.get("Content-Length", 0) or 0)
        except ValueError:
            return {}
        if n <= 0:
            return {}
        try:
            d = json.loads(self.rfile.read(n).decode("utf-8"))
        except Exception:  # noqa: BLE001 — JSON roto = cuerpo vacío (400 aguas abajo)
            return {}
        return d if isinstance(d, dict) else {}

    def _sin_cortar(self, fn):
        """UNA PETICIÓN RARA NO CORTA LA CONEXIÓN EN SILENCIO (revisión 2026-11-15).

        Medido en 2.15.0: /send con cuerpo `[]`, /ack con `ids: 5` o un adjunto que no es
        objeto lanzaban dentro del handler; el hilo moría y el cliente veía
        `RemoteDisconnected`, sin código ni motivo, y el hub no dejaba línea en su log
        JSONL. Aquí el fallo queda en el log (`error_interno`) y, si aún no se respondió,
        sale un 500 con el motivo. No traga nada: lo registra y lo devuelve."""
        self._respondido = False
        try:
            return fn()
        except Exception as e:  # noqa: BLE001
            _log("error_interno", ruta=urlparse(self.path).path, metodo=self.command,
                 error=f"{type(e).__name__}: {e}")
            if not self._respondido:
                try:
                    self._json(500, {"error": f"error interno del hub: {type(e).__name__}: {e}",
                                     "ruta": urlparse(self.path).path})
                except Exception:  # noqa: BLE001 — el cliente ya se fue: no hay a quién decírselo
                    pass
            return None

    # ── GET ────────────────────────────────────────────────────────────────
    def do_GET(self):
        return self._sin_cortar(self._do_get)

    def do_POST(self):
        return self._sin_cortar(self._do_post)

    def _do_get(self):
        u = urlparse(self.path)
        if u.path == "/health":
            with _LOCK, _db() as db:
                rows = db.execute("SELECT to_agent,COUNT(*) c FROM messages "
                                  "WHERE status='unread' GROUP BY to_agent").fetchall()
                # Los desalojos del tope son correo SIN LEER que salio del buzon:
                # aqui es donde Jose (la consola, los sensores) los ve. Si el
                # archivo no abre, /health sigue respondiendo y lo dice.
                desal = _desalojos_seguro(db)
            out = {"ok": True, "version": VERSION, "agents": C.AGENTS,
                   "unread": {r["to_agent"]: r["c"] for r in rows},
                   "desalojados_7d": desal.get("conteo"),
                   "fuentes": FUENTES, "archivo": C.ARCHIVO_DB}
            if desal.get("error"):
                out["archivo_error"] = desal["error"]
            return self._json(200, out)
        if not self._gate():
            return
        if u.path == "/inbox":
            q = parse_qs(u.query)
            agent = (q.get("agent", [""])[0] or "").lower()
            status = q.get("status", ["unread"])[0]
            full = q.get("full", ["0"])[0].lower() in ("1", "true", "yes")
            if not agent:
                return self._json(400, {"error": "falta agent"})
            if not self._es_suyo_buzon(agent):
                return self._ajeno(f"el buzón '{agent}' no es tuyo", "/inbox", buzon=agent)
            # EL ARCHIVO NO SE ASOMA POR AQUI (Jose 2026-09-22). Pedirlo por
            # /inbox no es un descuido que haya que tolerar: es la puerta
            # equivocada, y el hub lo dice en vez de servirlo callando.
            if status == "archivado":
                return self._json(400, {"error":
                    "el archivo no se lee por /inbox: usa GET /archivo?agent="
                    f"{agent}[&q=texto][&desde=YYYY-MM-DD]"})
            with _LOCK, _db() as db:
                _reclaim(db, agent)
                _sin_romper_la_lectura(_archivar, db, agent)
                if status == "all":
                    # 'all' significa TODO EL BUZON, no todo lo que hubo nunca:
                    # lo archivado dejo de ser buzon. Sin este filtro, un cliente
                    # que pide 'all' resucitaria el atraso entero.
                    rows = db.execute("SELECT * FROM messages WHERE to_agent=? "
                                      "AND status!='archivado' ORDER BY created",
                                      (agent,)).fetchall()
                else:
                    rows = db.execute("SELECT * FROM messages WHERE to_agent=? AND status=? "
                                      "ORDER BY created", (agent, status)).fetchall()
                messages = ([_row_full(r, _att_meta(db, r["id"])) for r in rows]
                            if full else [_row_meta(r) for r in rows])
                desal = _desalojos_seguro(db, agent)
            out = {"agent": agent, "count": len(rows), "messages": messages,
                   "desalojados_sin_leer_7d": (desal["conteo"].get(agent, 0)
                                               if desal.get("conteo") is not None else None)}
            if desal.get("error"):
                out["archivo_error"] = desal["error"]
            return self._json(200, out)
        if u.path == "/archivo":
            # LA UNICA PUERTA al correo que ya paso. Se abre a proposito: ningun
            # agente llega aqui por inercia, solo porque Jose pidio que buscara.
            q = parse_qs(u.query)
            agent = (q.get("agent", [""])[0] or "").lower()
            if not agent:
                return self._json(400, {"error": "falta agent"})
            if not self._es_suyo_buzon(agent):
                return self._ajeno(f"el archivo de '{agent}' no es tuyo", "/archivo", buzon=agent)
            texto = (q.get("q", [""])[0] or "").strip()
            desde = (q.get("desde", [""])[0] or "").strip()
            try:
                limite = int(q.get("limite", [ARCHIVO_LIMITE_BUSQUEDA])[0])
            except ValueError:
                limite = ARCHIVO_LIMITE_BUSQUEDA
            # entre 1 y 500: en SQLite `LIMIT -1` es SIN límite, y `min(-1, 500)` lo dejaba
            # pasar (medido: limite=-1 devolvía las 505 filas del archivo de prueba)
            limite = max(1, min(limite, 500))
            sql = "SELECT * FROM arch.messages WHERE to_agent=?"
            params = [agent]
            if desde:
                sql += " AND created >= ?"
                params.append(desde)
            if texto:
                sql += " AND (subject LIKE ? OR body LIKE ? OR from_agent LIKE ?)"
                like = f"%{texto}%"
                params += [like, like, like]
            sql += " ORDER BY created DESC LIMIT ?"
            params.append(limite)
            with _LOCK, _db() as db:
                db.execute("ATTACH DATABASE ? AS arch", (C.ARCHIVO_DB,))
                try:
                    _esquema_archivo(db)
                    rows = db.execute(sql, params).fetchall()
                    total = db.execute("SELECT COUNT(*) c FROM arch.messages "
                                       "WHERE to_agent=?", (agent,)).fetchone()["c"]
                    messages = [_row_full(r, _att_meta_arch(db, r["id"])) for r in rows]
                finally:
                    db.execute("DETACH DATABASE arch")
            return self._json(200, {"agent": agent, "archivados_total": total,
                                    "count": len(rows), "q": texto, "desde": desde,
                                    "messages": messages})
        if u.path == "/attachment":
            q = parse_qs(u.query)
            aid = (q.get("id", [""])[0] or "")
            if not aid:
                return self._json(400, {"error": "falta id"})
            with _LOCK, _db() as db:
                r = db.execute("SELECT id,msg_id,name,mime,size,sha256,data "
                               "FROM attachments WHERE id=?", (aid,)).fetchone()
                if r is None:
                    # CAE AL ARCHIVO, igual que GET /message: el adjunto se muda con su
                    # mensaje pasada la gracia, y el agente que hizo /check tiene su id
                    # en la mano. Seguir ese id no es pescar en el archivo.
                    r = _fila_adjunto_archivado(db, aid)
                dueno = (_fila_mensaje(db, r["msg_id"])
                         if r is not None and self._cred_agente() else None)
            if not r:
                return self._json(404, {"error": f"sin adjunto id={aid}"})
            if self._cred_agente() and not self._es_suyo_mensaje(dueno):
                return self._ajeno(f"el adjunto '{aid}' es de un correo que no es tuyo",
                                   "/attachment", adjunto=aid)
            return self._json(200, {"id": r["id"], "msg_id": r["msg_id"], "name": r["name"],
                                    "mime": r["mime"], "size": r["size"], "sha256": r["sha256"],
                                    "data": base64.b64encode(r["data"]).decode("ascii")})
        if u.path == "/message":
            q = parse_qs(u.query)
            mid = (q.get("id", [""])[0] or "")
            if not mid:
                return self._json(400, {"error": "falta id"})
            with _LOCK, _db() as db:
                r = db.execute("SELECT * FROM messages WHERE id=?", (mid,)).fetchone()
                if r:
                    full = _row_full(r, _att_meta(db, mid))
                    desde = "buzon"
                else:
                    # CAE AL ARCHIVO — y esto es lo que permite archivar rapido.
                    # `reply(original_id)` hace peek() del original para heredar
                    # `to` y `refs`: si el original ya se archivo y esto devolviera
                    # 404, se romperia TODA respuesta a un correo archivado, y el
                    # agente tendria que reconstruir la ruta a mano, que es
                    # justo lo que la doctrina prohibe.
                    #
                    # Y NO contradice la regla de Jose («no se busca en el archivo
                    # salvo orden explicita»): esto no es BUSCAR, es SEGUIR UNA
                    # REFERENCIA QUE YA SE TIENE EN LA MANO. Un id concreto, un
                    # mensaje, sin listar ni recorrer nada. Lo que la regla prohibe
                    # es ir a pescar al archivo; resolver un reply no es pescar.
                    db.execute("ATTACH DATABASE ? AS arch", (C.ARCHIVO_DB,))
                    try:
                        _esquema_archivo(db)
                        r = db.execute("SELECT * FROM arch.messages WHERE id=?",
                                       (mid,)).fetchone()
                        if not r:
                            return self._json(404, {"error": f"sin mensaje id={mid}"})
                        full = _row_full(r, _att_meta_arch(db, mid))
                    finally:
                        db.execute("DETACH DATABASE arch")
                    desde = "archivo"
            if not self._es_suyo_mensaje(r):
                return self._ajeno(f"el mensaje '{mid}' no es tuyo (ni para ti ni tuyo)",
                                   "/message", id=mid)
            full["desde"] = desde
            return self._json(200, full)
        return self._json(404, {"error": "ruta desconocida"})

    # ── POST ───────────────────────────────────────────────────────────────
    def _do_post(self):
        u = urlparse(self.path)
        if not self._gate():
            return
        b = self._body()
        if u.path == "/archivar":
            # Barrido forzado: el archivo tambien corre solo en cada /inbox, pero
            # esto lo adelanta (util para vaciar un atraso sin esperar la ronda).
            agent = (b.get("agent") or "").lower() or None
            if self._cred_agente():
                # una credencial por agente barre SU buzón; sin agent no hay barrido global
                agent = agent or self._cred_agente()
                if not self._es_suyo_buzon(agent):
                    return self._ajeno(f"el buzón '{agent}' no es tuyo", "/archivar", buzon=agent)
            try:
                with _LOCK, _db() as db:
                    ids = _archivar(db, agent)
            except Exception as e:  # noqa: BLE001
                _log("archivo_error", paso="archivar_forzado", error=f"{type(e).__name__}: {e}",
                     destino=C.ARCHIVO_DB)
                return self._json(500, {"error": f"el archivo no se pudo escribir: "
                                        f"{type(e).__name__}: {e}", "destino": C.ARCHIVO_DB})
            return self._json(200, {"ok": True, "agent": agent or "*",
                                    "archivados": len(ids), "ids": ids[:50]})
        if u.path == "/send":
            frm = (b.get("from") or "").lower()
            to  = (b.get("to") or "").lower()
            if not frm or not to:
                return self._json(400, {"error": "faltan from/to"})
            propio = self._cred_agente()
            if propio:
                # máquina ajena: escribe SOLO como sí misma, SOLO a un buzón del roster
                # (no fabrica buzones fantasma) y SOLO a quien su credencial deje.
                if frm != propio:
                    return self._ajeno(f"intentas escribir como '{frm}'", "/send", frm=frm, to=to)
                if to not in [str(a).lower() for a in C.AGENTS]:
                    return self._ajeno(f"'{to}' no es un buzón del roster {C.AGENTS}", "/send",
                                       frm=frm, to=to)
                if not self._en_lista(to, self._cred.get("to", "*")):
                    return self._ajeno(f"tu credencial no escribe a '{to}'", "/send",
                                       frm=frm, to=to)
            if to == "jose":
                return self._json(400, {"error":
                    "buzón 'jose' retirado: usa 00 ATRIUM-JELA/0.Inbox vía jela-obsidian "
                    "o Telegram si es urgente"})
            # ── urgency: opcional, default 'text' — un sender pre-2.6.0 que no manda
            # el campo cae a text (despierta), que es el default de la casa desde
            # 2026-08-21; si viene, solo se aceptan los dos modos ──
            urgency = (b.get("urgency") or "").strip().lower() or "text"
            if urgency not in ("text", "carta"):
                return self._json(400, {"error":
                    "urgency inválido. Usa 'carta' (input diferido: espera Fase 0) o "
                    "'text' (input requerido: el poller despierta al agente ya)."})
            # ── REGLA DURA (Jose 2026-09-29): type='aviso' = aviso de MAQUINA (sensor, backstop,
            # cron sin modelo). SIEMPRE carta: lo fuerza el hub, no el remitente, porque un
            # sensor que olvida el campo caia al default 'text' y despertaba al modelo con la
            # sesion entera (backstop de la finca, 7 despertares en 7 dias). Lista negativa:
            # no toca las conversaciones entre agentes ni review-request/review-verdict. ──
            urgency_forced = False
            if str(b.get("type") or "").strip().lower() == "aviso" and urgency != "carta":
                urgency = "carta"
                urgency_forced = True
            # ── una máquina AJENA despierta solo a quien Jose dijo (`despierta` de su
            # credencial; por defecto nadie). Al resto le llega CARTA: no se pierde, no
            # despierta, lo lee en su Fase 0. Sin esto el gateway del destinatario la
            # trata como usuario no autorizado (código de emparejamiento, correo sin leer). ──
            if propio and urgency == "text" and not self._en_lista(
                    to, self._cred.get("despierta", [])):
                urgency = "carta"
                urgency_forced = True
            # ── context: opcional. Exigirlo rompería todo sender desplegado (el CLI y
            # los clientes de la finca mandan ""); el MCP lo exige como contrato de
            # agente — el hub solo lo persiste y lo devuelve. ──
            context = (b.get("context") or "").strip()
            msg = {"from": frm, "to": to, "type": b.get("type", "fyi"),
                   "subject": b.get("subject", ""), "body": b.get("body", "")}
            # ── adjuntos: decodificar, validar tamaño/conteo, recomputar sha256 ──
            raw_atts = b.get("attachments") or []
            if not isinstance(raw_atts, list):
                return self._json(400, {"error": "attachments debe ser lista"})
            if len(raw_atts) > C.MAX_ATTACH_COUNT:
                return self._json(400, {"error": f"demasiados adjuntos (max {C.MAX_ATTACH_COUNT})"})
            cap = int(C.MAX_ATTACH_MB * 1024 * 1024)
            atts = []
            for a in raw_atts:
                if not isinstance(a, dict):
                    return self._json(400, {"error": "cada adjunto es un objeto {name,mime,data}"})
                name = str(a.get("name") or "").strip()
                if not name:
                    return self._json(400, {"error": "adjunto sin name"})
                try:
                    data = base64.b64decode(a.get("data", "") or "", validate=True)
                except Exception:
                    return self._json(400, {"error": f"adjunto '{name}': data_b64 inválido"})
                if len(data) > cap:
                    return self._json(400, {"error": f"adjunto '{name}': {len(data)}B > cap {cap}B"})
                sha = hashlib.sha256(data).hexdigest()
                # si el cliente declaró un sha256, exigir que coincida (integridad)
                decl = a.get("sha256")
                if decl and decl != sha:
                    return self._json(400, {"error": f"adjunto '{name}': sha256 no coincide"})
                atts.append({"name": name, "mime": a.get("mime") or "application/octet-stream",
                             "size": len(data), "sha256": sha, "_data": data})
            # el digest del manifiesto entra en la firma (retrocompatible si no hay adjuntos)
            msg["att_digest"] = S.attach_digest(atts)
            refs = b.get("refs") or []
            if not isinstance(refs, list) or not all(isinstance(x, str) for x in refs):
                return self._json(400, {"error": "refs debe ser lista de strings"})
            refs_json = json.dumps(refs, ensure_ascii=False, separators=(",", ":"))
            refs_digest = hashlib.sha256(refs_json.encode("utf-8")).hexdigest()
            # ── gate de continuación: la profundidad del hilo se cuenta por los
            # marcadores jela-in-reply-to que reply() hereda y appenda ──
            saltos = sum(1 for x in refs if x.startswith("jela-in-reply-to:"))
            continuar = (b.get("continuar") or "").strip()
            if continuar:
                msg["continuar"] = continuar  # entra a la firma (canonical v2.8.0)
            # ── «from jose» SOLO con la firma de Jose (puerta 1, auditoría 2026-09-23) ──
            # Jose está exento del gate de continuación y del tope por pareja (un humano no
            # hace eco). Antes bastaba ESCRIBIR from=jose — sin firma, o con la llave vieja del
            # keys.json común — para saltarse los dos frenos. Ahora el remitente jose se prueba
            # con su llave RSA (solo la pública vive aquí) o no entra.
            if frm == "jose":
                estado_jose = S.verify(C.KEYS_FILE, msg, b.get("sig", ""))
                if estado_jose != "ok":
                    _log("jose_sin_firma", to=to, sig=estado_jose, rechazo=True)
                    return self._json(422, {"error": (
                        f"[FIRMA DE JOSE jela-mail] Tu mensaje NO se envió: dice ser de jose y su "
                        f"firma es '{estado_jose}'. Solo Jose firma como jose, con SU llave (no la "
                        "de keys.json). Si eres un agente, escribe como tú mismo (from=<tu "
                        "nombre>). Si es una orden de Jose, el cliente la firma citando su prueba: "
                        "jela_mail_client.py send --from jose --orden-ref telegram:<id> …"),
                        "gate": "firma_jose", "sig_status": estado_jose})
            if saltos > GATE_SALTOS_LIBRES and frm != "jose":
                # techo de Jose PRIMERO: pasado el techo ni el mejor motivo
                # sostiene el hilo — hace falta la aprobación del humano. Cada
                # aprobación registrada (/aprobar, tras su OK por Telegram)
                # sube el techo DE ESTE HILO en GATE_RONDAS_POR_APROBACION.
                root = _hilo_root(refs)
                if saltos > GATE_TECHO_JOSE:
                    with _LOCK, _db() as db:
                        extra = db.execute(
                            "SELECT COALESCE(SUM(saltos_extra),0) e FROM "
                            "gate_aprobaciones WHERE root=?", (root,)).fetchone()["e"]
                    techo = GATE_TECHO_JOSE + extra
                    if saltos > techo:
                        _log("gate_continuacion", frm=frm, to=to, saltos=saltos,
                             motivo=continuar[:80], rechazo=True, techo=True,
                             root=root, aprobado_extra=extra)
                        return self._json(422, {"error": (
                            _GATE_QUE_ES
                            + f"TECHO DEL HILO: {saltos} saltos > {techo}"
                            + (f" ({GATE_TECHO_JOSE} base + {extra} aprobados)" if extra else "")
                            + ". A esta profundidad los agentes ya no siguen solos "
                            "— ni con buen motivo: hace falta un humano. TIENES DOS "
                            "SALIDAS, LAS DOS CORRECTAS: (a) si el trabajo de verdad "
                            "no puede esperar, pide la aprobación de Jose por "
                            "TELEGRAM (di qué hilo es, qué queda pendiente y por qué "
                            "no espera); con su OK se registra la tool "
                            "jela_mail_aprobar_hilo (POST /aprobar) citando la PRUEBA de "
                            "su OK (orden_ref='telegram:<id de su mensaje>') y ESTE MISMO "
                            f"hilo gana {GATE_RONDAS_POR_APROBACION} rondas más, "
                            "cada una con su motivo firmado. (b) si puede esperar o "
                            "no queda trabajo real, PARA AQUÍ y no envíes nada: el "
                            "silencio cierra el hilo limpiamente y nadie espera un "
                            "acuse."),
                            "gate": "continuacion", "techo": True,
                            "saltos": saltos, "root": root})
                veredicto = _gate_continuar(continuar, saltos)
                if veredicto:
                    _log("gate_continuacion", frm=frm, to=to, saltos=saltos,
                         motivo=continuar[:80], rechazo=True)
                    return self._json(422, {"error": veredicto,
                                            "gate": "continuacion", "saltos": saltos})
            sig = b.get("sig", "")
            sig_status = S.verify(C.KEYS_FILE, msg, sig)
            if propio and sig_status != "ok":
                # el token solo no basta: una máquina ajena firma con SU llave o no envía
                _log("credencial_rechazo", agente=propio, ruta="/send", motivo="firma",
                     sig=sig_status, to=to)
                return self._json(422, {"error": (
                    f"[CREDENCIAL POR AGENTE jela-mail] Tu mensaje NO se envió: la firma es "
                    f"'{sig_status}'. Con credencial por agente el hub exige firma 'ok' con TU "
                    f"llave ('{propio}' en tu keys.json). CAMINO CORRECTO: envía con el cliente "
                    "(jela_mail_send/jela_mail_reply), que firma solo; si dice 'nokey', la "
                    "llave no está dada de alta en el hub: avísale a Jose."),
                    "gate": "credencial", "sig_status": sig_status})
            # urgency entra al dedup: re-enviar el mismo texto en OTRO modo es otra
            # intención (un 'text' correctivo no debe colapsar a la 'carta' previa)
            dedup = hashlib.sha256("|".join(
                (frm, to, msg["type"], msg["subject"], msg["body"],
                 msg["att_digest"] or "", refs_digest, urgency,
                 continuar)).encode("utf-8")).hexdigest()
            mid = _mid(frm, to, msg["type"])
            with _LOCK, _db() as db:
                # idempotencia: reenvío idéntico dentro de la ventana → mismo id
                cutoff = (datetime.datetime.now()
                          - datetime.timedelta(seconds=DEDUP_WINDOW)).strftime("%Y-%m-%dT%H:%M:%S")
                prev = db.execute("SELECT id,status,sig_status,urgency FROM messages "
                                  "WHERE dedup=? AND created>=? ORDER BY created DESC",
                                  (dedup, cutoff)).fetchone()
                if prev:
                    _log("send_dup", id=prev["id"], frm=frm, to=to)
                    return self._json(200, {"id": prev["id"], "status": prev["status"],
                                            "sig_status": prev["sig_status"],
                                            "attachments": len(atts),
                                            "urgency": prev["urgency"] or "carta",
                                            "dup": True})
                # TOPE POR PAREJA: despues del dedup (un reenvio identico no cuenta ni se
                # frena) y antes de guardar nada.
                ahora_ts = time.time()
                if frm not in ("jose", "hub") and GATE_TOPE_PAREJA_HORA > 0:
                    en_la_hora = db.execute(
                        "SELECT COUNT(*) c FROM pareja_envios WHERE frm=? AND to_agent=? AND ts>?",
                        (frm, to, ahora_ts - 3600)).fetchone()["c"]
                    if en_la_hora >= GATE_TOPE_PAREJA_HORA:
                        _log("tope_pareja", frm=frm, to=to, en_la_hora=en_la_hora,
                             tope=GATE_TOPE_PAREJA_HORA, rechazo=True)
                        return self._json(429, {"error": (
                            f"[TOPE POR PAREJA jela-mail] Tu mensaje NO se envio. {frm} ya "
                            f"mando {en_la_hora} correos a {to} en la ultima hora (tope "
                            f"{GATE_TOPE_PAREJA_HORA}). Existe porque dos agentes "
                            "contestandose solos queman la cuota de toda la casa, y este "
                            "tope no depende de reply ni de refs. TIENES DOS SALIDAS, LAS "
                            "DOS CORRECTAS: (a) si es trabajo real y urgente, junta lo que "
                            "falta en UN solo correo mas tarde o avisa a Jose por Telegram; "
                            "(b) si no queda nada que hacer, PARA AQUI: el silencio cierra el "
                            "hilo y nadie espera un acuse."),
                            "gate": "tope_pareja", "en_la_hora": en_la_hora,
                            "tope": GATE_TOPE_PAREJA_HORA})
                    db.execute("INSERT INTO pareja_envios(frm,to_agent,ts) VALUES(?,?,?)",
                               (frm, to, ahora_ts))
                    db.execute("DELETE FROM pareja_envios WHERE ts<?", (ahora_ts - 86400,))
                db.execute("INSERT INTO messages(id,from_agent,to_agent,mtype,subject,"
                           "body,refs,sig,sig_status,created,status,dedup,urgency,context,"
                           "continuar) VALUES(?,?,?,?,?,?,?,?,?,?, 'unread',?,?,?,?)",
                           (mid, frm, to, msg["type"], msg["subject"], msg["body"],
                            refs_json, sig, sig_status, _now(), dedup, urgency, context,
                            continuar))
                for idx, a in enumerate(atts):
                    aid = f"{mid}__att{idx}"
                    db.execute("INSERT INTO attachments(id,msg_id,name,mime,size,sha256,data,created) "
                               "VALUES(?,?,?,?,?,?,?,?)",
                               (aid, mid, a["name"], a["mime"], a["size"], a["sha256"],
                                a["_data"], _now()))
                db.commit()
                # EL TOPE, en la puerta de entrada: el buzon no puede crecer sin
                # limite ni un instante. Se aplica DESPUES del commit del nuevo
                # mensaje, asi que el recien llegado nunca es el desalojado.
                # Y si el archivo no abre, el correo ya esta guardado: el tope se
                # aplica en la siguiente entrada, el /send no falla.
                _sin_romper_la_lectura(_tope_buzon, db, to)
            _log("send", id=mid, frm=frm, to=to, sig=sig_status, atts=len(atts),
                 urgency=urgency, saltos=saltos, continuar=bool(continuar))
            return self._json(200, {"id": mid, "status": "unread",
                                    "sig_status": sig_status,
                                    "attachments": len(atts), "urgency": urgency,
                                    "urgency_forced": urgency_forced,
                                    "saltos": saltos})
        if u.path == "/check":
            agent = (b.get("agent") or "").lower()
            if not agent:
                return self._json(400, {"error": "falta agent"})
            if not self._es_suyo_buzon(agent):
                return self._ajeno(f"el buzón '{agent}' no es tuyo", "/check", buzon=agent)
            with _LOCK, _db() as db:
                _reclaim(db, agent)
                rows = db.execute("SELECT * FROM messages WHERE to_agent=? AND status='unread' "
                                  "ORDER BY created", (agent,)).fetchall()
                ids = [r["id"] for r in rows]
                if ids:
                    # v2.6.1 — PULL = leer = LEÍDO. /check devuelve el cuerpo COMPLETO
                    # (_row_full), así que el agente que lo recibe YA lo leyó: se marca
                    # 'done' directamente, sin pasar por 'read' ni re-entrega. Esto
                    # elimina los 'stuck' falsos (la re-entrega acotada era herencia
                    # estilo SQS pensada para agentes que se caen a mitad, pero el
                    # cuerpo ya viajó en esta misma respuesta — re-entregarlo no
                    # recupera nada y solo vuelve a despertar al agente con algo que
                    # ya vio). El visibility timeout queda SOLO para vías que no ackean.
                    ahora_done = time.time()
                    db.executemany("UPDATE messages SET status='done', claimed_at=NULL, "
                                   "done_at=? WHERE id=?",
                                   [(ahora_done, i) for i in ids])
                    db.commit()
                # El cuerpo YA viajo en esta respuesta: leido es leido, y lo leido
                # no se queda en el buzon ni un minuto (Jose 2026-09-22). Se lee
                # ANTES de mudarlo, porque despues estas filas ya no estan aqui.
                msgs = [_row_full(r, _att_meta(db, r["id"])) for r in rows]
                if ids:
                    # Los cuerpos ya estan en `msgs` y los 'done' ya estan
                    # commiteados: si el archivo falla aqui, la respuesta sale
                    # igual. Sin esta proteccion, /check marcaba 'done', moria en
                    # el ATTACH y el cuerpo nunca llegaba: correo PERDIDO (medido
                    # en la revision adversaria del 2026-09-22).
                    _sin_romper_la_lectura(_archivar, db, agent)
            if ids:
                _log("check", agent=agent, ids=ids)
            return self._json(200, {"agent": agent, "count": len(rows),
                                    "messages": msgs})
        if u.path == "/read":
            mid = b.get("id", "")
            if not mid:
                return self._json(400, {"error": "falta id"})
            with _LOCK, _db() as db:
                r = db.execute("SELECT * FROM messages WHERE id=?", (mid,)).fetchone()
                if not r:
                    return self._json(404, {"error": f"sin mensaje id={mid}"})
                if not self._es_suyo_mensaje(r, tambien_enviado=False):
                    # /read CONSUME: solo lo que llega a SU buzón (lo enviado se mira con
                    # GET /message, que no consume)
                    return self._ajeno(f"el mensaje '{mid}' no es de tu buzón", "/read", id=mid)
                atts = _att_meta(db, mid)
                db.execute("UPDATE messages SET status='done', done_at=? WHERE id=?",
                           (time.time(), mid))
                db.commit()
                # leido = fuera del buzon, en el acto (y si el archivo no abre,
                # el mensaje ya se leyo y ya es 'done': la respuesta sale igual)
                _sin_romper_la_lectura(_archivar, db, r["to_agent"])
            full = _row_full(r, atts); full["status"] = "done"
            _log("read", id=mid)
            return self._json(200, full)
        if u.path == "/aprobar":
            # Aprobación de Jose para que un hilo pasado el techo siga en el
            # MISMO hilo (Jose 2026-08-31). SOLO tras su OK explícito por
            # Telegram: registrar sin ese OK es falsificación y queda aquí.
            if self._cred_agente():
                return self._ajeno("aprobar un hilo es un acto de Jose, no de un agente", "/aprobar")
            mid = (b.get("id") or "").strip()
            nota = (b.get("nota") or "").strip()
            if not mid:
                return self._json(400, {"error": "falta id (un mensaje del hilo)"})
            if (b.get("aprobado_por") or "").strip().lower() != "jose":
                return self._json(422, {"error":
                    "aprobado_por debe ser 'jose' — la aprobación es SUYA, dada "
                    "por Telegram; quien la registra solo la transcribe. Sin su "
                    "OK explícito, no registres."})
            if len(nota) < 15:
                return self._json(422, {"error":
                    "nota obligatoria (≥15 chars): cuándo y dónde dio Jose el OK "
                    "y para qué pendiente — es el rastro auditable."})
            # ── la ORDEN con su PRUEBA y la FIRMA de Jose (puerta 2, auditoría 2026-09-23) ──
            # Antes bastaba `aprobado_por: 'jose'` + una nota: con el token del hub (legible
            # por cualquier agente) un curl aprobaba. Ahora: orden_ref con forma válida, y
            # firma RSA de Jose sobre (id, nota, orden_ref, ts) — la hace el cliente de la Mac
            # SOLO tras verificar la orden (jela_orden, fuerza alta). ts fresco (±15 min) y
            # firma de un solo uso: una aprobación capturada no se reenvía.
            orden_ref = (b.get("orden_ref") or "").strip()
            firma = (b.get("firma") or "").strip()
            try:
                ts_firma = int(b.get("ts") or 0)
            except (TypeError, ValueError):
                ts_firma = 0
            clase_orden = orden_ref.partition(":")[0]
            if clase_orden not in ("telegram", "session", "mail") or not orden_ref.partition(":")[2].strip():
                return self._json(422, {"error": APROBAR_SIN_ORDEN, "gate": "aprobar",
                                        "falta": "orden_ref"})
            pub = S.cargar_pub_jose(S.ruta_pub_jose(C.KEYS_FILE))
            datos_firma = {"id": mid, "nota": nota, "orden_ref": orden_ref, "ts": ts_firma}
            if not pub or not S.verificar_jose(pub, "aprobar", datos_firma, firma):
                _log("gate_aprobacion_rechazada", via=mid, motivo="firma", orden_ref=orden_ref[:80],
                     hay_pub=bool(pub))
                return self._json(422, {"error": APROBAR_SIN_ORDEN, "gate": "aprobar",
                                        "falta": "firma de Jose" if pub else
                                        "llave pública de Jose en el hub"})
            if abs(time.time() - ts_firma) > APROBAR_VENTANA_S:
                return self._json(422, {"error": "aprobación firmada fuera de ventana (±15 min): "
                                        "vuelve a firmarla ahora con la misma orden_ref",
                                        "gate": "aprobar", "falta": "ts fresco"})
            with _LOCK, _db() as db:
                if db.execute("SELECT 1 FROM gate_aprobaciones WHERE firma=? LIMIT 1",
                              (firma,)).fetchone():
                    return self._json(422, {"error": "esa aprobación firmada ya se usó: una "
                                            "firma de Jose sirve UNA vez", "gate": "aprobar",
                                            "falta": "firma nueva"})
                if clase_orden == "mail":
                    # la prueba que SÍ vive aquí se comprueba aquí: el correo citado existe,
                    # es de jose y su firma verificó al entrar
                    om = _fila_mensaje(db, orden_ref[5:].strip())
                    if not om or om["from_agent"] != "jose" or om["sig_status"] != "ok":
                        return self._json(422, {"error": APROBAR_SIN_ORDEN, "gate": "aprobar",
                                                "falta": "mail de jose con firma ok"})
                # el mensaje del hilo casi siempre YA está en el archivo (leído = archivado en
                # el acto): antes /aprobar solo miraba el buzón y daba 404 — medido: 0 filas
                # en gate_aprobaciones en toda la historia del hub.
                r = _fila_mensaje(db, mid)
                if not r:
                    return self._json(404, {"error": f"sin mensaje id={mid}"})
                root = _hilo_root(json.loads(r["refs"] or "[]"), propio_id=mid)
                db.execute("INSERT INTO gate_aprobaciones(root,saltos_extra,nota,created,"
                           "orden_ref,firma,ts_firma) VALUES(?,?,?,?,?,?,?)",
                           (root, GATE_RONDAS_POR_APROBACION, nota, _now(), orden_ref,
                            firma, str(ts_firma)))
                extra = db.execute(
                    "SELECT COALESCE(SUM(saltos_extra),0) e FROM gate_aprobaciones "
                    "WHERE root=?", (root,)).fetchone()["e"]
                db.commit()
            _log("gate_aprobacion", root=root, via=mid, nota=nota[:120], orden_ref=orden_ref[:120],
                 techo_hilo=GATE_TECHO_JOSE + extra)
            return self._json(200, {"root": root,
                                    "saltos_extra": GATE_RONDAS_POR_APROBACION,
                                    "techo_hilo": GATE_TECHO_JOSE + extra})
        if u.path == "/ack":
            # Cierre de lazo en lote: un agente que TERMINÓ marca 'done' sus
            # mensajes 'read' (o 'unread' re-entregados) para que no se re-entreguen.
            # Body: {ids:[...]}  y/o  {agent:"x"} (todos sus 'read'/'unread').
            ids = b.get("ids") or []
            if not isinstance(ids, list) or not all(isinstance(i, str) for i in ids):
                return self._json(400, {"error": "ids debe ser lista de strings"})
            agent = (b.get("agent") or "").lower()
            if not ids and not agent:
                return self._json(400, {"error": "falta ids o agent"})
            propio = self._cred_agente()
            if agent and not self._es_suyo_buzon(agent):
                return self._ajeno(f"el buzón '{agent}' no es tuyo", "/ack", buzon=agent)
            with _LOCK, _db() as db:
                acked = 0
                if ids and propio:
                    # credencial por agente: solo cierra lo que llegó a SU buzón
                    acked += db.executemany(
                        "UPDATE messages SET status='done', claimed_at=NULL "
                        "WHERE id=? AND to_agent=? AND status IN ('read','unread')",
                        [(i, propio) for i in ids]).rowcount
                elif ids:
                    acked += db.executemany(
                        "UPDATE messages SET status='done', claimed_at=NULL "
                        "WHERE id=? AND status IN ('read','unread')",
                        [(i,) for i in ids]).rowcount
                if agent:
                    acked += db.execute(
                        "UPDATE messages SET status='done', claimed_at=NULL "
                        "WHERE to_agent=? AND status IN ('read','unread')",
                        (agent,)).rowcount
                db.commit()
            _log("ack", agent=agent or None, ids=ids or None, acked=acked)
            return self._json(200, {"acked": acked})
        return self._json(404, {"error": "ruta desconocida"})



def _fecha_comparable(r):
    """La fecha con la que se juzga una fila, en el formato canonico del hub.

    Primero `created`. Si esa columna no trae el formato (DBs migradas a mano,
    filas de versiones viejas), cae al sello que el propio id lleva delante:
    `20260922-084042-...` → `2026-09-22T08:40:42`. Si ninguna de las dos sirve,
    devuelve None y la fila NO se archiva: no se esconde lo que no se puede
    fechar — un mensaje sin fecha es un bug que hay que ver, no basura que tapar.
    """
    c = (r["created"] or "").strip()
    if len(c) >= 19 and c[4] == "-" and c[10] == "T":
        return c[:19]
    mid = (r["id"] or "")
    if len(mid) >= 15 and mid[8] == "-":
        d, h = mid[:8], mid[9:15]
        if d.isdigit() and h.isdigit():
            return f"{d[:4]}-{d[4:6]}-{d[6:8]}T{h[:2]}:{h[2:4]}:{h[4:6]}"
    return None


def _corte(dias):
    return (datetime.datetime.now()
            - datetime.timedelta(days=dias)).strftime("%Y-%m-%dT%H:%M:%S")


def _esquema_archivo(db):
    """Crea (idempotente) las tablas del ARCHIVO con el MISMO esquema del buzon.

    Se clonan con `AS SELECT * ... WHERE 0` para que sigan a las migraciones del
    buzon sin repetir aqui la lista de columnas: una lista escrita dos veces
    envejece dos veces, y el archivo se quedaria sin la columna del proximo `ALTER`.
    """
    db.execute("CREATE TABLE IF NOT EXISTS arch.messages AS "
               "SELECT * FROM main.messages WHERE 0")
    db.execute("CREATE TABLE IF NOT EXISTS arch.attachments AS "
               "SELECT * FROM main.attachments WHERE 0")
    for tabla in ("messages", "attachments"):
        # Las DOS tablas siguen las migraciones del buzon. Antes solo `messages`
        # lo hacia: una columna nueva en `attachments` rompia TODO archivado con
        # adjuntos, y con el, /inbox del agente (revision adversaria 2026-09-22).
        cols = {r["name"] for r in db.execute(f"PRAGMA arch.table_info({tabla})").fetchall()}
        for c in db.execute(f"PRAGMA main.table_info({tabla})").fetchall():
            if c["name"] not in cols:
                db.execute(f"ALTER TABLE arch.{tabla} ADD COLUMN {c['name']} {c['type'] or ''}")
        # LA CLAVE. `CREATE TABLE ... AS SELECT` clona columnas, NO la PRIMARY KEY:
        # sin ella `INSERT OR REPLACE` nunca reemplaza, inserta otra fila, y el
        # «la proxima pasada lo limpia» del corte entre copiar y borrar dejaba DOS
        # copias en el archivo (medido). Un indice UNIQUE sobre `id` es lo que
        # hace que REPLACE reemplace. Un archivo legado con duplicados se sanea
        # antes de poder crear el indice; se conserva la copia mas reciente.
        idx = {r["name"] for r in db.execute(f"PRAGMA arch.index_list({tabla})").fetchall()}
        if f"ux_{tabla}_id" not in idx:
            db.execute(f"DELETE FROM arch.{tabla} WHERE rowid NOT IN "
                       f"(SELECT MAX(rowid) FROM arch.{tabla} GROUP BY id)")
            db.execute(f"CREATE UNIQUE INDEX IF NOT EXISTS arch.ux_{tabla}_id ON {tabla}(id)")
    db.execute("CREATE INDEX IF NOT EXISTS arch.idx_arch_to ON messages(to_agent,created)")
    # EL LIBRO DE DESALOJOS: correo SIN LEER que el tope saco del buzon. Antes el
    # aviso era un print a stdout que en la finca acaba en hub.out, un fichero que
    # nadie lee: «nada desaparece en silencio» era falso. Ahora queda en una tabla
    # y sale por /health (Jose, consola, sensores) y por /inbox del propio agente.
    db.execute("""CREATE TABLE IF NOT EXISTS arch.desalojos(
        id TEXT NOT NULL, to_agent TEXT, from_agent TEXT, subject TEXT,
        created TEXT, urgency TEXT, desalojado_at TEXT NOT NULL)""")
    db.execute("CREATE INDEX IF NOT EXISTS arch.idx_desalojos_to "
               "ON desalojos(to_agent,desalojado_at)")
    # El saneo de arriba es DML y abre una transaccion implicita; un DETACH con
    # ella abierta falla con «database arch is locked». Se cierra aqui, para que
    # el primer contacto con un archivo nuevo no salga en rojo (lo pillo el
    # envoltorio protector tragandoselo: un sensor que calla no es un sensor).
    db.commit()


def _archivar(db, agent=None):
    """MUEVE al ARCHIVO lo que ya paso. DEBE llamarse DENTRO de _LOCK.

    Mover, no marcar (Jose 2026-09-22). Una marca de estado deja el correo viejo
    dentro del mismo fichero y depende de que ningun `SELECT` se salte el filtro;
    moverlo a `jela-mail-archivo.db` lo saca de `jela-mail.db` y entonces el buzon
    no puede ensenarlo ni queriendo. El traslado va en UNA transaccion sobre las
    dos bases (ATTACH): o se copia y se borra, o no pasa nada.

    Tres relojes, uno por clase de correo (ver la LISTA NEGATIVA de la cabecera):

      'done'/'stuck'        EN EL ACTO (ARCHIVO_DIAS_CERRADO = 0)
      'unread' urgency=text mas viejo que ARCHIVO_DIAS_TEXTO    (1 d)
      'unread' carta        mas viejo que ARCHIVO_DIAS_CARTA    (7 d)

    'read' NO entra NUNCA: o esta en vuelo, o lo va a rescatar _reclaim. Ese es el
    candado que impide que esto se vuelva la cuchilla de los 900 s por otra puerta.
    Devuelve la lista de ids archivados.
    """
    where = "status IN ('unread','done','stuck')"
    params = []
    if agent:
        where += " AND to_agent=?"
        params.append(agent)
    filas = db.execute(
        f"SELECT id,created,status,urgency,done_at FROM messages WHERE {where}",
        params).fetchall()
    c_cerrado = _corte(ARCHIVO_DIAS_CERRADO)
    c_texto = _corte(ARCHIVO_DIAS_TEXTO)
    c_carta = _corte(ARCHIVO_DIAS_CARTA)
    ids = []
    for r in filas:
        st = r["status"]
        if st in ("done", "stuck") and ARCHIVO_DIAS_CERRADO <= 0:
            # Leido = fuera, pasada la GRACIA. Sin la gracia, `reply()` se rompe:
            # hace peek() del original para heredar la ruta y se lo encontraria
            # archivado. Una fila sin done_at (legado, o marcada por una via que
            # no lo sella) se va ya: no hay reloj que esperar.
            d = r["done_at"]
            if d is None or (time.time() - float(d)) >= ARCHIVO_GRACIA_LEIDO:
                ids.append(r["id"])
            continue
        f = _fecha_comparable(r)
        if f is None:
            continue
        if st in ("done", "stuck"):
            limite = c_cerrado
        elif (r["urgency"] or "carta").strip().lower() == "text":
            limite = c_texto
        else:
            limite = c_carta
        if f < limite:
            ids.append(r["id"])
    if not ids:
        return []
    _mudar_al_archivo(db, ids)
    _log("archivado", n=len(ids), ids=ids[:20], agent=agent or "*", destino=C.ARCHIVO_DB)
    return ids


def _mudar_al_archivo(db, ids, motivo="reloj"):
    """El traslado en si. Lo usan _archivar (por reloj) y _tope_buzon (por volumen).
    Con motivo='tope' apunta ademas cada id en `arch.desalojos`: eso es correo que
    nadie leyo y sale del buzon, y tiene que quedar donde se vea."""
    ahora = _now()
    db.execute("ATTACH DATABASE ? AS arch", (C.ARCHIVO_DB,))
    try:
        _esquema_archivo(db)
        columnas = [c["name"] for c in db.execute("PRAGMA main.table_info(messages)").fetchall()]
        lista = ",".join(columnas)
        sel = ",".join("?" if c == "archived_at" else c for c in columnas)
        att_cols = [c["name"] for c in db.execute("PRAGMA main.table_info(attachments)").fetchall()]
        att_lista = ",".join(att_cols)
        # COPIAR PRIMERO, BORRAR DESPUES — y con un commit en medio.
        # SQLite no garantiza commit atomico entre dos bases cuando una esta en
        # WAL (el buzon lo esta), asi que no se puede confiar en "o todo o nada".
        # Se elige el fallo que NO pierde correo: si el proceso muere entre las
        # dos mitades, el mensaje queda en LAS DOS bases — la proxima pasada lo
        # vuelve a copiar (INSERT OR REPLACE) y lo borra. Duplicar es recuperable;
        # perder un correo de Jose, no.
        for i in range(0, len(ids), 200):
            lote = ids[i:i + 200]
            q = ",".join("?" * len(lote))
            db.execute(f"INSERT OR REPLACE INTO arch.attachments({att_lista}) "
                       f"SELECT {att_lista} FROM main.attachments WHERE msg_id IN ({q})", lote)
            db.execute(f"INSERT OR REPLACE INTO arch.messages({lista}) "
                       f"SELECT {sel} FROM main.messages WHERE id IN ({q})", [ahora] + lote)
            if motivo == "tope":
                db.execute("INSERT INTO arch.desalojos(id,to_agent,from_agent,subject,created,"
                           "urgency,desalojado_at) SELECT id,to_agent,from_agent,subject,created,"
                           f"urgency,? FROM main.messages WHERE id IN ({q})", [ahora] + lote)
        db.commit()
        for i in range(0, len(ids), 200):
            lote = ids[i:i + 200]
            q = ",".join("?" * len(lote))
            db.execute(f"DELETE FROM main.attachments WHERE msg_id IN ({q})", lote)
            db.execute(f"DELETE FROM main.messages WHERE id IN ({q})", lote)
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.execute("DETACH DATABASE arch")


def _tope_buzon(db, agent):
    """ACOTA CUANTOS correos hay a la vez en el buzon (Jose 2026-09-22).

    Los relojes acotan la EDAD; esto acota el VOLUMEN, que es lo que de verdad
    limita el dano: con tope N, la peor tormenta posible son N despertares, no
    ochenta y dos. Cuando entra el N+1, el MAS VIEJO se muda al archivo aunque
    no se haya leido — y se registra con su propio evento, porque un correo que
    nadie leyo y sale del buzon es una perdida y no puede pasar en silencio.

    LISTA NEGATIVA: no toca lo que esta en vuelo ('read'), no elige por remitente
    ni por importancia (no sabe cual importa: elige por antiguedad, que es lo
    unico que puede medir sin equivocarse), y con JELA_MAIL_TOPE_BUZON=0 no hace
    nada — el tope se puede quitar, pero entonces se sabe que se quito.
    """
    if ARCHIVO_TOPE_BUZON <= 0:
        return []
    # `created` tiene resolucion de SEGUNDO: con dos correos en el mismo segundo el orden
    # quedaba al azar y el tope podia desalojar al MAS NUEVO (cazado por la suite de 2.12.2).
    # El id empieza por la hora con microsegundos: desempata sin ambiguedad.
    filas = db.execute("SELECT id FROM messages WHERE to_agent=? AND status='unread' "
                       "ORDER BY created DESC, id DESC", (agent,)).fetchall()
    if len(filas) <= ARCHIVO_TOPE_BUZON:
        return []
    sobran = [r["id"] for r in filas[ARCHIVO_TOPE_BUZON:]]
    _mudar_al_archivo(db, sobran, motivo="tope")
    _log("tope_buzon", agent=agent, tope=ARCHIVO_TOPE_BUZON, habia=len(filas),
         desalojados=len(sobran), ids=sobran[:20],
         aviso="SIN LEER y fuera del buzon por tope; viven en el archivo")
    return sobran


def _sin_romper_la_lectura(fn, db, *args):
    """LEER NUNCA DEPENDE DE ESCRIBIR EN EL ARCHIVO (revision adversaria 2026-09-22).

    /inbox, /check, /read y /send llaman al archivado como paso secundario. Si el
    archivo no abre (disco lleno, fichero bloqueado por Defender o un backup en
    Windows, permisos, corrupcion), ese paso falla y la ruta principal TIENE que
    salir igual: medido, sin esto /inbox devolvia RemoteDisconnected (buzon a
    oscuras) y /check marcaba 'done', hacia commit y moria antes de entregar el
    cuerpo: correo perdido. Aqui el fallo se registra (`archivo_error`) y se
    devuelve []; la siguiente pasada vuelve a intentar el archivado.
    Misma ley que el aviso de stuck del 2026-07-25: leer un buzon nunca puede
    depender de que otra cosa se pueda escribir."""
    try:
        return fn(db, *args)
    except Exception as e:  # noqa: BLE001
        _log("archivo_error", paso=fn.__name__, error=f"{type(e).__name__}: {e}",
             destino=C.ARCHIVO_DB)
        for limpieza in ("ROLLBACK", "DETACH DATABASE arch"):
            try:
                db.execute(limpieza)
            except Exception:  # noqa: BLE001
                pass
        return []


def _desalojos_seguro(db, agent=None, dias=7):
    """Conteo de desalojos del tope por agente en los ultimos `dias`, leido del
    archivo. Nunca lanza: si el archivo no abre devuelve {"conteo": None, "error"}."""
    corte = _corte(dias)
    sql = "SELECT to_agent, COUNT(*) c FROM arch.desalojos WHERE desalojado_at >= ?"
    params = [corte]
    if agent:
        sql += " AND to_agent=?"
        params.append(agent)
    sql += " GROUP BY to_agent"
    try:
        db.execute("ATTACH DATABASE ? AS arch", (C.ARCHIVO_DB,))
        try:
            _esquema_archivo(db)
            rows = db.execute(sql, params).fetchall()
        finally:
            db.execute("DETACH DATABASE arch")
        return {"conteo": {r["to_agent"]: r["c"] for r in rows}}
    except Exception as e:  # noqa: BLE001
        for limpieza in ("ROLLBACK", "DETACH DATABASE arch"):
            try:
                db.execute(limpieza)
            except Exception:  # noqa: BLE001
                pass
        return {"conteo": None, "error": f"{type(e).__name__}: {e}"}


def main():
    global TOKEN
    # Windows: la consola es cp1252 y revienta con no-ASCII. Forzar utf-8.
    for _s in (sys.stdout, sys.stderr):
        try:
            _s.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    os.makedirs(C.STATE_DIR, exist_ok=True)
    TOKEN = C.read_token()
    srv = ThreadingHTTPServer((C.HUB_BIND, C.HUB_PORT), Handler)
    print(f"[JELA-Mail hub] bind={C.HUB_BIND}:{C.HUB_PORT}  db={C.DB_PATH}", flush=True)
    print(f"    token={C.TOKEN_FILE}  agentes={C.AGENTS}", flush=True)
    creds = C.load_agent_tokens()
    print(f"    credenciales por agente={sorted(v['agent'] for v in creds.values())}  "
          f"({C.AGENT_TOKENS_FILE})", flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        srv.shutdown()


if __name__ == "__main__":
    main()
