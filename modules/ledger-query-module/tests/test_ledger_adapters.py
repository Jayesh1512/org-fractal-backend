#!/usr/bin/env python3
"""The dual-adapter contract: JsonlLedger and AgentLedgerStore must agree.

Copied per module -- modules never import each other. Three checks:

1. importing adapters.py never imports the agent-ledger SDK (the lazy-import
   rule that keeps conform and the default mode stdlib-only);
2. the env selection rule picks the right adapter;
3. the SAME append scenario through both adapters produces the same reads.

Check 3 skips when the SDK is not installed, so the default stdlib-only
mode stays green. Run the suite in a venv with requirements-agentledger.txt
installed to prove the SDK path for real.
"""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from importlib.util import find_spec

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

import adapters  # noqa: E402

SDK_INSTALLED = find_spec("agent_ledger") is not None

SCENARIO = [
    {"ts": "2026-01-01T00:00:00.000Z", "type": "task.created",
     "taskId": "t1", "title": "Write the spec"},
    {"ts": "2026-01-02T00:00:00.000Z", "type": "task.assigned",
     "taskId": "t1", "assignee": "u1"},
    {"ts": "2026-01-03T00:00:00.000Z", "type": "task.progress_changed",
     "taskId": "t1", "progress": 40},
]


class NoSideEffectImport(unittest.TestCase):
    def test_importing_adapters_never_imports_the_sdk(self):
        """The SDK import is lazy: the default mode needs no install."""
        # A subprocess, not a sys.modules check: earlier tests in this file
        # legitimately import the SDK, and suites must pass in any order.
        code = ("import sys\n"
                "import adapters\n"
                "sys.exit(1 if 'agent_ledger' in sys.modules else 0)\n")
        src = os.path.join(os.path.dirname(__file__), "..", "src")
        done = subprocess.run([sys.executable, "-c", code], cwd=src,
                              capture_output=True, timeout=60)
        self.assertEqual(done.returncode, 0,
                         "importing adapters pulled in the agent-ledger SDK")


class Selection(unittest.TestCase):
    def test_default_env_selects_jsonl(self):
        self.assertIsInstance(adapters.make_ledger({}), adapters.JsonlLedger)

    def test_ledger_backend_agentledger_selects_sdk_store(self):
        with tempfile.TemporaryDirectory() as tmp:
            ledger = adapters.make_ledger({
                "LEDGER_BACKEND": "agentledger",
                "LEDGER_SQLITE_PATH": os.path.join(tmp, "ledger.sqlite"),
            })
        self.assertIsInstance(ledger, adapters.AgentLedgerStore)

    def test_any_other_backend_selects_jsonl(self):
        self.assertIsInstance(adapters.make_ledger({"LEDGER_BACKEND": "jsonl"}),
                              adapters.JsonlLedger)


class DualAdapterContract(unittest.TestCase):
    """The SAME scenario through both adapters reads back the same."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.jsonl_path = os.path.join(self._tmp.name, "ledger.jsonl")
        self.jsonl = adapters.JsonlLedger(self.jsonl_path)
        self.sdk = adapters.AgentLedgerStore(
            os.path.join(self._tmp.name, "ledger.sqlite"))

    def replay(self, ledger):
        """Append the scenario through the adapter that can write.

        This module's JsonlLedger is read-only on purpose, so the JSONL side
        of the contract is written the way the writer modules write it: one
        JSON object per line, append-only, oldest last.
        """
        if hasattr(ledger, "append"):
            for event in SCENARIO:
                ledger.append(event)
        else:
            with open(self.jsonl_path, "a", encoding="utf-8") as handle:
                for event in SCENARIO:
                    handle.write(json.dumps(event, separators=(",", ":"),
                                            sort_keys=True) + "\n")
        return ledger.events()

    @unittest.skipUnless(SDK_INSTALLED, "agent-ledger SDK not installed")
    def test_same_scenario_same_reads(self):
        from_jsonl = self.replay(self.jsonl)
        from_sdk = self.replay(self.sdk)
        self.assertEqual(from_sdk, from_jsonl)
        self.assertEqual(len(from_sdk), len(SCENARIO))
        self.assertEqual(from_sdk[0]["type"], "task.created")
        self.assertEqual(from_sdk[2]["progress"], 40)

    @unittest.skipUnless(SDK_INSTALLED, "agent-ledger SDK not installed")
    def test_batch_matches_single_appends(self):
        before = self.replay(self.jsonl)
        self.sdk.append_batch(list(SCENARIO))
        self.assertEqual(self.sdk.events(), before)

    @unittest.skipUnless(SDK_INSTALLED, "agent-ledger SDK not installed")
    def test_empty_sdk_ledger_reads_empty(self):
        empty = adapters.AgentLedgerStore(os.path.join(self._tmp.name, "empty.sqlite"))
        self.assertEqual(empty.events(), [])


if __name__ == "__main__":
    unittest.main()
