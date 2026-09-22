#!/usr/bin/env python3
"""
jela_mail_config — configuración CENTRAL del hub JELA-Mail (Fase A).

TODA ruta/ancla machine-specific vive aquí (patrón de JELA-BRAIN/jela_config.py).
Defaults = casa de Jose (hub en glorydeus vía Tailscale). Overlay por variables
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

# ── el HUB (vive en glorydeus, el nodo 24/7) ─────────────────────────────────
HUB_HOST = _get("hub_host", "100.64.0.11")     # IP Tailscale de glorydeus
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

# ── roster (Mac + finca) ─────────────────────────────────────────────────────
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
