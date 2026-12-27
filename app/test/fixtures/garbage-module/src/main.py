#!/usr/bin/env python3
"""Garbage fixture: answers with anything but an envelope, and exits 0.

Per the contract the envelope, not the exit code, is authoritative: exit 0
with no envelope is still a crash.
"""
import sys

sys.stdin.read()
print("<html>this is not the envelope you are looking for</html>")
sys.exit(0)
