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
import json, os, sys, argparse, base64, hashlib, mimetypes, datetime
import urllib.request, urllib.error

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import jela_mail_config as C
import jela_mail_sign as S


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
         urgency="text", context="", continuar=""):
    """attachments: lista de RUTAS a archivos del disco (se leen y firman con el mensaje).
    urgency: 'text' (despierta al agente) o 'carta' (espera a Fase 0).
    context: rutas, vaults, sesiones o referencias JELA-Brain que el destinatario necesita.
    continuar: motivo FIRMADO del gate de continuación (Jose 2026-08-31) — obligatorio
    cuando el hilo lleva >5 saltos entre agentes. Debe decir qué queda pendiente y por
    qué («continuar X porque quedó pendiente Y»); un acuse se rechaza en el hub (422).
    TECHO: >9 saltos (más 9 por cada aprobación registrada) el hub rechaza SIEMPRE —
    con el OK de Jose por Telegram, `aprobar(id)` y el MISMO hilo gana 9 rondas más."""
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
    key = S.ensure_key(C.KEYS_FILE, frm)
    payload = dict(msg, refs=refs or [], sig=S.sign(key, msg))
    payload.pop("att_digest", None)          # el hub lo recomputa; no viaja
    if atts:
        payload["attachments"] = atts
    result = _req("POST", "/send", payload, timeout=120)
    if forced:
        result["urgency_forced"] = True
        if to.lower() == "claude-code":
            result["urgency_forced_reason"] = (
                "claude-code sin poller ni round-trip: siempre carta/fire-and-forget")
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
            "round-trip sin ruta: faltan HERMES_SESSION_ID/PLATFORM/CHAT_ID"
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


def check(agent):
    return _req("POST", "/check", {"agent": agent.lower()})


def read(mid):
    return _req("POST", "/read", {"id": mid})


def aprobar(mid, nota):
    """Registra la aprobación de JOSE para que el hilo de `mid` siga pasado el
    techo: +9 rondas en el MISMO hilo (cada una con su motivo firmado).
    SOLO tras el OK explícito de Jose por Telegram — quien llama solo lo
    transcribe; `nota` (≥15 chars) dice cuándo/dónde dio el OK y para qué."""
    return _req("POST", "/aprobar", {"id": mid, "aprobado_por": "jose", "nota": nota})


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
        ack = read(original_id)
        result["original_acked"] = ack.get("status") == "done"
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
    s.add_argument("--continuar", default="", help="motivo del gate de continuación: obligatorio a partir del salto 3 de un hilo entre agentes — 'continuar <qué> porque <qué quedó pendiente>'; un acuse se rechaza")
    s.add_argument("--subject", default="")
    s.add_argument("--body", default="")
    s.add_argument("--ref", action="append")
    s.add_argument("--attach", action="append", help="ruta a archivo a adjuntar (repetible)")
    i = sub.add_parser("inbox"); i.add_argument("--agent", required=True); i.add_argument("--status", default="unread")
    i.add_argument("--full", action="store_true", help="incluye body+refs sin consumir")
    c = sub.add_parser("check"); c.add_argument("--agent", required=True)
    r = sub.add_parser("read");  r.add_argument("--id", required=True)
    ap = sub.add_parser("aprobar", help="registra el OK de Jose (dado por Telegram): el hilo del mensaje gana 9 rondas más")
    ap.add_argument("--id", required=True, help="un mensaje del hilo")
    ap.add_argument("--nota", required=True, help="cuándo/dónde dio Jose el OK y para qué pendiente (≥15 chars)")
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
    rp.add_argument("--continuar", default="", help="motivo del gate de continuación: obligatorio a partir del salto 3 de un hilo entre agentes — 'continuar <qué> porque <qué quedó pendiente>'; un acuse se rechaza")
    at = sub.add_parser("attachment"); at.add_argument("--id", required=True)
    dl = sub.add_parser("download"); dl.add_argument("--id", required=True)
    dl.add_argument("--out", required=True, help="ruta de salida (archivo o directorio)")
    a = p.parse_args()
    if a.cmd == "health": _pp(health())
    elif a.cmd == "send": _pp(send(a.frm, a.to, a.type, a.subject, a.body, a.ref, a.attach, a.urgency, a.context, a.continuar))
    elif a.cmd == "inbox": _pp(inbox(a.agent, a.status, a.full))
    elif a.cmd == "check": _pp(check(a.agent))
    elif a.cmd == "read": _pp(read(a.id))
    elif a.cmd == "aprobar": _pp(aprobar(a.id, a.nota))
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
