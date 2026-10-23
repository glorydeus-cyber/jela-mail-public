"""Pone hub_host en el jela-mail.json de la finca (lo leen su poller y finca-snapshot).

Uso: python _hub_host.py <host>. Lo llama plan-b-hub.ps1. Va en Python y no en PowerShell
porque Set-Content de PowerShell 5 escribe con BOM y json.load lo rechaza.
"""
import json
import sys

RUTA = r"C:\Users\agente\.jela-state\jela-mail.json"

host = sys.argv[1]
with open(RUTA, encoding="utf-8") as f:
    d = json.load(f)
d["hub_host"] = host
with open(RUTA, "w", encoding="utf-8") as f:
    json.dump(d, f, indent=2, ensure_ascii=False)
print("hub_host =", host)
