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
  python jela_mail_client.py check --agent lumina        # PULL (marca read)
  python jela_mail_client.py read  --id <id>             # completo, marca done
"""
import json, os, sys, argparse, base64, hashlib, mimetypes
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


def send(frm, to, mtype="fyi", subject="", body="", refs=None, attachments=None):
    """attachments: lista de RUTAS a archivos del disco (se leen y firman con el mensaje)."""
    msg = {"from": frm.lower(), "to": to.lower(), "type": mtype,
           "subject": subject or "", "body": body or ""}
    atts = _build_attachments(attachments)
    # el digest del manifiesto entra en la firma (retrocompatible si no hay adjuntos)
    msg["att_digest"] = S.attach_digest(atts)
    key = S.ensure_key(C.KEYS_FILE, frm)
    payload = dict(msg, refs=refs or [], sig=S.sign(key, msg))
    payload.pop("att_digest", None)          # el hub lo recomputa; no viaja
    if atts:
        payload["attachments"] = atts
    return _req("POST", "/send", payload, timeout=120)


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


def inbox(agent, status="unread"):
    return _req("GET", f"/inbox?agent={agent.lower()}&status={status}")


def check(agent):
    return _req("POST", "/check", {"agent": agent.lower()})


def read(mid):
    return _req("POST", "/read", {"id": mid})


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
    s.add_argument("--subject", default="")
    s.add_argument("--body", default="")
    s.add_argument("--ref", action="append")
    s.add_argument("--attach", action="append", help="ruta a archivo a adjuntar (repetible)")
    i = sub.add_parser("inbox"); i.add_argument("--agent", required=True); i.add_argument("--status", default="unread")
    c = sub.add_parser("check"); c.add_argument("--agent", required=True)
    r = sub.add_parser("read");  r.add_argument("--id", required=True)
    at = sub.add_parser("attachment"); at.add_argument("--id", required=True)
    dl = sub.add_parser("download"); dl.add_argument("--id", required=True)
    dl.add_argument("--out", required=True, help="ruta de salida (archivo o directorio)")
    a = p.parse_args()
    if a.cmd == "health": _pp(health())
    elif a.cmd == "send": _pp(send(a.frm, a.to, a.type, a.subject, a.body, a.ref, a.attach))
    elif a.cmd == "inbox": _pp(inbox(a.agent, a.status))
    elif a.cmd == "check": _pp(check(a.agent))
    elif a.cmd == "read": _pp(read(a.id))
    elif a.cmd == "attachment": _pp(attachment(a.id))
    elif a.cmd == "download": _pp(download(a.id, a.out))


if __name__ == "__main__":
    main()
