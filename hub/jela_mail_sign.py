#!/usr/bin/env python3
"""
jela_mail_sign — firma HMAC canónica del remitente (Fase A).

Cadena canónica = campos que definen el mensaje, en orden fijo, con separador
improbable. La firma viaja aparte del cuerpo (a diferencia de agent_comm.py que
la metía en el frontmatter), así el mismo esquema sirve para HTTP/JSON y para
cualquier máquina. Llaves = ~/.jela-state/keys.json {agente: hex} (ya existe).
"""
import json, hmac, hashlib, os

SEP = "\x1f"  # unit separator, no aparece en texto normal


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
    """msg: dict con from/to/type/subject/body [+att_digest]. Cadena estable e independiente de máquina.
    El digest de adjuntos se añade SOLO si hay adjuntos → firma retrocompatible con mensajes sin ellos."""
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
