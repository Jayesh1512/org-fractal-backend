#!/usr/bin/env python3
"""Sleep fixture: reads stdin to EOF, then sleeps past any sane deadline.

The runner must SIGTERM it and report TIMEOUT, not hang.
"""
import json
import sys
import time

sys.stdin.read()
time.sleep(30)
print(json.dumps({
    "contract": "1.0",
    "callId": "too-late",
    "status": "ok",
    "output": {},
}))
