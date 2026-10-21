"""Managed SessionStart / UserPromptSubmit hook of the e2e policy: records what each session got.

Writes one JSON line per event to $CRG_E2E_LOG (set by the e2e baseline profile's env).
Test only: the e2e policy runs it from this user-writable folder.
"""
import datetime
import json
import os
import sys

data = json.load(sys.stdin)
rec = {
    "time": datetime.datetime.now().isoformat(timespec="seconds"),
    "event": data.get("hook_event_name"),
    "session_id": data.get("session_id"),
    "cwd": data.get("cwd"),
    "model": data.get("model"),
    "permission_mode": data.get("permission_mode"),
    "effort": (data.get("effort") or {}).get("level") if isinstance(data.get("effort"), dict) else data.get("effort"),
    "env": {k: v for k, v in os.environ.items()
            if k.startswith(("CRG_", "ANTHROPIC_MODEL", "CLAUDE_EFFORT", "DISABLE_TELEMETRY"))},
}
log = os.environ.get("CRG_E2E_LOG")
if log:
    os.makedirs(os.path.dirname(log), exist_ok=True)
    with open(log, "a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")
