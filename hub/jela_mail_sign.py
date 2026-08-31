#!/usr/bin/env python3
"""
jela_mail_sign — firma HMAC canónica del remitente (Fase A).

Cadena canónica = campos que definen el mensaje, en orden fijo, con separador
improbable. La firma viaja aparte del cuerpo (a diferencia de agent_comm.py que
la metía en el frontmatter), así el mismo esquema sirve para HTTP/JSON y para
cualquier máquina. Llaves = ~/.jela-state/keys.json {agente: hex} (ya existe).
"""
import base64, json, hmac, hashlib, os

SEP = "\x1f"  # unit separator, no aparece en texto normal
ROUTE_PREFIX = "jela-route:v1:"


def load_keys(keys_file):
    try:
        with open(keys_file) as f:
            return json.load(f)
    except Exception:
        return {}


def ensure_key(keys_file, agent):
    """Devuelve la llave del agente; la crea si falta (0600)."""
    keys = load_keys(keys_file)
    a = agent.lower()
    if a not in keys:
        keys[a] = os.urandom(16).hex()
        os.makedirs(os.path.dirname(keys_file), exist_ok=True)
        with open(keys_file, "w") as f:
            json.dump(keys, f, indent=2)
        try:
            os.chmod(keys_file, 0o600)
        except Exception:
            pass
    return keys[a]


def attach_digest(attachments):
    """Digest estable del manifiesto de adjuntos (name+sha256), independiente de orden/máquina.
    attachments: lista de dicts con al menos {name, sha256}. Devuelve hex o "" si no hay."""
    items = attachments or []
    if not items:
        return ""
    lines = sorted(f"{str(a.get('name',''))}\x1e{str(a.get('sha256',''))}" for a in items)
    return hashlib.sha256("\n".join(lines).encode("utf-8")).hexdigest()


def canonical(msg):
    """msg: dict con from/to/type/subject/body [+att_digest][+continuar]. Cadena estable e
    independiente de máquina. El digest de adjuntos y el motivo de continuación se añaden
    SOLO si existen → firma retrocompatible con mensajes que no los llevan."""
    fields = [
        str(msg.get("from", "")).lower(),
        str(msg.get("to", "")).lower(),
        str(msg.get("type", "")),
        str(msg.get("subject", "") or ""),
        str(msg.get("body", "") or ""),
    ]
    ad = str(msg.get("att_digest", "") or "")
    if ad:
        fields.append(ad)
    # motivo del gate de continuación (v2.8.0): FIRMADO — el agente que sostiene un
    # hilo hondo firma su porqué. Prefijado para que nunca colisione con att_digest.
    cont = str(msg.get("continuar", "") or "")
    if cont:
        fields.append("continuar:" + cont)
    return SEP.join(fields)


def sign(key_hex, msg):
    return hmac.new(bytes.fromhex(key_hex), canonical(msg).encode("utf-8"),
                    hashlib.sha256).hexdigest()


def verify(keys_file, msg, sig):
    """ok | BAD | unsigned | nokey — estado de la firma."""
    if not sig:
        return "unsigned"
    key = load_keys(keys_file).get(str(msg.get("from", "")).lower())
    if not key:
        return "nokey"
    return "ok" if hmac.compare_digest(sign(key, msg), sig) else "BAD"


def encode_route(keys_file, agent, route):
    """Serializa y firma una ruta de retorno para transportarla dentro de refs.

    La firma es independiente de la firma del mensaje porque los refs históricos
    no forman parte de ``canonical(msg)``. El agente originario queda dentro del
    payload y determina qué llave verifica la ruta copiada por replies posteriores.
    """
    payload = dict(route or {})
    payload["origin_agent"] = str(agent or "").lower()
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True,
                     separators=(",", ":")).encode("utf-8")
    encoded = base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")
    key = ensure_key(keys_file, payload["origin_agent"])
    sig = hmac.new(bytes.fromhex(key), raw, hashlib.sha256).hexdigest()
    return f"{ROUTE_PREFIX}{encoded}.{sig}"


def verify_route(keys_file, token):
    """Valida una ruta firmada. Devuelve ``{ok, route}`` o ``{ok:false,error}``."""
    text = str(token or "")
    if not text.startswith(ROUTE_PREFIX):
        return {"ok": False, "error": "prefijo de ruta inválido"}
    try:
        encoded, sig = text[len(ROUTE_PREFIX):].rsplit(".", 1)
        raw = base64.urlsafe_b64decode(encoded + "=" * (-len(encoded) % 4))
        route = json.loads(raw.decode("utf-8"))
        agent = str(route.get("origin_agent") or "").lower()
        key = load_keys(keys_file).get(agent)
        if not key:
            return {"ok": False, "error": f"sin llave para {agent or '?'}"}
        expected = hmac.new(bytes.fromhex(key), raw, hashlib.sha256).hexdigest()
        if not hmac.compare_digest(expected, sig):
            return {"ok": False, "error": "firma de ruta BAD"}
        return {"ok": True, "route": route}
    except Exception as e:
        return {"ok": False, "error": f"ruta inválida: {type(e).__name__}: {e}"}
