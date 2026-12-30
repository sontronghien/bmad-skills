#!/usr/bin/env python3
"""A stand-in for tickets.py: answers status/next/find from the JSON file named by FAKE_BOARD."""

import json
import os
import sys

board = json.load(open(os.environ["FAKE_BOARD"]))
cmd = sys.argv[1]
if cmd == "status":
    print(json.dumps(board["status"]))
elif cmd == "next":
    print(json.dumps(board["next"]))
elif cmd == "find":
    print(json.dumps(board["find"][sys.argv[3]]))
else:
    print(f"unknown command {cmd}", file=sys.stderr)
    sys.exit(1)
