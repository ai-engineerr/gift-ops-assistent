"""Ask the running service a question from the terminal: python ask.py SESSION "question" """
import json
import sys
import textwrap
import urllib.request

sys.stdout.reconfigure(encoding="utf-8")
session, message = sys.argv[1:3]
body = json.dumps({"session_id": session, "message": message}).encode()
req = urllib.request.Request("http://localhost:8000/chat", body, {"Content-Type": "application/json"})
out = json.load(urllib.request.urlopen(req, timeout=300))
for c in out["tool_calls"]:
    print("tool  ", c["name"], json.dumps(c["arguments"]), "ok" if c["ok"] else "error: " + c["result"]["error"])
print()
for line in out["answer"].splitlines():
    print(textwrap.fill(line, 100, subsequent_indent="  " if line.lstrip().startswith("-") else ""))
