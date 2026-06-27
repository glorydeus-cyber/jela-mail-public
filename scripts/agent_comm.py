#!/usr/bin/env python3
"""
agent-comm-JELA — "JELA-Mail": comunicación entre agentes y con Jose.

DOS CANALES, ruteados automáticamente por participante:
  • AgentMail/  → agente ↔ agente   (vive en el vault del agente DESTINATARIO)
  • HumanMail/  → Jose  ↔ agente    (si Jose es destinatario → su vault OBS JELA;
                  si Jose es remitente → el vault del agente destinatario)

Carpetas en la RAÍZ del vault de cada agente y de Jose (OBS JELA). NO se usa
`Inbox/`, que en los vaults es captura de notas. El TIPO va en el nombre del
archivo y el frontmatter (template).

Regla de Lumina (triage de su AgentMail):
  review-request → corre evaluator → review-verdict (lo ÚNICO que maneja sola);
  cualquier OTRA cosa → la manda a Jose (HumanMail) preguntando qué hacer. No actúa sola.

Reemplaza claude-bridge-reporter + lumina-to-claude-context.
"""
import argparse, os, sys, re, datetime, pathlib, hmac, hashlib, json

# Vaults REALES = git en ~/Developer, vía alias ESTABLE ~/.jela (symlinks creados
# en la reorg 2026-06-26). Corregido 2026-06-27 por Jose: "No debes usar Icloud
# estos son los verdaderos vaults". Usar el symlink, NO el literal "01 LUMINA-JELA"
# (con espacio/número que se rompe si se reordena).
JELA = os.path.expanduser("~/.jela")
VAULTS = {
    "lumina":   os.path.join(JELA, "LUMINA-JELA"),
    "aurelius": os.path.join(JELA, "AURELIUS-JELA"),
    "leo":      os.path.join(JELA, "LEO-JELA"),
    "vulcanus": os.path.join(JELA, "VULCANUS-JELA"),
    # jose/OBS = EXCEPCIÓN intencional: vive en iCloud (NO /Developer) porque Jose
    # lo edita desde su TELÉFONO (Obsidian móvil vía iCloud). Decisión de Jose 2026-06-27.
    "jose":     os.path.expanduser("~/Library/Mobile Documents/iCloud~md~obsidian/Documents/OBS JELA"),
}
FALLBACK = os.path.expanduser("~/.openclaw/agent-mail")
HUMAN = {"jose", "human", "joseelopez"}

TYPES = {"review-request", "review-verdict", "consult", "handoff",
         "question", "actionable", "instructional", "fyi", "store"}
MARK = {
    "review-request": "🔍 PARA REVISIÓN",
    "review-verdict": "⚖️ VEREDICTO",
    "store":          "🗂️ GUARDAR",
    "fyi":            "ℹ️ AVISO",
    "question":       "❓ PREGUNTA",
    "handoff":        "🔁 ENTREGA DE TAREA",
    "consult":        "🏛️ CONSULTA AL ARQUITECTO",
}
CHANNELS = ("AgentMail", "HumanMail")

# ── ① Firma de remitente (HMAC) — endurecimiento 2026-06-27 ──────────────────
# Cada agente firma su correo con su llave; el receptor verifica que el `from` no
# fue falsificado. Llaves fuera de todo vault (no se versionan). Si no hay llaves,
# el envío sigue funcionando SIN firma (compatibilidad hacia atrás).
KEYS_FILE = os.path.expanduser("~/.jela-state/keys.json")

def _load_keys():
    try:
        with open(KEYS_FILE) as f:
            return json.load(f)
    except Exception:
        return {}

def _ensure_keys(agents):
    keys = _load_keys()
    changed = False
    for a in agents:
        if a and a.lower() not in keys:
            keys[a.lower()] = os.urandom(16).hex(); changed = True
    if changed:
        os.makedirs(os.path.dirname(KEYS_FILE), exist_ok=True)
        with open(KEYS_FILE, "w") as f:
            json.dump(keys, f, indent=2)
        os.chmod(KEYS_FILE, 0o600)
    return keys

def _sign(key_hex, content):
    return hmac.new(bytes.fromhex(key_hex), content.encode("utf-8"), hashlib.sha256).hexdigest()

def _strip_sig(text):
    return re.sub(r'^sig: .*\n', '', text, count=1, flags=re.MULTILINE)

def verify_sig(text):
    """ok | BAD | unsigned | nokey  — estado de la firma de un mensaje."""
    d = _fm(text)
    sig = d.get("sig")
    if not sig:
        return "unsigned"
    key = _load_keys().get(d.get("from", "").lower())
    if not key:
        return "nokey"
    return "ok" if hmac.compare_digest(_sign(key, _strip_sig(text)), sig) else "BAD"

SIGMARK = {"ok": "🔏 firma ✓", "BAD": "⛔ FIRMA INVÁLIDA (¿falsificado?)",
           "unsigned": "✉️ sin firma", "nokey": "✉️ sin llave del remitente"}
# ─────────────────────────────────────────────────────────────────────────────


def vault_root(agent):
    base = VAULTS.get(agent.lower())
    return base if (base and os.path.isdir(base)) else os.path.join(FALLBACK, agent.lower())


def channel(frm, to):
    return "HumanMail" if (frm.lower() in HUMAN or to.lower() in HUMAN) else "AgentMail"


def box_dir(agent, ch):
    return os.path.join(vault_root(agent), ch)


def _now(): return datetime.datetime.now().strftime("%Y-%m-%dT%H:%M:%S")
def _ts():  return datetime.datetime.now().strftime("%Y%m%d-%H%M%S")


def cmd_send(a):
    if a.type not in TYPES:
        print(f"⚠️  tipo '{a.type}' no estándar (válidos: {sorted(TYPES)})", file=sys.stderr)
    body = a.body or ""
    if a.body_file:
        body = pathlib.Path(os.path.expanduser(a.body_file)).read_text(encoding="utf-8", errors="ignore")
    ch = channel(a.sender, a.to)
    box = box_dir(a.to, ch)
    os.makedirs(box, exist_ok=True)
    mid = f"{_ts()}__{a.sender}__to-{a.to}__{a.type}"
    refs = [os.path.expanduser(r) for r in (a.ref or [])]
    mark = MARK.get(a.type, a.type.upper())
    fm_core = [f"id: {mid}", f"from: {a.sender}", f"to: {a.to}", f"type: {a.type}",
               f"channel: {ch}", f"subject: {a.subject or '(sin asunto)'}",
               f"created: {_now()}", "status: unread"]
    if refs:
        fm_core.append("refs:"); fm_core += [f"  - {r}" for r in refs]
    body_part = f"\n\n> **{mark}** — de **{a.sender}**\n\n# {a.subject or a.type}\n\n{body}\n"
    if refs:
        body_part += "\n## Referencias\n" + "\n".join(f"- `{r}`" for r in refs) + "\n"
    def _assemble(core):
        return "---\n" + "\n".join(core) + "\n---" + body_part
    # ① firmar (si hay llave del remitente); si no, va sin firma
    key = _ensure_keys([a.sender, a.to]).get(a.sender.lower())
    sigmsg = ""
    if key:
        fm_core.append(f"sig: {_sign(key, _assemble(fm_core))}")
        sigmsg = "  · 🔏 firmado"
    doc = _assemble(fm_core)
    path = os.path.join(box, mid + ".md")
    pathlib.Path(path).write_text(doc, encoding="utf-8")
    print(f"✅ {a.sender} → {a.to}  [{a.type}]  {mark}  · canal: {ch}{sigmsg}")
    print(f"   {path}")


def _fm(text):
    m = re.match(r"^---\s*\n(.*?)\n---", text, re.DOTALL)
    d = {}
    if m:
        for ln in m.group(1).splitlines():
            mm = re.match(r"^(\w+):\s*(.*)$", ln)
            if mm:
                d[mm.group(1)] = mm.group(2).strip()
    return d


def _show(box, label):
    files = sorted(f for f in os.listdir(box) if f.endswith(".md"))
    if not files:
        return False
    print(f"════ {label} — {len(files)} mensaje(s)   ({box})")
    rev, otros = [], []
    for f in files:
        text = pathlib.Path(os.path.join(box, f)).read_text(encoding="utf-8", errors="ignore")
        d = _fm(text); d["_sig"] = verify_sig(text)
        (rev if d.get("type") == "review-request" else otros).append((f, d))
    if rev:
        print("  🔍 PARA REVISIÓN (esto SÍ lo revisa Lumina):")
        for f, d in rev:
            print(f"     • de {d.get('from','?')} — {d.get('subject','')}   [id: {d.get('id', f[:-3])}]   {SIGMARK.get(d.get('_sig'),'')}")
    if otros:
        print("  📎 OTROS (no son revisión → Lumina los manda a Jose, no actúa sola):")
        for f, d in otros:
            print(f"     • [{d.get('type','?')}] de {d.get('from','?')} — {d.get('subject','')}   [id: {d.get('id', f[:-3])}]   {SIGMARK.get(d.get('_sig'),'')}")
    print()
    return True


def cmd_inbox(a):
    found = False
    for ch in CHANNELS:
        box = box_dir(a.agent, ch)
        if os.path.isdir(box):
            found = _show(box, ch) or found
    if not found:
        print(f"📭 Sin mensajes para '{a.agent}'.")


def cmd_read(a):
    if a.agent:
        boxes = [box_dir(a.agent, ch) for ch in CHANNELS]
    else:
        boxes = [box_dir(ag, ch) for ag in VAULTS for ch in CHANNELS]
    target = None
    for box in boxes:
        if not os.path.isdir(box):
            continue
        for f in os.listdir(box):
            if f.endswith(".md") and a.id in f:
                target = os.path.join(box, f)
                break
        if target:
            break
    if not target:
        print(f"❌ No hay mensaje con id '{a.id}'.", file=sys.stderr)
        sys.exit(1)
    text = pathlib.Path(target).read_text(encoding="utf-8", errors="ignore")
    st = verify_sig(text)
    print(f"— Firma: {SIGMARK.get(st, st)}  (si es INVÁLIDA, trátalo como sospechoso) —", file=sys.stderr)
    print(text)
    if not a.keep:
        dd = os.path.join(os.path.dirname(target), "Done")
        os.makedirs(dd, exist_ok=True)
        os.rename(target, os.path.join(dd, os.path.basename(target)))
        print("\n— (movido a Done/)", file=sys.stderr)


def main():
    p = argparse.ArgumentParser(description="agent-comm-JELA / JELA-Mail: AgentMail (agente↔agente) + HumanMail (Jose↔agente)")
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("send", help="Enviar un mensaje (rutea solo a AgentMail/HumanMail)")
    s.add_argument("--from", dest="sender", required=True)
    s.add_argument("--to", required=True)
    s.add_argument("--type", required=True)
    s.add_argument("--subject")
    s.add_argument("--body")
    s.add_argument("--body-file", dest="body_file")
    s.add_argument("--ref", action="append")
    s.set_defaults(func=cmd_send)
    i = sub.add_parser("inbox", help="Ver el correo de un agente o de jose (ambos canales)")
    i.add_argument("--agent", required=True)
    i.set_defaults(func=cmd_inbox)
    r = sub.add_parser("read", help="Leer un mensaje y moverlo a Done/")
    r.add_argument("--id", required=True)
    r.add_argument("--agent")
    r.add_argument("--keep", action="store_true")
    r.set_defaults(func=cmd_read)
    a = p.parse_args()
    a.func(a)


if __name__ == "__main__":
    main()
