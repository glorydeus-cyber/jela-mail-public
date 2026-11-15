#!/usr/bin/env python3
"""
jela_mail_config — configuración CENTRAL del hub JELA-Mail (Fase A).

TODA ruta/ancla machine-specific vive aquí (patrón de JELA-BRAIN/jela_config.py).
Defaults = casa de Jose (hub en la Mac Studio vía Tailscale desde 2026-10-23). Overlay por variables
de entorno o por ~/.jela-state/jela-mail.json. Stdlib puro: corre igual en la Mac
y en la finca (Win py312) sin tocar el venv roto de Hermes.
"""
import os, json

def _expand(p):
    return os.path.expanduser(os.path.expandvars(p))

# ── overlay opcional ─────────────────────────────────────────────────────────
_OVERLAY = {}
_cfg_path = _expand(os.environ.get("JELA_MAIL_CONFIG", "~/.jela-state/jela-mail.json"))
try:
    with open(_cfg_path) as _f:
        _OVERLAY = json.load(_f)
except Exception:
    _OVERLAY = {}

def _get(key, default):
    # prioridad: env > overlay json > default
    env = os.environ.get("JELA_MAIL_" + key.upper())
    if env is not None:
        return env
    return _OVERLAY.get(key, default)

# ── el HUB (vive en la Mac Studio desde 2026-10-23; antes en glorydeus) ──────
# Default = IP Tailscale de la Mac Studio, para las copias en otras máquinas (finca,
# Remoto, la Dell). En la Mac, ~/.jela-state/jela-mail.json pone hub_host=127.0.0.1.
HUB_HOST = _get("hub_host", "100.64.0.10")     # IP Tailscale de la Mac Studio
HUB_PORT = int(_get("hub_port", "8787"))
HUB_BIND = _get("hub_bind", "0.0.0.0")            # el hub escucha en todas; el token + allowlist tailnet gatean
BASE_URL = f"http://{HUB_HOST}:{HUB_PORT}"

# ── estado (mismo en ambas máquinas; keys.json ya existe en la Mac) ──────────
STATE_DIR  = _expand(_get("state_dir", "~/.jela-state"))
DB_PATH    = _expand(_get("db_path",    os.path.join(STATE_DIR, "jela-mail.db")))
# EL ARCHIVO vive en su PROPIO fichero (Jose 2026-09-22). No es una marca dentro
# del buzon: el correo viejo se MUEVE aqui y sale de jela-mail.db. Asi el buzon no
# puede ensenarlo ni por descuido — no es que no deba, es que ya no lo tiene.
ARCHIVO_DB = _expand(_get("archivo_db", os.path.join(STATE_DIR, "jela-mail-archivo.db")))
KEYS_FILE  = _expand(_get("keys_file",  os.path.join(STATE_DIR, "keys.json")))
TOKEN_FILE = _expand(_get("token_file", os.path.join(STATE_DIR, "hub-token")))
# CREDENCIALES POR AGENTE (2.15.0, Jose 2026-10-07: jela-mail para Lumina-CC en la Dell de
# Casa-A). El token de TOKEN_FILE abre todos los buzones: es de las máquinas de Jose. Una
# máquina AJENA recibe en cambio un token que solo abre SU buzón y solo firma como sí misma.
# En el hub vive la HUELLA sha256 del token, nunca el token: leer este fichero no da acceso.
AGENT_TOKENS_FILE = _expand(_get("agent_tokens_file",
                                 os.path.join(STATE_DIR, "agent-tokens.json")))

# ── roster (Mac + finca) ─────────────────────────────────────────────────────
# `lumina-cc` salió el 2026-11-02 (Jose: en la máquina de Casa-A queda solo un agente,
# sin buzón). Las máquinas ajenas con credencial propia entran por el overlay del hub.
AGENTS = _OVERLAY.get("agents", [
    "lumina", "aurelius", "leo", "vulcanus", "claude-code", "jose",
    "ignis", "copiloto", "gilgamesh",
])

# ── adjuntos ─────────────────────────────────────────────────────────────────
MAX_ATTACH_MB    = float(_get("max_attach_mb", "25"))      # cap por adjunto (MB)
MAX_ATTACH_COUNT = int(_get("max_attach_count", "10"))     # cap de adjuntos por mensaje

# tipos de mensaje (heredados de agent_comm.py)
TYPES = {"review-request", "review-verdict", "consult", "handoff",
         "question", "actionable", "instructional", "fyi", "store"}

# allowlist de red del hub: localhost + rango CGNAT de Tailscale (100.64.0.0/10)
TAILNET_PREFIXES = ("127.", "::1", "100.")


def token_digest(token):
    """Huella del token tal como la guarda agent-tokens.json."""
    import hashlib
    return hashlib.sha256(str(token or "").encode("utf-8")).hexdigest()


_AGENT_TOKENS_CACHE = {"mtime": None, "data": {}}


def load_agent_tokens():
    """{sha256(token): {"agent": x, "to": [..]|"*", "despierta": [..]|"*", "nota": ..}}.

    Se relee cuando cambia el fichero: dar de alta o REVOCAR una credencial no exige
    reiniciar el hub. Fichero ausente = ninguna credencial por agente (solo el token
    compartido). Un fichero ilegible NO abre nada: se trata como vacío y se dice."""
    try:
        mtime = os.path.getmtime(AGENT_TOKENS_FILE)
    except OSError:
        _AGENT_TOKENS_CACHE.update(mtime=None, data={})
        return {}
    if mtime != _AGENT_TOKENS_CACHE["mtime"]:
        try:
            with open(AGENT_TOKENS_FILE, encoding="utf-8") as f:
                raw = json.load(f)
            data = {str(k).lower(): v for k, v in raw.items()
                    if isinstance(v, dict) and str(v.get("agent") or "").strip()}
        except Exception as e:  # noqa: BLE001
            print(json.dumps({"ev": "agent_tokens_ilegible", "error": f"{type(e).__name__}: {e}",
                              "fichero": AGENT_TOKENS_FILE}), flush=True)
            data = {}
        _AGENT_TOKENS_CACHE.update(mtime=mtime, data=data)
    return _AGENT_TOKENS_CACHE["data"]


def read_token():
    """Token compartido bearer (gate del hub). Se genera si no existe."""
    try:
        with open(TOKEN_FILE) as f:
            t = f.read().strip()
            if t:
                return t
    except Exception:
        pass
    os.makedirs(STATE_DIR, exist_ok=True)
    t = os.urandom(24).hex()
    with open(TOKEN_FILE, "w") as f:
        f.write(t)
    try:
        os.chmod(TOKEN_FILE, 0o600)
    except Exception:
        pass  # Windows ignora chmod POSIX
    return t
