#!/usr/bin/python3
"""righthand ask "question"  - ask the local assistant (LLM + tools). Add --no-actions to forbid it changing anything."""
import json
import sys
import urllib.request

args = [a for a in sys.argv[1:] if a != "--no-actions"]
if not args:
    sys.exit('usage: righthand ask "question" [--no-actions]')
body = {"prompt": " ".join(args), "actions": "--no-actions" not in sys.argv}
req = urllib.request.Request("http://127.0.0.1:8753/ask", data=json.dumps(body).encode(), headers={"Content-Type": "application/json"})
try:
    with urllib.request.urlopen(req, timeout=600) as r:
        out = json.load(r)
except OSError as e:
    sys.exit(f"Righthand agent is not reachable on 127.0.0.1:8753: {e}")
for s in out.get("steps", []):
    print(f"  [{s['tool']} {json.dumps(s['args'], ensure_ascii=False)}]", file=sys.stderr)
print(out.get("answer") or out.get("error") or "")
