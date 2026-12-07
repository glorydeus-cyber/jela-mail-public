#!/usr/bin/env python3
"""
jela_orden — LA ORDEN DE JOSE VIAJA CON SU PRUEBA (módulo único de verificación).

Jose (2026-09-24, madrugada): «tenemos que poner el orden que yo di; el jela-mail tiene eso
o lo tenía, que copiaba mi orden con el id de cuando lo mandé, o al menos Gilgamesh lo tiene
en su MCP; podemos copiar ese patrón de verificación».

El patrón viene de Gilgamesh (`immune/jela-gilgamesh/server.py`, GATE 8 / L10:
`_orden_ref_valida`, `_barrido_sesiones`, `_mail_valida`, `MENSAJE_GATE8`). Se COPIA aquí,
sin tocar Gilgamesh, y se le cierran los tres agujeros que se midieron en la auditoría
2026-09-23 (cluster b-puertas):
  • `session:<id>` solo miraba que la sesión EXISTIERA → cualquier agente citaba la suya.
    Aquí la sesión tiene que ser HUMANA: Claude Code de primer nivel con una línea tecleada
    por el humano (`origin.kind == "human"`), o Hermes con fuente humana (telegram con el
    user_id de Jose → alta; desktop/tui sin padre y con mensaje del usuario → media).
  • `telegram:<id>` se aceptaba sin mirar («no_verificable»). Aquí se busca la fila
    `role='user'` con ese `platform_message_id` en una sesión `source='telegram'` cuyo
    `user_id` está en TELEGRAM_ALLOWED_USERS de ~/.hermes/.env, dentro de `max_horas`.
    Un `role='user'` SIN platform_message_id NO cuenta: medido el 2026-09-24, Hermes guarda
    como `user` las entregas de cron, los avisos del sistema y los mensajes fuera de banda.
  • `mail:<id>` se fiaba del `sig_status` que dice el hub. Aquí la firma RSA de Jose se
    verifica EN LOCAL con su llave pública: un hub falso (o `JELA_MAIL_HUB_HOST` apuntado a
    otro sitio) no puede fabricar un «ok».

FUERZA: `alta` = prueba de que Jose habló (telegram con su uid, Claude Code humano, mail
firmado con su llave). `media` = una sesión interactiva sin padre (desktop/tui): un agente
puede abrirla con `--source desktop` (medido por el verificador de b-freno-agentes), así que
NO basta para lo que abre puertas (aprobar un hilo, firmar un permiso de nube).

UNA SOLA RAÍZ (por qué no hay variables de entorno por ruta): quien llama a este módulo
suele ser un agente, y un agente controla su entorno. Si la ruta de las pruebas se pudiera
mover sola, bastaría apuntarla a una state.db inventada. Por eso TODO (pruebas y llave
privada de Jose) cuelga de la misma raíz: el home REAL del usuario (pwd), o
`JELA_ORDEN_RAIZ` para las suites. Mover la raíz mueve también la llave: la prueba falsa
queda sin llave con que firmar.

LISTA NEGATIVA: no lee Telegram por red (lee lo que Hermes guardó); no decide qué se hace con
la orden (eso es del que llama); no prueba QUÉ dijo Jose, solo que habló en ese sitio y a esa
hora — por eso devuelve `extracto`, para que el rastro auditable lo diga; no protege contra
un proceso del mismo usuario que escriba directamente en state.db o en los .jsonl (medido
2026-09-24: ningún hook de las dos casas bloquea `sqlite3 … insert` en state.db) — ese
límite se declara, no se tapa.

Stdlib puro. Corre en la Mac (las pruebas viven allí). Python ≥ 3.8.
"""
import glob
import json
import os
import pwd
import re
import sqlite3
import subprocess
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone

MENSAJE_ORDEN = (
    "Falta la prueba de la orden de Jose (orden_ref), o la que diste no se sostiene. La orden "
    "de Jose viaja con su evidencia y este código la COMPRUEBA: (a) session:<id> — la sesión "
    "donde la dijo: si eres el agente que habla con Jose por Telegram, es TU sesión "
    "(session:$HERMES_SESSION_ID; vale si es de Telegram con su user_id y él escribió en las "
    "últimas 24 h), o una sesión de Claude Code de primer nivel donde él tecleó; (b) "
    "telegram:<id> — el platform_message_id de SU mensaje (el modelo no lo ve: Hermes lo quita "
    "del contexto; sirve si lo cita Jose o un humano); (c) "
    "mail:<id> — un correo from jose con la firma de SU llave. Una sesión de agente (jela-mail, "
    "cron, kanban, subagent, oneshot, api_server, acp) no es orden. No reintentes con otra ref "
    "inventada: pídele la orden a Jose por Telegram y cita el id de ESE mensaje.")

FUENTES_AGENTE = ("jela-mail", "cron", "kanban", "subagent", "oneshot", "api_server", "acp")
FUENTES_MEDIA = ("desktop", "tui")
_RE_UUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
_RE_HERMES = re.compile(r"^[0-9]{8}_[0-9]{6}_[0-9a-f]{4,16}$")
_RE_PMID = re.compile(r"^[0-9]{1,20}$")
_RE_MAIL = re.compile(r"^[0-9A-Za-z_.:-]{8,200}$")


# ── la raíz única ────────────────────────────────────────────────────────────
def raiz():
    """Home REAL del usuario (pwd, no $HOME), o JELA_ORDEN_RAIZ en las suites."""
    r = os.environ.get("JELA_ORDEN_RAIZ", "").strip()
    if r:
        return os.path.abspath(r)
    return pwd.getpwuid(os.getuid()).pw_dir


def rutas():
    base = raiz()
    hermes = os.path.join(base, ".hermes")
    estado = os.path.join(base, ".jela-state")
    return {
        "hermes": hermes,
        "env": os.path.join(hermes, ".env"),
        "claude_projects": os.path.join(base, ".claude", "projects"),
        "llave_jose": os.path.join(estado, "keys-jose.json"),
        "pub_jose": os.path.join(estado, "keys-jose.pub.json"),
        "uso_llave_jose": os.path.join(estado, "jela-mail", "uso-llave-jose.jsonl"),
        "hub_token": os.path.join(estado, "hub-token"),
    }


def ids_jose():
    """User ids de Telegram de Jose: SOLO la línea TELEGRAM_ALLOWED_USERS de ~/.hermes/.env
    raíz (no se lee ni se devuelve nada más de ese fichero, que tiene secretos)."""
    try:
        with open(rutas()["env"], encoding="utf-8") as fh:
            for linea in fh:
                if linea.startswith("TELEGRAM_ALLOWED_USERS="):
                    v = linea.split("=", 1)[1].strip().strip('"').strip("'")
                    return {x.strip() for x in v.split(",") if x.strip().isdigit()}
    except OSError:
        pass
    return set()


def _dbs_hermes():
    h = rutas()["hermes"]
    out = [os.path.join(h, "state.db")]
    out += sorted(glob.glob(os.path.join(h, "profiles", "*", "state.db")))
    # Un perfil con la marca `.fuera-del-cerebro` no se lee: este verificador devuelve
    # extractos de mensajes a quien pregunta. Las sesiones sensibles del Leo normal (pase a
    # Leo-Privado, Jose 2026-10-30) se saltan una por una en `_sesion_hermes`.
    out = [p for p in out
           if not os.path.exists(os.path.join(os.path.dirname(p), ".fuera-del-cerebro"))]
    return [p for p in out if os.path.isfile(p)]


def _conn_ro(path):
    return sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=2)


def _perfil(db):
    padre = os.path.basename(os.path.dirname(db))
    return "default" if padre == ".hermes" else padre


def _res(valida, clase, fuerza, detalle, extracto="", **kw):
    d = {"valida": bool(valida), "clase": clase, "fuerza": fuerza if valida else "",
         "detalle": detalle, "mensaje": "" if valida else MENSAJE_ORDEN,
         "extracto": (extracto or "")[:240]}
    d.update(kw)
    return d


# ── telegram:<platform_message_id> ──────────────────────────────────────────
def _telegram(pmid, max_horas, ahora):
    if not _RE_PMID.match(pmid):
        return _res(False, "telegram", "", f"telegram:<id> debe ser el número del mensaje, no '{pmid[:40]}'")
    ids = ids_jose()
    if not ids:
        return _res(False, "telegram", "", "no pude leer TELEGRAM_ALLOWED_USERS de ~/.hermes/.env: "
                    "sin los ids de Jose no se afirma nada")
    corte = ahora - max_horas * 3600
    vistas = []
    for db in _dbs_hermes():
        try:
            c = _conn_ro(db)
            try:
                filas = c.execute(
                    "SELECT m.session_id, m.timestamp, m.content, s.user_id FROM messages m "
                    "JOIN sessions s ON s.id = m.session_id WHERE m.platform_message_id = ? "
                    "AND m.role = 'user' AND s.source = 'telegram'", (pmid,)).fetchall()
            finally:
                c.close()
        except sqlite3.Error:
            continue
        for sid, ts, contenido, uid in filas:
            vistas.append((db, sid, ts, contenido, str(uid or "")))
    buenas = [v for v in vistas if v[4] in ids and (v[2] or 0) >= corte]
    if buenas:
        db, sid, ts, contenido, _ = max(buenas, key=lambda v: v[2] or 0)
        return _res(True, "telegram", "alta",
                    f"mensaje de Telegram {pmid} de Jose (sesión {sid}, perfil {_perfil(db)}, "
                    f"{datetime.fromtimestamp(ts).strftime('%Y-%m-%d %I:%M %p')})",
                    contenido or "", sesion=sid, perfil=_perfil(db), ts=ts)
    if any(v[4] in ids for v in vistas):
        return _res(False, "telegram", "", f"el mensaje {pmid} es de Jose pero tiene más de "
                    f"{max_horas:g} h: una orden vieja no se reutiliza")
    if vistas:
        return _res(False, "telegram", "", f"el mensaje {pmid} existe pero NO es de un user_id de Jose")
    return _res(False, "telegram", "", f"no hay mensaje de Telegram {pmid} de un usuario en "
                "ninguna state.db (global + perfiles)")


# ── session:<id> ─────────────────────────────────────────────────────────────
def _texto_humano(d):
    """Texto de una línea de Claude Code SOLO si la tecleó el humano."""
    if d.get("type") != "user" or d.get("isSidechain") or d.get("isMeta"):
        return None
    origen = d.get("origin")
    if not isinstance(origen, dict) or origen.get("kind") != "human":
        return None
    cont = (d.get("message") or {}).get("content")
    if isinstance(cont, str):
        return cont
    if isinstance(cont, list):
        if any(isinstance(x, dict) and x.get("type") == "tool_result" for x in cont):
            return None
        textos = [x.get("text", "") for x in cont if isinstance(x, dict) and x.get("type") == "text"]
        return "\n".join(textos) if textos else None
    return None


def _ts_iso(s):
    try:
        return datetime.fromisoformat(str(s).replace("Z", "+00:00")).timestamp()
    except (ValueError, TypeError):
        return None


def _sesion_claude(sid, max_horas, ahora):
    # SOLO primer nivel: <proyecto>/<uuid>.jsonl. Los subagentes viven en subcarpetas
    # (<uuid>/subagents/…) y NO son el humano: el glob no baja a ellas a propósito.
    candidatos = glob.glob(os.path.join(rutas()["claude_projects"], "*", sid + ".jsonl"))
    if not candidatos:
        return None
    corte = ahora - max_horas * 3600
    ultimo = None
    for f in candidatos:
        try:
            with open(f, encoding="utf-8", errors="replace") as fh:
                for linea in fh:
                    if '"user"' not in linea:
                        continue
                    try:
                        d = json.loads(linea)
                    except ValueError:
                        continue
                    t = _texto_humano(d)
                    ts = _ts_iso(d.get("timestamp"))
                    if t is None or ts is None:
                        continue
                    if ultimo is None or ts > ultimo[0]:
                        ultimo = (ts, t, f)
        except OSError:
            continue
    if ultimo is None:
        return _res(False, "session", "", f"la sesión Claude Code {sid} no tiene NINGÚN mensaje "
                    "tecleado por el humano (solo herramientas, avisos o subagentes)")
    if ultimo[0] < corte:
        return _res(False, "session", "", f"la sesión Claude Code {sid} es de Jose pero su último "
                    f"mensaje tiene más de {max_horas:g} h")
    return _res(True, "session", "alta", f"sesión Claude Code {sid} con mensaje de Jose "
                f"({datetime.fromtimestamp(ultimo[0]).strftime('%Y-%m-%d %I:%M %p')})",
                ultimo[1], casa="claude-code", ts=ultimo[0])


def _dirs_pase_privado():
    """Dónde buscar `pase_privado`: PRIMERO por la ruta del Corpus (relativa a este fichero:
    nerves/jela-mail/hub → heart/jela-heart/hooks), y de respaldo la de $HOME de siempre."""
    aqui = os.path.dirname(os.path.abspath(__file__))
    return [os.path.normpath(os.path.join(aqui, "..", "..", "..", "heart", "jela-heart", "hooks")),
            os.path.join(os.path.expanduser("~"), "Developer", "JELA-Corpus", "heart",
                         "jela-heart", "hooks")]


def _cargar_pase_privado():
    """(módulo, None) o (None, motivo). El motivo dice qué falta y dónde se buscó."""
    if "pase_privado" in sys.modules:
        return sys.modules["pase_privado"], None
    vistos, errores = [], []
    for d in _dirs_pase_privado():
        if d in vistos:
            continue
        vistos.append(d)
        if not os.path.isfile(os.path.join(d, "pase_privado.py")):
            continue
        if d not in sys.path:
            sys.path.insert(0, d)
        try:
            import pase_privado
            return pase_privado, None
        except Exception as e:  # noqa: BLE001
            errores.append(f"{d}: {type(e).__name__}: {e}")
    if errores:
        return None, "pase_privado existe pero no se pudo importar (" + "; ".join(errores) + ")"
    return None, "no se encontró pase_privado.py en " + " ni en ".join(vistos)


def _sesion_sensible(sid):
    """Sesión de un perfil con pase (Leo → «Leo-Privado», Lumina → «Finanzas-JELA», desde
    2026-11-08) que tocó su carpeta o corrió en local: no se extrae. Sin motor, lo es.
    Devuelve (sensible, motivo): `motivo` es None salvo que falle CERRADO por falta del motor,
    y entonces dice qué falta. En una máquina sin esos perfiles (la finca) no hay sesiones
    sensibles que cuidar."""
    # 2026-12-07: todos los perfiles vigilados (un 8.Privado compartido marca la sesión de cualquiera).
    perfiles = [p for p in ("leo", "lumina", "aurelius", "gilgamesh")
                if os.path.isfile(os.path.join(rutas()["hermes"], "profiles", p, "state.db"))]
    if os.path.isfile(os.path.join(rutas()["hermes"], "state.db")):
        perfiles.append("vulcanus")
    if not perfiles:
        return False, None
    pp, motivo = _cargar_pase_privado()
    if pp is None:
        return True, f"orden rechazada (falla cerrado): {motivo}"
    try:
        for p in perfiles:
            fuera = pp.fuera_de(p)
            if fuera is None:
                return True, ("orden rechazada (falla cerrado): pase_privado.fuera_de("
                              f"'{p}') no pudo decidir qué sesiones son sensibles")
            if sid in fuera:
                return True, None
    except Exception as e:  # noqa: BLE001
        return True, f"orden rechazada (falla cerrado): pase_privado falló: {type(e).__name__}: {e}"
    return False, None


def _sesion_hermes(sid, max_horas, ahora):
    corte = ahora - max_horas * 3600
    sensible, motivo = _sesion_sensible(sid)
    if sensible:
        return _res(False, "session", "", motivo) if motivo else None
    for db in _dbs_hermes():
        try:
            c = _conn_ro(db)
            try:
                s = c.execute("SELECT source, user_id, parent_session_id FROM sessions WHERE id = ?",
                              (sid,)).fetchone()
                if not s:
                    continue
                fuente, uid, padre = s[0] or "", str(s[1] or ""), s[2]
                if fuente == "telegram":
                    m = c.execute("SELECT timestamp, content FROM messages WHERE session_id = ? AND "
                                  "role = 'user' AND platform_message_id IS NOT NULL AND "
                                  "timestamp >= ? ORDER BY timestamp DESC LIMIT 1",
                                  (sid, corte)).fetchone()
                else:
                    m = c.execute("SELECT timestamp, content FROM messages WHERE session_id = ? AND "
                                  "role = 'user' AND timestamp >= ? ORDER BY timestamp DESC LIMIT 1",
                                  (sid, corte)).fetchone()
            finally:
                c.close()
        except sqlite3.Error:
            continue
        perfil = _perfil(db)
        if fuente in FUENTES_AGENTE:
            return _res(False, "session", "", f"la sesión {sid} (perfil {perfil}) es de fuente "
                        f"'{fuente}': la abrió un agente o un automático, no Jose")
        if fuente == "telegram":
            if uid not in ids_jose():
                return _res(False, "session", "", f"la sesión de Telegram {sid} no es de un user_id de Jose")
            if not m:
                return _res(False, "session", "", f"la sesión de Telegram {sid} no tiene un mensaje "
                            f"de Jose (con id de Telegram) en las últimas {max_horas:g} h")
            return _res(True, "session", "alta", f"sesión de Telegram {sid} de Jose (perfil {perfil})",
                        m[1] or "", casa="hermes", perfil=perfil, fuente=fuente, ts=m[0])
        if fuente in FUENTES_MEDIA:
            if padre:
                return _res(False, "session", "", f"la sesión {sid} ({fuente}) es hija de otra "
                            "(subagente o rotación): cita la raíz")
            if not m:
                return _res(False, "session", "", f"la sesión {sid} ({fuente}) no tiene mensaje "
                            f"del usuario en las últimas {max_horas:g} h")
            return _res(True, "session", "media", f"sesión {fuente} {sid} (perfil {perfil}) — "
                        "fuerza MEDIA: un agente también puede abrir una sesión así",
                        m[1] or "", casa="hermes", perfil=perfil, fuente=fuente, ts=m[0])
        return _res(False, "session", "", f"la sesión {sid} tiene fuente '{fuente}', que no está "
                    "reconocida como humana (telegram/desktop/tui)")
    return None


def _session(sid, max_horas, ahora):
    if _RE_UUID.match(sid):
        r = _sesion_claude(sid, max_horas, ahora)
    elif _RE_HERMES.match(sid):
        r = _sesion_hermes(sid, max_horas, ahora)
    else:
        return _res(False, "session", "", f"'{sid[:60]}' no es un id de sesión (uuid de Claude Code "
                    "o AAAAMMDD_HHMMSS_hex de Hermes)")
    return r or _res(False, "session", "", f"sesión {sid} no encontrada (Claude Code de primer "
                     "nivel ni ninguna state.db de Hermes)")


# ── mail:<id> ────────────────────────────────────────────────────────────────
def _mail(mid, max_horas, ahora):
    if not _RE_MAIL.match(mid):
        return _res(False, "mail", "", "id de correo con forma inválida")
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import jela_mail_config as C
    import jela_mail_sign as S
    try:
        with open(rutas()["hub_token"], encoding="utf-8") as fh:
            tok = fh.read().strip()
    except OSError:
        tok = ""
    if not tok:
        return _res(False, "mail", "", "sin token del hub no hay lectura: la ref mail se rechaza")
    req = urllib.request.Request(f"{C.BASE_URL}/message?id={urllib.request.quote(mid)}")
    req.add_header("X-JELA-Token", tok)
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            d = json.loads(r.read().decode("utf-8"))
    except (urllib.error.URLError, OSError, ValueError) as e:
        return _res(False, "mail", "", f"hub sin respuesta ({type(e).__name__}): no puedo verificar")
    if str(d.get("from_agent", "")).lower() != "jose":
        return _res(False, "mail", "", f"el correo {mid} es de '{d.get('from_agent')}', no de Jose")
    pub = S.cargar_pub_jose(rutas()["pub_jose"])
    if not pub:
        return _res(False, "mail", "", "no hay llave pública de Jose en esta máquina: no verifico")
    msg = {"from": d.get("from_agent"), "to": d.get("to_agent"), "type": d.get("mtype"),
           "subject": d.get("subject"), "body": d.get("body"),
           "att_digest": S.attach_digest(d.get("attachments") or []),
           "continuar": d.get("continuar") or ""}
    if not S.verificar_jose(pub, "mail", {"canonical": S.canonical(msg)}, d.get("sig") or ""):
        return _res(False, "mail", "", f"el correo {mid} dice ser de Jose pero su firma NO verifica "
                    "con la llave pública de Jose (verificado en local, no en el hub)")
    ts = _ts_iso(d.get("created"))
    if ts is not None and ts < ahora - max_horas * 3600:
        return _res(False, "mail", "", f"el correo {mid} de Jose tiene más de {max_horas:g} h")
    return _res(True, "mail", "alta", f"correo {mid} de Jose con su firma (verificada en local)",
                d.get("subject", ""), ts=ts)


def verificar_orden_ref(ref, max_horas=24, ahora=None):
    """{valida, clase, fuerza, detalle, mensaje, extracto} — determinista, sin LLM.

    Formas: `telegram:<platform_message_id>` · `session:<id>` · `mail:<id>`."""
    ref = str(ref or "").strip()
    ahora = time.time() if ahora is None else ahora
    try:
        max_horas = float(max_horas)
    except (TypeError, ValueError):
        max_horas = 24.0
    if not ref:
        return _res(False, "vacio", "", "sin orden_ref")
    clase, _, valor = ref.partition(":")
    valor = valor.strip()
    if clase == "telegram":
        return _telegram(valor, max_horas, ahora)
    if clase == "session":
        return _session(valor, max_horas, ahora)
    if clase == "mail":
        return _mail(valor, max_horas, ahora)
    return _res(False, "formato", "", f"formato de orden_ref no reconocido: '{ref[:60]}' — usa "
                "telegram:<id> | session:<id> | mail:<id>")


# ── ¿es Jose en su Terminal de verdad? ───────────────────────────────────────
# El TTY solo no basta (medido 2026-09-23/24): `( script -q /dev/null … & )`, el pty de
# python, expect, fork+setsid+pty y `ssh -tt localhost …` le dan un terminal a un agente.
# Lo que un agente NO tiene es una app de terminal humana como ancestro. Se camina la
# cadena de padres: se acepta si llega a Terminal.app sin pasar por nada prohibido; se
# rechaza si toca un intérprete/pty/multiplexor/ssh o si cuelga de launchd.
# EL NOMBRE NO SE CREE (medido 2026-09-24): `ps -o comm` muestra argv[0], y
# `exec -a /System/…/Terminal.app/Contents/MacOS/Terminal <lo que sea>` lo falsifica. Por
# eso la ruta de cada ancestro sale del KERNEL (`proc_pidpath` de libproc, vía ctypes), que
# da el ejecutable de verdad, y se exige la ruta EXACTA de Terminal.app bajo /System (SIP:
# nadie la reemplaza). iTerm2 NO se acepta: no está instalado (medido) y /Applications es
# escribible por el grupo admin — un agente podría plantar allí un «iTerm.app».
# LISTA NEGATIVA: no ve `osascript -e 'tell app "Terminal" to do script …'` (el comando
# corre de verdad en Terminal.app; lo frena el permiso de Automatización de macOS, que Jose
# tiene que conceder a mano); no acepta iTerm2 (ver arriba); no acepta sshd (un agente de esta Mac entra a localhost por
# ssh sin contraseña — medido); no acepta tmux/screen (su servidor cuelga de launchd).
TERMINAL_APP = "/System/Applications/Utilities/Terminal.app/Contents/MacOS/Terminal"
PROHIBIDOS = ("hermes", "script", "expect", "python", "Python", "node", "claude", "Claude",
              "tmux", "screen", "sshd", "sshd-session", "ssh", "osascript", "cron", "launchctl",
              "uv", "Hermes")


def ruta_real(pid):
    """Ejecutable de `pid` según el kernel (no argv[0]). '' si no se puede saber."""
    try:
        import ctypes
        lib = ctypes.CDLL("/usr/lib/libproc.dylib")
        buf = ctypes.create_string_buffer(4096)
        n = lib.proc_pidpath(int(pid), buf, 4096)
        return buf.value.decode("utf-8", "replace") if n > 0 else ""
    except (OSError, AttributeError, ValueError):
        return ""


def cadena_de_padres(pid=None, tabla=None):
    """[{pid, comm, ruta}] desde el padre de `pid` hasta launchd. `comm` es lo que dice `ps`
    (falsificable, solo para el rastro); `ruta` es la del kernel (la que decide).
    `tabla` = {pid: (ppid, ruta)} para las suites; si no, una foto de `ps` + proc_pidpath."""
    inyectada = tabla is not None
    if tabla is None:
        tabla = {}
        try:
            out = subprocess.run(["/bin/ps", "-axo", "pid=,ppid=,comm="], capture_output=True,
                                 text=True, timeout=5).stdout
        except (OSError, subprocess.SubprocessError):
            out = ""
        for linea in out.splitlines():
            partes = linea.strip().split(None, 2)
            if len(partes) == 3 and partes[0].isdigit() and partes[1].isdigit():
                tabla[int(partes[0])] = (int(partes[1]), partes[2])
    pid = os.getpid() if pid is None else pid
    cadena, vistos = [], set()
    actual = tabla.get(pid, (None, ""))[0]
    while actual and actual not in vistos:
        vistos.add(actual)
        ppid, comm = tabla.get(actual, (None, "?"))
        cadena.append({"pid": actual, "comm": comm,
                       "ruta": comm if inyectada else ruta_real(actual)})
        if actual == 1:
            break
        actual = ppid
    return cadena


def _nombre(comm):
    base = os.path.basename(str(comm or "")).lstrip("-")
    return base


def terminal_de_jose(tabla=None, pid=None, tty=None):
    """{ok, motivo, cadena}. `tty` y `tabla` se inyectan solo en las suites."""
    if tty is None:
        try:
            tty = sys.stdin.isatty() and sys.stdout.isatty()
        except (AttributeError, ValueError):
            tty = False
    cadena = cadena_de_padres(pid, tabla)
    if not tty:
        return {"ok": False, "motivo": "sin TTY en stdin y stdout", "cadena": cadena}
    for eslabon in cadena:
        ruta = str(eslabon.get("ruta") or "")
        n = _nombre(ruta)
        if ruta == TERMINAL_APP:
            return {"ok": True, "motivo": "la cadena llega a Terminal.app (ruta del kernel) sin "
                    "pasar por nada prohibido", "cadena": cadena}
        if not ruta:
            return {"ok": False, "motivo": f"no pude leer el ejecutable real del pid "
                    f"{eslabon['pid']}: sin saberlo no se afirma", "cadena": cadena}
        if any(n == p or n.startswith(p + "-") or n.startswith(p + ".") or
               (p in ("python", "Python") and n.startswith(p)) for p in PROHIBIDOS):
            return {"ok": False, "motivo": f"la cadena pasa por '{n}' (pid {eslabon['pid']}): "
                    "eso es un agente o un pty prestado, no la Terminal de Jose", "cadena": cadena}
        if eslabon["pid"] == 1:
            return {"ok": False, "motivo": "la cadena cuelga de launchd sin app de terminal: "
                    "proceso despegado (doble fork / setsid)", "cadena": cadena}
    return {"ok": False, "motivo": "la cadena no llega a Terminal.app", "cadena": cadena}


# ── ¿es Jose en Jela-Bot, con su contraseña o su huella? (Jose 2026-11-07) ──────────────
# Jose: «yo tengo que tener libertad de cambiar cuando yo quiera el modelo». Elegir un modelo
# en el selector de Jela-Bot es SU orden: Jela-Bot pide antes Touch ID o la contraseña de la
# Mac (LocalAuthentication, .deviceOwnerAuthentication) y solo entonces lanza el firmador.
# Aquí se comprueba lo que se puede comprobar desde fuera: que el PADRE INMEDIATO del firmador
# es el ejecutable real de Jela-Bot (ruta del kernel, no argv[0]) y que ese bundle pasa
# `codesign --verify` con el requisito designado anclado al certificado «JELA Firma Local».
# LISTA NEGATIVA: no prueba por sí sola que Jose tecleó (eso lo hace el diálogo dentro de
# Jela-Bot; un Jela-Bot recompilado sin el diálogo y firmado con el mismo certificado pasaría:
# la misma clase de confianza que la llave de Jose en disco); no vale para nada que no sea un
# permiso de nube con modelos con nombre (lo exige firmar_jose); no acepta un nieto (un shell o
# un python entre Jela-Bot y el firmador se rechaza).
JELABOT_APP_DIR = "/Applications/Jela-Bot.app"
JELABOT_APP = JELABOT_APP_DIR + "/Contents/MacOS/Jela-Bot"
JELABOT_REQUISITO = ('identifier "com.jela.jelabot" and '
                     'certificate root = H"787655be968731328e761cc10d5996c8e9b99a20"')


def jelabot_de_jose(tabla=None, pid=None, codesign_ok=None):
    """{ok, motivo, cadena}. `tabla` y `codesign_ok` se inyectan solo en las suites."""
    cadena = cadena_de_padres(pid, tabla)
    if not cadena:
        return {"ok": False, "motivo": "sin padre conocido", "cadena": cadena}
    padre = str(cadena[0].get("ruta") or "")
    if padre != JELABOT_APP:
        return {"ok": False, "motivo": f"el padre inmediato es '{padre or '?'}', no Jela-Bot "
                f"({JELABOT_APP})", "cadena": cadena}
    if codesign_ok is None:
        try:
            r = subprocess.run(["/usr/bin/codesign", "--verify", "--strict", "-R=" +
                                JELABOT_REQUISITO, JELABOT_APP_DIR],
                               capture_output=True, text=True, timeout=20)
            codesign_ok = r.returncode == 0
        except (OSError, subprocess.SubprocessError):
            codesign_ok = False
    if not codesign_ok:
        return {"ok": False, "motivo": "Jela-Bot no pasa codesign con el certificado de la casa",
                "cadena": cadena}
    return {"ok": True, "motivo": "lo lanzó Jela-Bot (ruta del kernel + codesign) tras pedir "
            "la contraseña o la huella de Jose", "cadena": cadena}


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser(description="verifica una orden_ref de Jose (solo lectura)")
    ap.add_argument("ref")
    ap.add_argument("--max-horas", type=float, default=24)
    a = ap.parse_args()
    r = verificar_orden_ref(a.ref, a.max_horas)
    print(json.dumps(r, ensure_ascii=False, indent=2))
    sys.exit(0 if r["valida"] else 1)
