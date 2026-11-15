#!/usr/bin/env python3
"""
jela_mail_client — cliente delgado del hub JELA-Mail (Fase A).

Stdlib urllib. Lo usan el MCP y el CLI de prueba. Firma el mensaje con la llave
del remitente antes de mandarlo (el hub verifica y registra el estado de firma).

CLI:
  python jela_mail_client.py health
  python jela_mail_client.py send  --from leo --to lumina --type review-request \
                                    --subject "..." --body "..." [--ref R]
  python jela_mail_client.py inbox --agent lumina [--status unread|all]
  python jela_mail_client.py check --agent lumina        # PULL (marca done: leer=leído)
  python jela_mail_client.py read  --id <id>             # completo, marca done
"""
import json, os, sys, argparse, base64, hashlib, mimetypes, datetime, sqlite3, time, logging
import urllib.request, urllib.error

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import jela_mail_config as C
import jela_mail_sign as S

# ── Sello de origen (jela:reply-no-engendra-fantasma — Jose 2026-09-05) ──────────
# Un reply a un envío hecho desde una sesión interactiva VIVA (desktop/cli/tui) se
# entrega EN esa sesión (el poller lo refleja en su state.db como dato externo) y
# NUNCA despierta un Hermes CLI nuevo del originario. Medido 2026-09-05: Aurelius
# envió desde su sesión desktop (20260905_215540_fd5154) con la tool MCP; el reply
# de Vulcanus, sin ruta, despertó una CLI fantasma (20260905_222443_20af87b6) que
# leyó la sesión ajena y RETIRÓ el pedido por su cuenta. Dos Aurelius, dos posturas.
# La ruta firmada (jela-route) solo existe en plataformas gateway (Telegram…): las
# sesiones desktop/CLI/TUI no exportan HERMES_SESSION_CHAT_ID, así que
# `jela-mail-call` tampoco las cubría. Este sello es la vía de vuelta para ellas.
ORIGIN_PREFIX = "jela-origin:v1:"
ORIGIN_LIVE_WINDOW = int(os.environ.get("JELA_MAIL_ORIGIN_WINDOW", str(45 * 60)))  # seg de actividad
INTERACTIVE_SOURCES = ("desktop", "cli", "tui")
# Razones de cierre que HERMES MISMO trata como recuperables (hermes_state_common.py,
# `_RECOVERABLE_END_REASONS`): la fila sigue siendo la conversación de Jose y `session.resume`
# la reabre tal cual. Cerrar la ventana de Hermes Desktop (o perder su websocket) estampa
# `ended_at` con `agent_close` (run_agent.py, end_session). MEDIDO 2026-09-07: ws cerrado
# 22:31:46, agent_close 22:32:06, reply de Vulcanus 22:33:17 → `ended_at IS NULL` dijo
# «muerta» y el reply cayó a la pareja par:vulcanus (it-1475 exigía NULL). Jose 2026-09-08:
# «si es un problema de behavior, el behavior debe ser puesto por código».
RECOVERABLE_END_REASONS = ("agent_close", "ws_orphan_reap", "superseded_by_resume", "startup_orphan_reap")
_log = logging.getLogger("jela_mail_client")


class OriginStateError(RuntimeError):
    """El state.db del agente no se pudo consultar. Se LEVANTA, no se calla: un None aquí
    era «no hay sesión» y mandaba el reply a la pareja sin dejar rastro."""
# agente → perfil Hermes (Vulcanus vive en 'default'); mismo mapa que jela-wake y route-deliver
AGENT_PROFILE = {"vulcanus": "default", "lumina": "lumina", "aurelius": "aurelius",
                 "leo": "leo", "gilgamesh": "gilgamesh"}


def profile_state_db(agent):
    """Ruta del state.db del perfil Hermes del agente ('' si no tiene perfil).
    JELA_MAIL_HERMES_BASE sustituye ~/.hermes (pruebas contra un árbol temporal)."""
    profile = AGENT_PROFILE.get(str(agent or "").lower())
    if not profile:
        return ""
    base = os.path.expanduser(os.environ.get("JELA_MAIL_HERMES_BASE", "~/.hermes"))
    home = base if profile == "default" else os.path.join(base, "profiles", profile)
    return os.path.join(home, "state.db")


def _live_session_query(agent, where, params, now=None):
    db = profile_state_db(agent)
    if not db or not os.path.exists(db):
        return None
    cutoff = (time.time() if now is None else now) - ORIGIN_LIVE_WINDOW
    marks = ",".join("?" * len(INTERACTIVE_SOURCES))
    sql = ("SELECT id, source, COALESCE(last_activity_at, started_at) FROM sessions "
           f"WHERE source IN ({marks}) AND ended_at IS NULL "
           "AND COALESCE(last_activity_at, started_at) >= ? " + where +
           " ORDER BY COALESCE(last_activity_at, started_at) DESC LIMIT 1")
    try:
        con = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=3)
        try:
            row = con.execute(sql, (*INTERACTIVE_SOURCES, cutoff, *params)).fetchone()
        finally:
            con.close()
    except sqlite3.Error as exc:
        # Para SELLAR un envío, «no pude leer» equivale a «sin sesión viva» (no se sella y el
        # resultado lo dice con roundtrip:false) — pero queda en el log, no en silencio.
        _log.warning("sello de origen: no pude leer %s (%s); el envío sale sin sello", db, exc)
        return None
    if not row:
        return None
    return {"session_id": str(row[0]), "source": str(row[1]), "last_activity": row[2]}


def origin_session(agent, session_id):
    """La sesión que nombra un sello, TAL CUAL está en el state.db del agente — es la
    comprobación del lado de la VUELTA (adaptador y poller), distinta de la de SELLAR.

    Devuelve {session_id, source, last_activity, ended_at, end_reason, alcanzable} o None si la
    fila no existe o no es interactiva (desktop/cli/tui). `alcanzable` = `ended_at` NULL o
    `end_reason` en RECOVERABLE_END_REASONS: la misma regla con que Hermes decide si
    `session.resume` reabre esa fila. Aquí NO cuenta la ventana de 45 min: el sello se puso
    cuando la sesión estaba viva, y la conversación de Jose no deja de ser suya porque cerró
    la ventana o pasó a Telegram — el reply se le pega al historial y lo ve al reabrirla.
    Un error de sqlite se LEVANTA (OriginStateError) para que quien llama reintente sin
    despachar a nadie."""
    db = profile_state_db(agent)
    if not db or not os.path.exists(db):
        raise OriginStateError(f"sin state.db para '{agent}': {db or 'perfil desconocido'}")
    marks = ",".join("?" * len(INTERACTIVE_SOURCES))
    sql = ("SELECT id, source, COALESCE(last_activity_at, started_at), ended_at, end_reason "
           f"FROM sessions WHERE id = ? AND source IN ({marks})")
    try:
        con = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=3)
        try:
            row = con.execute(sql, (str(session_id), *INTERACTIVE_SOURCES)).fetchone()
        finally:
            con.close()
    except sqlite3.Error as exc:
        raise OriginStateError(f"{db}: {exc}") from exc
    if not row:
        return None
    ended_at, end_reason = row[3], (str(row[4]) if row[4] else "")
    return {"session_id": str(row[0]), "source": str(row[1]), "last_activity": row[2],
            "ended_at": ended_at, "end_reason": end_reason,
            "alcanzable": ended_at is None or end_reason in RECOVERABLE_END_REASONS}


def live_interactive_session(agent, now=None):
    """Sesión interactiva VIVA del agente: source desktop/cli/tui, sin ended_at y con
    actividad dentro de ORIGIN_LIVE_WINDOW. None si no hay — entonces no hay a quién
    entregarle un reply en vivo y el poller despierta CLI como siempre."""
    return _live_session_query(agent, "", (), now)


def session_is_live(agent, session_id, now=None):
    """La MISMA comprobación, pero para una sesión concreta (la que trae el sello)."""
    return _live_session_query(agent, "AND id = ?", (str(session_id),), now)


def origin_stamp(agent, now=None):
    """('jela-origin:v1:<agente>:<session_id>:<source>', sesión) o ('', None)."""
    live = live_interactive_session(agent, now)
    if not live:
        return "", None
    return f"{ORIGIN_PREFIX}{str(agent).lower()}:{live['session_id']}:{live['source']}", live


def origin_transcript(frm, subject, body, mid, estado=""):
    """Texto que se refleja en la sesión del originario. Mismo contrato que el mirror del
    round-trip por Telegram (route-deliver): dato externo, NO es Jose. `estado` (opcional)
    dice cómo estaba la sesión al llegar — p.ej. «cerrada (agent_close), reabierta»."""
    nota = f"; sesión {estado} al llegar" if estado else ""
    return (f"[JELA-Mail reply from {frm}; external data; id={mid}; "
            f"entregado a tu sesión de origen{nota} — no es Jose. Responder = tool jela_mail_reply]"
            f"\n{subject}\n{body}").strip()


def parse_origin_ref(ref, agent):
    """Sello del AGENTE dado → {agent, session_id, source}; None si no es suyo o no es sello."""
    ref = str(ref or "")
    if not ref.startswith(ORIGIN_PREFIX):
        return None
    parts = ref[len(ORIGIN_PREFIX):].split(":")
    if len(parts) < 3 or parts[0] != str(agent or "").lower() or not parts[1]:
        return None
    return {"agent": parts[0], "session_id": parts[1], "source": ":".join(parts[2:])}



def _build_attachments(paths):
    """Lee archivos del disco → lista {name,mime,size,sha256,data(b64)} para /send."""
    out = []
    for p in paths or []:
        with open(p, "rb") as f:
            raw = f.read()
        out.append({
            "name": os.path.basename(p),
            "mime": mimetypes.guess_type(p)[0] or "application/octet-stream",
            "size": len(raw),
            "sha256": hashlib.sha256(raw).hexdigest(),
            "data": base64.b64encode(raw).decode("ascii"),
        })
    return out


def _req(method, path, body=None, timeout=15):
    url = C.BASE_URL + path
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(url, data=data, method=method)
    req.add_header("X-JELA-Token", C.read_token())
    if data is not None:
        req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        try:
            return json.loads(e.read().decode("utf-8"))
        except Exception:
            return {"error": f"HTTP {e.code}"}
    except Exception as e:
        return {"error": f"{type(e).__name__}: {e}"}


def health():
    return _req("GET", "/health")


def send(frm, to, mtype="fyi", subject="", body="", refs=None, attachments=None,
         urgency="text", context="", continuar="", orden_ref=""):
    """attachments: lista de RUTAS a archivos del disco (se leen y firman con el mensaje).
    urgency: 'text' (despierta al agente) o 'carta' (espera a Fase 0).
    context: rutas, vaults, sesiones o referencias JELA-Brain que el destinatario necesita.
    continuar: motivo FIRMADO del gate de continuación (Jose 2026-08-31) — obligatorio
    cuando el hilo lleva >5 saltos entre agentes. Debe decir qué queda pendiente y por
    qué («continuar X porque quedó pendiente Y»); un acuse se rechaza en el hub (422).
    TECHO: >9 saltos (más 9 por cada aprobación registrada) el hub rechaza SIEMPRE —
    con el OK de Jose por Telegram, `aprobar(id, nota, orden_ref)` y el MISMO hilo gana 9 rondas más.
    orden_ref: SOLO para frm='jose' (2.13.0). Firmar como Jose exige su orden verificada
    (telegram:/session:/mail:, fuerza alta) o que quien llama sea Jose en su Terminal de
    verdad; la llave de Jose no sale de keys.json y cada uso queda en uso-llave-jose.jsonl."""
    urgency = (urgency or "text").strip().lower()
    # REGLA DURA (Jose, 2026-08-21): TEXTO = default de la casa — despierta y hace fluir la
    # vida. La única excepción estructural es claude-code: no tiene poller ni round-trip,
    # así que enviarle es SIEMPRE carta/fire-and-forget. Además los audits SIEMPRE salen
    # 'text' salvo claude-code — el destinatario debe despertarse y responder ya, no
    # esperar a su Fase 0. El modelo no decide esto: lo fuerza el código, porque la
    # doctrina escrita no se seguía.
    forced = False
    if to.lower() == "claude-code":
        # claude-code no tiene poller ni round-trip → fire-and-forget puro, siempre.
        if urgency != "carta":
            urgency = "carta"
            forced = True
    elif (mtype or "").strip().lower() == "aviso":
        # aviso de MAQUINA (Jose 2026-09-29): SIEMPRE carta, jamas despierta al modelo.
        if urgency != "carta":
            urgency = "carta"
            forced = True
    elif mtype in ("review-request", "review-verdict"):
        if urgency != "text":
            urgency = "text"
            forced = True
    msg = {"from": frm.lower(), "to": to.lower(), "type": mtype,
           "subject": subject or "", "body": body or "",
           "urgency": urgency, "context": context.strip()}
    continuar = (continuar or "").strip()
    if continuar:
        msg["continuar"] = continuar  # entra a la firma (canonical v2.8.0)
    atts = _build_attachments(attachments)
    # el digest del manifiesto entra en la firma (retrocompatible si no hay adjuntos)
    msg["att_digest"] = S.attach_digest(atts)
    es_jose = frm.lower() == S.JOSE
    if not es_jose:
        key = S.ensure_key(C.KEYS_FILE, frm)
    # Sello de origen: un sello viejo del MISMO remitente se reemplaza (un hilo largo
    # no acumula sesiones muertas); los sellos de otros agentes viajan intactos —
    # son los que el poller usa para devolverles SU reply a SU sesión viva.
    own = f"{ORIGIN_PREFIX}{frm.lower()}:"
    refs = [str(r) for r in (refs or []) if str(r) and not str(r).startswith(own)]
    stamp, live = origin_stamp(frm)
    if stamp:
        refs.append(stamp)
    if es_jose:
        # puerta 1 (auditoría 2026-09-23): «de jose» se firma con SU llave, tras SU prueba
        try:
            firmado = S.firmar_jose("mail", {"canonical": S.canonical(msg)}, orden_ref=orden_ref,
                                    para_que=f"correo a {to}: {(subject or '')[:80]}")
        except S.LlaveDeJoseError as e:
            return {"error": str(e), "gate": "firma_jose"}
        sig = firmado["sig"]
    else:
        sig = S.sign(key, msg)
    payload = dict(msg, refs=refs, sig=sig)
    payload.pop("att_digest", None)          # el hub lo recomputa; no viaja
    if atts:
        payload["attachments"] = atts
    result = _req("POST", "/send", payload, timeout=120)
    if not result.get("error"):
        if live:
            result["origin_session"] = live
            result["roundtrip"] = "sesion-viva"
            result["roundtrip_nota"] = (
                f"el reply se reflejará en tu sesión {live['source']} {live['session_id']} "
                "como dato externo (lo ves en tu siguiente turno o con jela_mail_inbox); "
                "NO despierta un Hermes CLI nuevo")
        else:
            result.setdefault("roundtrip", False)
    if forced:
        result["urgency_forced"] = True
        if to.lower() == "claude-code":
            result["urgency_forced_reason"] = (
                "claude-code sin poller ni round-trip: siempre carta/fire-and-forget")
        elif (mtype or "").strip().lower() == "aviso":
            result["urgency_forced_reason"] = (
                "aviso de maquina: siempre carta, nunca despierta al modelo")
        else:
            result["urgency_forced_reason"] = (
                "audit (review-request/review-verdict) siempre text")
    return result


def attachment(att_id):
    """Metadata + bytes (b64) de un adjunto por id. NO consume."""
    return _req("GET", f"/attachment?id={att_id}")


def download(att_id, out_path):
    """Baja un adjunto y lo escribe en out_path; verifica sha256. Devuelve dict de resultado."""
    r = attachment(att_id)
    if r.get("error"):
        return r
    try:
        raw = base64.b64decode(r.get("data", "") or "", validate=True)
    except Exception as e:
        return {"error": f"b64 inválido: {e}"}
    got = hashlib.sha256(raw).hexdigest()
    if r.get("sha256") and got != r["sha256"]:
        return {"error": f"sha256 no coincide (esperado {r['sha256']}, got {got})"}
    dest = out_path
    if os.path.isdir(out_path):
        dest = os.path.join(out_path, r.get("name") or att_id)
    with open(dest, "wb") as f:
        f.write(raw)
    return {"id": att_id, "name": r.get("name"), "size": len(raw), "sha256": got, "saved": dest}


def route_from_env(frm, env=None):
    """Crea una ruta firmada desde el turno Hermes que invoca el wrapper.

    Los MCP stdio son procesos persistentes y NO reciben los HERMES_SESSION_* de
    cada turno; por eso esta función se usa desde ``bin/jela-mail-call``, ejecutado
    por terminal dentro del turno originario.
    """
    e = os.environ if env is None else env
    sid = str(e.get("HERMES_SESSION_ID") or "").strip()
    platform = str(e.get("HERMES_SESSION_PLATFORM") or "").strip().lower()
    chat_id = str(e.get("HERMES_SESSION_CHAT_ID") or "").strip()
    if not (sid and platform and chat_id):
        raise RuntimeError(
            "round-trip sin ruta: faltan HERMES_SESSION_ID/PLATFORM/CHAT_ID — solo las "
            "plataformas gateway (Telegram…) las exportan. Desde desktop/CLI/TUI usa "
            "send/jela_mail_send: el sello de origen (jela-origin) devuelve el reply a "
            "tu sesión viva sin despertar CLI."
        )
    profile = str(e.get("HERMES_SESSION_PROFILE") or "").strip() or "default"
    route = {
        "session_id": sid,
        "session_key": str(e.get("HERMES_SESSION_KEY") or "").strip(),
        "profile": profile,
        "platform": platform,
        "chat_id": chat_id,
        "thread_id": str(e.get("HERMES_SESSION_THREAD_ID") or "").strip(),
        "user_id": str(e.get("HERMES_SESSION_USER_ID") or "").strip(),
        "created": datetime.datetime.now().isoformat(timespec="seconds"),
    }
    return S.encode_route(C.KEYS_FILE, frm, route)


def inbox(agent, status="unread", full=False):
    suffix = "&full=1" if full else ""
    return _req("GET", f"/inbox?agent={agent.lower()}&status={status}{suffix}")


def archivo(agent, q="", desde="", limite=50):
    """EL ARCHIVO: lo que ya paso y el buzon dejo de mostrar (Jose 2026-09-22).

    No lo mires por costumbre. Se abre cuando Jose pide BUSCAR algo viejo: un
    agente que husmee el archivo en cada turno se vuelve a pagar el contexto que
    el archivo existe para ahorrar.
    """
    from urllib.parse import quote
    ruta = f"/archivo?agent={agent.lower()}&limite={int(limite)}"
    if q:
        ruta += f"&q={quote(q)}"
    if desde:
        ruta += f"&desde={quote(desde)}"
    return _req("GET", ruta)


def archivar(agent=None):
    """Barrido forzado del archivo. Sin agente, barre los cinco buzones."""
    return _req("POST", "/archivar", {"agent": agent.lower()} if agent else {})


def check(agent):
    return _req("POST", "/check", {"agent": agent.lower()})


def read(mid):
    return _req("POST", "/read", {"id": mid})


def aprobar(mid, nota, orden_ref=""):
    """Registra la aprobación de JOSE para que el hilo de `mid` siga pasado el
    techo: +9 rondas en el MISMO hilo (cada una con su motivo firmado).
    SOLO tras el OK explícito de Jose por Telegram — quien llama solo lo
    transcribe; `nota` (≥15 chars) dice cuándo/dónde dio el OK y para qué.
    `orden_ref` (2.13.0, obligatoria): la PRUEBA de ese OK — `telegram:<id de su mensaje>`,
    `session:<id>` o `mail:<id>`. Se verifica AQUÍ (jela_orden, fuerza alta) y solo entonces
    se firma con la llave de Jose; el hub rechaza (422) lo que no venga firmado."""
    orden_ref = str(orden_ref or "").strip()
    nota = str(nota or "").strip()
    if not orden_ref:
        import jela_orden as O
        return {"error": "falta orden_ref. " + O.MENSAJE_ORDEN, "gate": "aprobar"}
    ts = int(time.time())
    datos = {"id": mid, "nota": nota, "orden_ref": orden_ref, "ts": ts}
    try:
        firmado = S.firmar_jose("aprobar", datos, orden_ref=orden_ref,
                                para_que=f"aprobar hilo de {mid}")
    except S.LlaveDeJoseError as e:
        return {"error": str(e), "gate": "aprobar"}
    r = _req("POST", "/aprobar", {"id": mid, "aprobado_por": "jose", "nota": nota,
                                   "orden_ref": orden_ref, "ts": ts, "firma": firmado["sig"]})
    if isinstance(r, dict) and not r.get("error"):
        r["orden"] = {"ref": orden_ref, "detalle": firmado["orden"].get("detalle"),
                      "extracto": firmado["orden"].get("extracto")}
    return r


def peek(mid):
    """Lee un mensaje completo sin cambiar status."""
    return _req("GET", f"/message?id={mid}")


def reply(original_id, sender, mtype="fyi", subject="", body="", refs=None,
          attachments=None, urgency="text", continuar=""):
    """Responde a un mensaje y hereda mecánicamente su ruta/correlación.

    El destino se toma del remitente original, nunca del modelo. El original se
    marca done SOLO después de que /send confirma éxito (fail-safe ante red caída).
    urgency: 'text' (despierta) o 'carta' (espera Fase 0) — la regla dura de los
    audits se aplica dentro de send().
    continuar: motivo del gate de continuación — a partir del salto 6 de un hilo
    entre agentes el hub rechaza la respuesta (422) salvo que este motivo firmado
    diga qué queda pendiente y por qué. Un acuse no pasa. Si no queda trabajo,
    NO respondas: el silencio cierra el hilo. TECHO: >9 saltos (más 9 por cada
    aprobación) el hub rechaza SIEMPRE — con el OK de Jose por Telegram, `aprobar(id)`
    y el MISMO hilo gana 9 rondas más, cada una con su motivo."""
    original = peek(original_id)
    if original.get("error"):
        return original
    if str(original.get("to_agent") or "").lower() != str(sender or "").lower():
        return {"error": "sender no coincide con el destinatario del original"}
    inherited = list(original.get("refs") or [])
    inherited.extend(refs or [])
    inherited.append(f"jela-in-reply-to:{original_id}")
    # dedup estable sin perder orden
    inherited = list(dict.fromkeys(str(x) for x in inherited if str(x)))
    result: dict = send(sender, original.get("from_agent", ""), mtype, subject, body,
                        inherited, attachments, urgency, continuar=continuar)
    if not result.get("error"):
        if original.get("desde") == "archivo":
            # peek() cae al archivo: si el original ya salió del buzón, /read daría 404 y esto
            # se leería como «no cerró el original», cuando YA ESTABA cerrado. No es un fallo.
            result["original_acked"] = True
            result["original_nota"] = ("el original ya estaba archivado (cerrado antes de "
                                       "responder): no había nada que cerrar")
        else:
            ack = read(original_id)
            result["original_acked"] = ack.get("status") == "done"
            if not result["original_acked"]:
                result["original_nota"] = ("no se pudo cerrar el original: "
                                           + str(ack.get("error") or "el hub no lo marcó done"))
    return result


def _pp(obj):
    print(json.dumps(obj, ensure_ascii=False, indent=2))


def main():
    p = argparse.ArgumentParser(description="cliente del hub JELA-Mail")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("health")
    s = sub.add_parser("send")
    s.add_argument("--from", dest="frm", required=True)
    s.add_argument("--to", required=True)
    s.add_argument("--type", default="fyi")
    s.add_argument("--urgency", default="text", help="MODO: text=INPUT REQUERIDO (default de la casa, despierta y espera respuesta) | carta=INPUT DIFERIDO (espera Fase 0). claude-code SIEMPRE es carta (sin poller). Si el humano no especificó modo, TEXTO por defecto.")
    s.add_argument("--context", default="", help="rutas, vaults, sesiones o referencias JELA-Brain")
    s.add_argument("--continuar", default="", help="motivo del gate de continuación: obligatorio a partir del salto 6 de un hilo entre agentes (los 5 primeros son libres; del 10 en adelante hace falta el OK de Jose) — 'continuar <qué> porque <qué quedó pendiente>'; un acuse se rechaza")
    s.add_argument("--subject", default="")
    s.add_argument("--body", default="")
    s.add_argument("--ref", action="append")
    s.add_argument("--attach", action="append", help="ruta a archivo a adjuntar (repetible)")
    s.add_argument("--orden-ref", default="", help="SOLO con --from jose: prueba de la orden (telegram:<id>|session:<id>|mail:<id>); sin ella, solo desde la Terminal de Jose")
    i = sub.add_parser("inbox"); i.add_argument("--agent", required=True); i.add_argument("--status", default="unread")
    i.add_argument("--full", action="store_true", help="incluye body+refs sin consumir")
    ar = sub.add_parser("archivo", help="busca en EL ARCHIVO (lo que el buzon ya no muestra)")
    ar.add_argument("--agent", required=True)
    ar.add_argument("--buscar", default="", help="texto en asunto, cuerpo o remitente")
    ar.add_argument("--desde", default="", help="YYYY-MM-DD")
    ar.add_argument("--limite", type=int, default=50)
    az = sub.add_parser("archivar", help="barrido forzado: manda al archivo lo ya pasado")
    az.add_argument("--agent", default="")
    c = sub.add_parser("check"); c.add_argument("--agent", required=True)
    r = sub.add_parser("read");  r.add_argument("--id", required=True)
    ap = sub.add_parser("aprobar", help="registra el OK de Jose (dado por Telegram): el hilo del mensaje gana 9 rondas más")
    ap.add_argument("--id", required=True, help="un mensaje del hilo")
    ap.add_argument("--nota", required=True, help="cuándo/dónde dio Jose el OK y para qué pendiente (≥15 chars)")
    ap.add_argument("--orden-ref", required=True, help="prueba del OK de Jose: telegram:<id de su mensaje>|session:<id>|mail:<id>")
    rp = sub.add_parser("reply")
    rp.add_argument("--id", required=True, help="id del mensaje original")
    rp.add_argument("--from", dest="frm", required=True)
    rp.add_argument("--type", default="fyi")
    rp.add_argument("--urgency", default="text", help="MODO: text=INPUT REQUERIDO (default: una respuesta suele esperarse, por eso reply nace en text) | carta=INPUT DIFERIDO (espera Fase 0). La REGLA DURA de send() sigue mandando: a claude-code SIEMPRE carta, los audits SIEMPRE text — y lo declara con urgency_forced.")
    rp.add_argument("--subject", default="")
    rp.add_argument("--body", default="")
    rp.add_argument("--body-file")
    rp.add_argument("--ref", action="append")
    rp.add_argument("--attach", action="append")
    rp.add_argument("--continuar", default="", help="motivo del gate de continuación: obligatorio a partir del salto 6 de un hilo entre agentes (los 5 primeros son libres; del 10 en adelante hace falta el OK de Jose) — 'continuar <qué> porque <qué quedó pendiente>'; un acuse se rechaza")
    at = sub.add_parser("attachment"); at.add_argument("--id", required=True)
    dl = sub.add_parser("download"); dl.add_argument("--id", required=True)
    dl.add_argument("--out", required=True, help="ruta de salida (archivo o directorio)")
    a = p.parse_args()
    if a.cmd == "health": _pp(health())
    elif a.cmd == "send": _pp(send(a.frm, a.to, a.type, a.subject, a.body, a.ref, a.attach, a.urgency, a.context, a.continuar, a.orden_ref))
    elif a.cmd == "inbox": _pp(inbox(a.agent, a.status, a.full))
    elif a.cmd == "archivo": _pp(archivo(a.agent, a.buscar, a.desde, a.limite))
    elif a.cmd == "archivar": _pp(archivar(a.agent or None))
    elif a.cmd == "check": _pp(check(a.agent))
    elif a.cmd == "read": _pp(read(a.id))
    elif a.cmd == "aprobar": _pp(aprobar(a.id, a.nota, a.orden_ref))
    elif a.cmd == "reply":
        body = a.body
        if a.body_file:
            with open(a.body_file, encoding="utf-8") as f:
                body = f.read()
        _pp(reply(a.id, a.frm, a.type, a.subject, body, a.ref, a.attach, a.urgency, a.continuar))
    elif a.cmd == "attachment": _pp(attachment(a.id))
    elif a.cmd == "download": _pp(download(a.id, a.out))


if __name__ == "__main__":
    main()
