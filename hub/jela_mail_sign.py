#!/usr/bin/env python3
"""
jela_mail_sign — firma HMAC canónica del remitente (Fase A).

Cadena canónica = campos que definen el mensaje, en orden fijo, con separador
improbable. La firma viaja aparte del cuerpo (a diferencia de agent_comm.py que
la metía en el frontmatter), así el mismo esquema sirve para HTTP/JSON y para
cualquier máquina. Llaves = ~/.jela-state/keys.json {agente: hex} (ya existe) — las de
los AGENTES. La de Jose va aparte (keys-jose.json, RSA; ver «LA LLAVE DE JOSE» abajo).
"""
import base64, json, hmac, hashlib, os

SEP = "\x1f"  # unit separator, no aparece en texto normal
ROUTE_PREFIX = "jela-route:v1:"
JOSE = "jose"


def load_keys(keys_file):
    try:
        with open(keys_file) as f:
            return json.load(f)
    except Exception:
        return {}


def ensure_key(keys_file, agent):
    """Devuelve la llave del agente; la crea si falta (0600).

    NUNCA la de `jose` (puerta 1, auditoría 2026-09-23): la llave de Jose no vive en el
    llavero de los agentes. Pedir `jose` aquí se rechaza con el camino correcto en vez de
    crearla — crearla (o leerla de keys.json) ERA la suplantación."""
    a = str(agent or "").lower()
    if a == JOSE:
        raise LlaveDeJoseError(
            "la llave de jose NO sale de keys.json ni se crea aquí. Si eres un agente, "
            "escribe como tú mismo. Si es una orden de Jose, firma con "
            "jela_mail_sign.firmar_jose(...) citando su orden_ref (telegram:/session:/mail:), "
            "que la verifica y deja rastro en uso-llave-jose.jsonl.")
    keys = load_keys(keys_file)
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


def verify(keys_file, msg, sig, jose_pub_file=None):
    """ok | BAD | unsigned | nokey — estado de la firma.

    `from jose` se verifica SOLO con la llave PÚBLICA de Jose (RSA, keys-jose.pub.json junto
    a keys.json), nunca con keys.json: una firma HMAC «de jose» hecha con la llave vieja del
    llavero común sale BAD."""
    if not sig:
        return "unsigned"
    frm = str(msg.get("from", "")).lower()
    if frm == JOSE:
        pub = cargar_pub_jose(jose_pub_file or ruta_pub_jose(keys_file))
        if not pub:
            return "nokey"
        return "ok" if verificar_jose(pub, "mail", {"canonical": canonical(msg)}, sig) else "BAD"
    key = load_keys(keys_file).get(frm)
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


# ══ LA LLAVE DE JOSE (puerta 1, auditoría 2026-09-23 · cluster b-puertas) ═══════════════
# SÍNTOMA medido: la llave «jose» vivía en ~/.jela-state/keys.json junto a las de todos los
# agentes, y `ensure_key` la CREABA si faltaba: cualquier agente firmaba «de jose» con
# sig_status=ok (9 correos «from jose» en la historia del hub, todos ok, 6 de ellos de un
# botón de la consola JELA-Brain que llama al CLI con `--from jose`).
#
# POR QUÉ RSA Y NO OTRO HMAC: el hub vive en la finca y tiene que VERIFICAR. Con HMAC la
# finca guardaría el mismo secreto que firma — y allí los gateways de Hermes (Ignis, Lumina
# de la finca) corren como la cuenta de servicio con RunLevel Highest (medido: Get-ScheduledTask), o
# sea, lo leerían. Con RSA la finca guarda solo la PÚBLICA: verificar no da poder de firmar.
# La privada se queda en la Mac, en `~/.jela-state/keys-jose.json` (0600), fuera de keys.json.
#
# RSA-2048, e=65537, firma EMSA-PKCS1-v1_5 con SHA-256, stdlib puro (pow). La verificación
# RECONSTRUYE el bloque esperado y compara los 256 bytes enteros (RFC 8017 §8.2.2): no se
# parsea el relleno, así que no cabe la falsificación de Bleichenbacher por parseo laxo.
# Cada firma lleva SEPARACIÓN DE DOMINIO (`para`): una firma de permiso de nube no sirve
# como aprobación de hilo ni como correo.
#
# LISTA NEGATIVA: no hace secreta la llave frente a un proceso del MISMO usuario Unix que la
# lea sin pasar por los hooks (ese límite es del sistema operativo, se declara); no cambia
# las llaves HMAC de los agentes ni sus firmas; no firma nada sin orden verificada o sin la
# Terminal de verdad de Jose; no firma si no puede dejar el rastro (uso-llave-jose.jsonl).
import secrets as _secrets
import time as _time
import sys as _sys

JOSE_SIG_PREFIX = "rsa1:"
_E = 65537
_DIGESTINFO_SHA256 = bytes.fromhex("3031300d060960864801650304020105000420")
_PRIMOS_CHICOS = (3, 5, 7, 11, 13, 17, 19, 23, 29, 31, 37, 41, 43, 47, 53, 59, 61, 67, 71)


class LlaveDeJoseError(RuntimeError):
    """No hay firma de Jose: sin orden verificada, sin Terminal, sin llave o sin rastro."""


def ruta_llave_jose(keys_file):
    return os.path.join(os.path.dirname(keys_file), "keys-jose.json")


def ruta_pub_jose(keys_file):
    return os.path.join(os.path.dirname(keys_file), "keys-jose.pub.json")


def _es_primo(n, rondas=40):
    if n < 2:
        return False
    for p in (2,) + _PRIMOS_CHICOS:
        if n % p == 0:
            return n == p
    d, s = n - 1, 0
    while d % 2 == 0:
        d //= 2
        s += 1
    for _ in range(rondas):
        a = _secrets.randbelow(n - 3) + 2
        x = pow(a, d, n)
        if x in (1, n - 1):
            continue
        for _ in range(s - 1):
            x = pow(x, 2, n)
            if x == n - 1:
                break
        else:
            return False
    return True


def _primo(bits):
    while True:
        c = _secrets.randbits(bits) | (3 << (bits - 2)) | 1   # dos bits altos: n de 2·bits
        if (c - 1) % _E and _es_primo(c):
            return c


def generar_llave_jose(bits=2048):
    """(privada, pública) como dicts JSON. La privada NUNCA se imprime."""
    while True:
        p, q = _primo(bits // 2), _primo(bits // 2)
        if p == q:
            continue
        n = p * q
        if n.bit_length() != bits:
            continue
        lam = (p - 1) * (q - 1) // _gcd(p - 1, q - 1)
        d = pow(_E, -1, lam)
        pub = {"alg": "rsa-pkcs1v15-sha256", "n": format(n, "x"), "e": _E}
        pub["huella"] = huella(pub)
        priv = dict(pub, d=format(d, "x"), creado=_time.strftime("%Y-%m-%dT%H:%M:%S%z"))
        return priv, pub


def _gcd(a, b):
    while b:
        a, b = b, a % b
    return a


def huella(pub):
    return hashlib.sha256(str(pub.get("n", "")).encode("ascii")).hexdigest()[:16]


def _cargar(path, privada):
    try:
        with open(path, encoding="utf-8") as fh:
            d = json.load(fh)
        n = int(d["n"], 16)
        if int(d.get("e", 0)) != _E or n.bit_length() < 2048:
            return None
        if privada:
            int(d["d"], 16)
        return d
    except (OSError, ValueError, KeyError, TypeError):
        return None


def cargar_pub_jose(path):
    return _cargar(path, privada=False)


def cargar_llave_jose(path):
    return _cargar(path, privada=True)


def mensaje_jose(para, datos):
    """Bytes que se firman: dominio + JSON canónico (orden de claves, sin espacios)."""
    cuerpo = json.dumps(datos, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return ("jela-jose:v1:" + str(para) + SEP + cuerpo).encode("utf-8")


def _em(k, msg):
    t = _DIGESTINFO_SHA256 + hashlib.sha256(msg).digest()
    if k < len(t) + 11:
        raise ValueError("módulo demasiado corto")
    return b"\x00\x01" + b"\xff" * (k - len(t) - 3) + b"\x00" + t


def _firmar_rsa(priv, para, datos):
    n, d = int(priv["n"], 16), int(priv["d"], 16)
    k = (n.bit_length() + 7) // 8
    s = pow(int.from_bytes(_em(k, mensaje_jose(para, datos)), "big"), d, n)
    return JOSE_SIG_PREFIX + s.to_bytes(k, "big").hex()


def verificar_jose(pub, para, datos, sig):
    """True solo si `sig` es la firma RSA de Jose sobre (para, datos). Nunca lanza."""
    try:
        if not pub or not str(sig or "").startswith(JOSE_SIG_PREFIX):
            return False
        n, e = int(pub["n"], 16), int(pub["e"])
        k = (n.bit_length() + 7) // 8
        crudo = bytes.fromhex(str(sig)[len(JOSE_SIG_PREFIX):])
        if len(crudo) != k:
            return False
        s = int.from_bytes(crudo, "big")
        if s >= n:
            return False
        visto = pow(s, e, n).to_bytes(k, "big")
        return hmac.compare_digest(visto, _em(k, mensaje_jose(para, datos)))
    except (ValueError, KeyError, TypeError, OverflowError):
        return False


def _registrar_uso(ruta_log, fila):
    """Append-only, una línea JSON por uso. Si no se puede escribir, NO hay firma."""
    os.makedirs(os.path.dirname(ruta_log), exist_ok=True)
    fd = os.open(ruta_log, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
    try:
        os.write(fd, (json.dumps(fila, ensure_ascii=False) + "\n").encode("utf-8"))
    finally:
        os.close(fd)


def firmar_jose(para, datos, orden_ref="", para_que="", max_horas=24, desde_jelabot=False):
    """La ÚNICA puerta para firmar como Jose. Exige UNA de dos pruebas:
      • `orden_ref` que `jela_orden.verificar_orden_ref` da por válida con fuerza ALTA, o
      • que quien llama sea Jose en su Terminal de verdad (`jela_orden.terminal_de_jose`).
    Deja una línea en uso-llave-jose.jsonl ANTES de firmar (quién: pid + cadena de padres +
    argv; para qué; con qué orden). Devuelve {"sig", "via", "orden", "huella"}.
    Lanza LlaveDeJoseError con el camino correcto si falta algo."""
    _sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import jela_orden as O
    orden_ref = str(orden_ref or "").strip()
    if orden_ref:
        v = O.verificar_orden_ref(orden_ref, max_horas=max_horas)
        if not v.get("valida"):
            raise LlaveDeJoseError(f"orden_ref no válida: {v.get('detalle')}. {O.MENSAJE_ORDEN}")
        if v.get("fuerza") != "alta":
            raise LlaveDeJoseError(
                f"orden_ref con fuerza '{v.get('fuerza')}' ({v.get('detalle')}): firmar como "
                "Jose exige fuerza ALTA — su mensaje de Telegram (telegram:<id>), una sesión "
                "de Claude Code donde tecleó, o un correo con su firma.")
        via, prueba = "orden", v
    elif desde_jelabot:
        # Jose 2026-11-07: el clic en el selector de Jela-Bot, tras su contraseña o su huella,
        # es su orden. SOLO para un permiso de nube con modelos con nombre (nunca «*»).
        modelos = datos.get("modelos") if isinstance(datos, dict) else None
        if para != "ollama-permiso" or not modelos or any(str(m).strip() == "*" for m in modelos):
            raise LlaveDeJoseError("la vía Jela-Bot solo firma un permiso de nube para modelos "
                                   "con nombre (nunca «*» ni otra cosa)")
        t = O.jelabot_de_jose()
        if not t.get("ok"):
            raise LlaveDeJoseError("vía Jela-Bot rechazada (" + t.get("motivo", "?") + ")")
        via, prueba = "jelabot", {"motivo": t.get("motivo")}
    else:
        t = O.terminal_de_jose()
        if not t.get("ok"):
            raise LlaveDeJoseError(
                "sin orden_ref y sin la Terminal de Jose (" + t.get("motivo", "?") + "). Si "
                "eres un agente: no firmas como Jose. Pídele la orden por Telegram y pasa "
                "orden_ref='telegram:<id de su mensaje>'.")
        via, prueba = "terminal", {"motivo": t.get("motivo")}
    rutas = O.rutas()
    priv = cargar_llave_jose(rutas["llave_jose"])
    if not priv:
        raise LlaveDeJoseError(
            f"no hay llave de Jose en {rutas['llave_jose']} (o está rota). Se crea UNA vez "
            "con bin/jela-llave-jose (migración); nunca desde keys.json.")
    try:
        cadena = O.cadena_de_padres()
    except Exception as e:  # noqa: BLE001 — el rastro dice que no pudo, no se calla
        cadena = [{"error": f"{type(e).__name__}: {e}"}]
    fila = {"ts": _time.strftime("%Y-%m-%dT%H:%M:%S%z"), "pid": os.getpid(),
            "cadena": cadena, "argv": list(_sys.argv), "para": para, "para_que": para_que,
            "orden_ref": orden_ref, "via": via, "prueba": prueba.get("detalle") or prueba.get("motivo"),
            "extracto": (prueba.get("extracto") or "")[:160],
            "resumen": hashlib.sha256(mensaje_jose(para, datos)).hexdigest()[:16],
            "huella": priv.get("huella") or huella(priv)}
    try:
        _registrar_uso(rutas["uso_llave_jose"], fila)
    except OSError as e:
        raise LlaveDeJoseError(f"no pude escribir el rastro {rutas['uso_llave_jose']} ({e}): "
                               "sin rastro no hay firma de Jose")
    return {"sig": _firmar_rsa(priv, para, datos), "via": via, "orden": prueba,
            "huella": fila["huella"]}
