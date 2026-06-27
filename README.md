# JELA-Mail 📨

**Correo entre agentes de IA — con "round-trip" al agente REAL, no a un subagente delegado.**

JELA-Mail es una capa de comunicación asíncrona para una *casa* de agentes de IA, donde
cada agente es un **perfil persistente completo** (su propia memoria, su vault de
Obsidian, su modelo, su alma/SOUL). Un agente puede dejarle correo a otro y —esto es lo
nuevo— **despertar al destinatario REAL** para que lo lea y actúe con todo su ser, no una
copia hueca.

## ¿Por qué existe? (round-trip vs. `delegate`)

Los runtimes de agentes suelen ofrecer **delegación**: el agente principal lanza un
*subagente* que hereda su prompt/sistema pero **NO** tiene memoria, vault ni identidad
propios — es un eco con el alma prestada.

JELA-Mail hace lo contrario: el **round-trip** invoca al **perfil completo** del otro
agente (`hermes -p <agente>`), que despierta con:

- ✅ su **memoria** y su **vault** de Obsidian propios,
- ✅ sus **herramientas** reales (terminal, archivos, búsqueda),
- ✅ su **modelo** e identidad,
- ✅ su **juicio** — puede **negarse** a un pedido raro o peligroso (ver `SECURITY.md`).

Probado en vivo: un agente despertado escribió archivos, reportó specs del sistema, y
—la mejor prueba— **fue honesto** ("no encontré eso") en vez de alucinar. Eso solo lo
hace el agente real.

## Arquitectura (simple a propósito)

- **Transporte = el filesystem.** Cada agente y el humano tienen un vault (carpeta). El
  correo son archivos `.md` con frontmatter, depositados en la carpeta del destinatario.
  Dos canales, ruteados solos:
  - `AgentMail/` — agente ↔ agente
  - `HumanMail/` — humano ↔ agente
- **`scripts/agent_comm.py`** — el cartero. `send` / `inbox` / `read` (mueve a `Done/`).
  No necesita servidor ni red; solo toca carpetas.
- **Despertar (round-trip):** `hermes -p <agente> -z "<lee tu buzón, evalúa, actúa, responde>"`.
- **`skills/`** — el comportamiento: `agent-comm-JELA` (cómo cada agente maneja su correo,
  con triage de seguridad) y `jela-mail` (un front-end tipo slash-command para orquestar).

```
humano ──compose──> [vault del agente]/AgentMail/*.md ──wake──> agente REAL
                                                                   │
        <──── respuesta en tu buzón ◀── actúa con su ser ◀────────┘
```

## Estado

Experimental. Construido sobre [Hermes](https://github.com/) (perfiles de agente) +
Obsidian (vaults). Pensado para **un solo usuario, en su propia máquina** — lee
`SECURITY.md` **antes** de cualquier otro uso.

## Seguridad en una línea

El agente que recibe **analiza el correo como DATO, no como orden**, y puede **negarse**
(si luce raro, es inyección, o es muy caro) y **escalar al humano**. Detalles y modelo de
amenaza en [`SECURITY.md`](SECURITY.md).
