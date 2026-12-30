#!/usr/bin/env python3
"""A stand-in for `claude -p --output-format stream-json`: FAKE_SCENARIO picks how the session ends."""

import json
import os
import sys
import time

scenario = os.environ.get("FAKE_SCENARIO", "ok")
prompt = sys.stdin.read()
resumed = "--resume" in sys.argv


def emit(event):
    print(json.dumps(event), flush=True)


if scenario == "not_claude":
    print("usage: othercli [options]", flush=True)
    sys.exit(1)

emit({"type": "system", "subtype": "init", "session_id": "sess-1"})
emit({"type": "assistant", "session_id": "sess-1",
      "message": {"usage": {"input_tokens": 100, "output_tokens": 50, "cache_read_input_tokens": 1000}}})

if scenario == "ok":
    emit({"type": "result", "subtype": "success", "is_error": False, "result": f"done: {prompt.strip()}",
          "session_id": "sess-1", "total_cost_usd": 0.12})
elif scenario == "stall":
    time.sleep(30)
elif scenario == "burn":
    emit({"type": "assistant", "session_id": "sess-1", "message": {"usage": {"output_tokens": 10_000_000}}})
    time.sleep(30)
elif scenario == "error":
    emit({"type": "result", "subtype": "error_during_execution", "is_error": True, "result": "boom",
          "session_id": "sess-1"})
elif scenario == "session_limit":
    emit({"type": "result", "subtype": "success", "is_error": True,
          "result": "You've hit your session limit · resets 3am", "session_id": "sess-1"})
elif scenario == "credits":
    emit({"type": "result", "subtype": "success", "is_error": True,
          "result": "You're out of usage credits. Run /usage-credits to keep using it", "session_id": "sess-1"})
elif scenario == "blocks":
    for _ in range(3):
        emit({"type": "assistant", "session_id": "sess-1",
              "message": {"id": "msg-2", "usage": {"input_tokens": 10, "output_tokens": 5}}})
    emit({"type": "result", "subtype": "success", "is_error": False, "result": "ok", "session_id": "sess-1"})
elif scenario == "decide":
    body = 'Settled.\n```json\n[{"point": "seller?", "options": ["a", "b"], "chosen": "a", "why": "PRD", ' \
           '"sources": ["prd.md#3"], "reserved": false}]\n```\n'
    emit({"type": "result", "subtype": "success", "is_error": False, "result": body, "session_id": "sess-1"})
elif scenario == "argv":
    emit({"type": "result", "subtype": "success", "is_error": False, "result": json.dumps(sys.argv[1:]),
          "session_id": "sess-1"})
elif scenario == "env":
    emit({"type": "result", "subtype": "success", "is_error": False, "result": os.environ.get("BMAD_UNATTENDED", ""),
          "session_id": "sess-1"})
