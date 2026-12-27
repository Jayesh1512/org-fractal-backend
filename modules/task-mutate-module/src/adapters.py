"""Concrete implementations of the ports.

Spec: spec/CONVENTIONS.md section 7. This is the only layer allowed to touch the
network, the disk, or the clock -- and therefore the only layer whose behaviour has
to match `effects` in lego.json. Keep it thin: parse and translate, do not decide.

The default ledger adapter is a JSON-file-backed append-only event store so
this module runs with the standard library alone. The real agent-ledger SDK
ships as a SECOND adapter, AgentLedgerStore below, selected by env:
context.env LEDGER_BACKEND=agentledger picks it, anything else keeps the
stdlib JSONL store. Both satisfy LedgerPort in ports.py and nothing else in
the module changes. The SDK import is lazy -- it happens inside
AgentLedgerStore's methods -- so importing this file never needs the SDK.
"""
from __future__ import annotations

import asyncio
import datetime
import json
import os
import secrets
import time

from errors import LegoError

DEFAULT_LEDGER_PATH = "./data/ledger.jsonl"


class SystemClock:
    """The real clock. Tests pass a FakeClock instead."""

    def now_iso(self) -> str:
        return (datetime.datetime.now(datetime.timezone.utc)
                .isoformat(timespec="milliseconds").replace("+00:00", "Z"))


class FakeClock:
    """A clock frozen at a chosen instant. Ships so tests do not reach for patching."""

    def __init__(self, fixed: str = "2026-01-01T00:00:00.000Z"):
        self.fixed = fixed

    def now_iso(self) -> str:
        return self.fixed


class TimeOrderedIds:
    """Task ids in UUIDv7 shape: 48 bits of unix milliseconds, then random bits.

    Time-ordered, so sorting ids sorts tasks by creation time. The random tail
    keeps two ids minted in the same millisecond apart.
    """

    def new_task_id(self) -> str:
        ms = time.time_ns() // 1_000_000
        rand = secrets.token_bytes(10)  # 80 random bits: 12 for rand_a, 62+ for rand_b
        rand_a = int.from_bytes(rand[0:2], "big") & 0x0FFF
        rand_b = int.from_bytes(rand[2:10], "big")
        value = (ms & 0xFFFF_FFFF_FFFF) << 80
        value |= 0x7 << 76                    # version 7
        value |= rand_a << 64
        value |= 0b10 << 62                   # RFC 4122 variant
        value |= rand_b & ((1 << 62) - 1)
        h = f"{value:032x}"
        return f"{h[0:8]}-{h[8:12]}-{h[12:16]}-{h[16:20]}-{h[20:32]}"


class JsonlLedger:
    """Append-only event store, one JSON object per line.

    The path comes from context.env.LEDGER_PATH so the app decides where the
    ledger lives; it defaults to ./data/ledger.jsonl under the process cwd.
    Existing lines are never edited or removed -- append is the only write.

    This class is also the selection point between the two LedgerPort
    adapters, so main.py's fixed construction keeps working: with
    LEDGER_BACKEND=agentledger in the environment it yields an
    AgentLedgerStore instead. Absent or any other value, the stdlib JSONL
    store, unchanged. Apps that hold the env dict can call make_ledger(env).
    """

    def __new__(cls, path: str = DEFAULT_LEDGER_PATH):
        # The runner starts this module with exactly the context.env allowlist
        # as its process env, so the process env is where a fixed constructor
        # call sees LEDGER_BACKEND. No default behaviour change: the variable
        # is absent in every existing deployment.
        if os.environ.get("LEDGER_BACKEND", "") == AGENTLEDGER_BACKEND:
            return AgentLedgerStore(
                os.environ.get("LEDGER_SQLITE_PATH", DEFAULT_LEDGER_SQLITE_PATH))
        return super().__new__(cls)

    def __init__(self, path: str = DEFAULT_LEDGER_PATH):
        self._path = path

    def append(self, event: dict) -> None:
        directory = os.path.dirname(self._path)
        if directory:
            os.makedirs(directory, exist_ok=True)
        line = json.dumps(event, separators=(",", ":"), sort_keys=True)
        with open(self._path, "a", encoding="utf-8") as handle:
            handle.write(line + "\n")

    def events(self) -> list:
        if not os.path.exists(self._path):
            return []
        out = []
        with open(self._path, "r", encoding="utf-8") as handle:
            for number, line in enumerate(handle, start=1):
                line = line.strip()
                if not line:
                    continue
                try:
                    out.append(json.loads(line))
                except json.JSONDecodeError as err:
                    # A torn or corrupt line is a bug in whoever wrote the ledger.
                    # Say so instead of silently skipping facts.
                    raise LegoError(
                        "INTERNAL",
                        f"ledger line {number} is not JSON: {err}",
                        retryable=False)
        return out


# ---------------------------------------------------------------------------
# Opt-in agent-ledger SDK adapter.
#
# The compforge/agent-ledger SDK (MIT) is the second LedgerPort
# implementation. Tested against compforge-agent-ledger 0.2.0 at commit
# 60420820fe4a09fcd968538418ac1e2f74acd899; exact pins live in
# requirements-agentledger.txt. Every SDK import happens inside these
# methods, never at module load, so the default mode stays stdlib-only.

AGENTLEDGER_BACKEND = "agentledger"
DEFAULT_LEDGER_SQLITE_PATH = "./data/ledger.sqlite"

# One ledger file equivalent == one lane: the SQLite database IS the ledger,
# and all of this module's events sit on one dedicated lane inside it.
_LANE_SESSION = "org-fractal"
_LANE_RUN = "main"
_LANE_NAME = "main"

# Actor identity: stable per module, resolved by key across restarts.
_ACTOR_KEY = "orgmap.task-mutate"


def _agent_ledger_sdk():
    """Import the SDK on first use, with a deployer-actionable error."""
    try:
        import agent_ledger  # noqa: F401 - the import itself is the check
        return agent_ledger
    except ImportError as err:
        raise LegoError(
            "SOURCE_UNAVAILABLE",
            "LEDGER_BACKEND=agentledger but the agent-ledger SDK is not "
            "installed; install requirements-agentledger.txt from this module",
            retryable=False) from err


class AgentLedgerStore:
    """LedgerPort on top of the agent-ledger SDK's SqlEventStore over SQLite.

    The mapping, one org event = one SDK Event on the dedicated lane:

    - The whole org event JSON is the Event payload, unchanged, so reads
      return exactly what JsonlLedger would return.
    - The Event type is "lane.org.fractal/<org type>". The SDK validates its
      own subject prefix ("lane."), so a plain "org.fractal/<type>" does not
      validate; the org namespace survives after the required prefix.
    - The org event's "ts" (RFC 3339) becomes the Event's occurred_at; an
      event without a parseable ts gets the SDK commit time.
    - append = one SDK append with expected_last_seq set to the lane head
      the same call just read. The SDK's lane-local optimistic concurrency
      replaces the file-level O_APPEND of JsonlLedger: a writer that raced
      gets a retryable LEDGER_CONFLICT error instead of a silent interleave.
    - read = one SDK read_lane from seq 0: payloads in seq order, oldest
      first, like JsonlLedger.events(). A lane that does not exist yet is an
      empty ledger.

    The SDK is async and engines are bound to one event loop, while this
    module runs one op per process; so every call owns one engine inside one
    asyncio.run and disposes it before returning.
    """

    def __init__(self, db_path: str = DEFAULT_LEDGER_SQLITE_PATH,
                 actor_key: str = _ACTOR_KEY):
        self._db_path = db_path
        self._actor_key = actor_key

    # -- the port, sync over async --

    def append(self, event: dict) -> None:
        """Add one event at the end of the ledger. Nothing else may write."""
        self._run_batch([event])

    def append_batch(self, events: list) -> None:
        """Add events in order as one atomic SDK batch."""
        self._run_batch(events)

    def events(self) -> list:
        """All events in append order. Oldest first."""
        return asyncio.run(self._read_payloads())

    # -- internals --

    def _run_batch(self, events: list) -> None:
        if not events:
            return
        asyncio.run(self._append_payloads(events))

    async def _open(self):
        """One engine, one initialized store, the module lane. Lazy imports."""
        sdk = _agent_ledger_sdk()
        try:
            from sqlalchemy.ext.asyncio import create_async_engine
            from sqlalchemy.pool import NullPool

            from agent_ledger.models import Actor, Lane, new_id
            from agent_ledger.stores.sql import SqlEventStore
        except ImportError as err:
            raise LegoError(
                "SOURCE_UNAVAILABLE",
                "the agent-ledger SDK is installed without its sql extra; "
                "install requirements-agentledger.txt from this module",
                retryable=False) from err

        directory = os.path.dirname(self._db_path)
        if directory:
            os.makedirs(directory, exist_ok=True)
        base = "sqlite+aiosqlite:///"
        url = base + self._db_path if os.path.isabs(self._db_path) else base + "/" + self._db_path
        engine = create_async_engine(url, poolclass=NullPool)
        store = SqlEventStore(engine)
        await store.initialize()

        actor = await store.ensure_actor(Actor(type="module", key=self._actor_key))
        lane = await store.find_lane(_LANE_SESSION, _LANE_RUN, _LANE_NAME)
        if lane is None:
            lane = Lane(session_id=_LANE_SESSION, run_id=_LANE_RUN, name=_LANE_NAME)
            try:
                await store.create_lane(lane)
            except sdk.errors.EntityConflict:
                # Another writer created the lane first; that is fine.
                lane = await store.find_lane(_LANE_SESSION, _LANE_RUN, _LANE_NAME)
        return sdk, store, engine, lane.id, actor.id, new_id

    async def _append_payloads(self, events: list) -> None:
        sdk, store, engine, lane_id, actor_id, new_id = await self._open()
        try:
            proposed = [sdk.models.ProposedEvent(
                lane_id=lane_id,
                subject_id=lane_id,
                event_type=f"lane.org.fractal/{event.get('type', 'unknown')}",
                actor_id=actor_id,
                occurred_at=self._occurred_at(event, sdk),
                payload=dict(event),
            ) for event in events]
            head = await self._head(store, lane_id)
            try:
                await store.append(lane_id, head, new_id(), proposed)
            except sdk.errors.LaneConflict as err:
                raise LegoError(
                    "LEDGER_CONFLICT",
                    "the lane advanced since the head was read; retry the append",
                    retryable=True) from err
        except sdk.errors.AgentLedgerError as err:
            raise LegoError(
                "INTERNAL",
                f"agent-ledger store rejected the append: {err}",
                retryable=False) from err
        finally:
            await engine.dispose()

    async def _read_payloads(self) -> list:
        sdk, store, engine, lane_id, _, _ = await self._open()
        try:
            out = []
            async for stored in store.read_lane(lane_id, 0):
                out.append(dict(stored.payload))
            return out
        except sdk.errors.AgentLedgerError as err:
            raise LegoError(
                "INTERNAL",
                f"agent-ledger store read failed: {err}",
                retryable=False) from err
        finally:
            await engine.dispose()

    @staticmethod
    async def _head(store, lane_id: str) -> int:
        """The lane's current last_seq: 0 before the first event."""
        lane = await store.find_lane(_LANE_SESSION, _LANE_RUN, _LANE_NAME)
        return lane.last_seq if lane is not None else 0

    @staticmethod
    def _occurred_at(event: dict, sdk) -> datetime.datetime:
        ts = event.get("ts")
        if isinstance(ts, str):
            try:
                parsed = datetime.datetime.fromisoformat(ts.replace("Z", "+00:00"))
                if parsed.tzinfo is not None:
                    return parsed
            except ValueError:
                pass
        return sdk.models.utc_now()


def make_ledger(env: dict):
    """The selection rule, from an env dict (the request's context.env).

    LEDGER_BACKEND=agentledger selects AgentLedgerStore over SQLite at
    LEDGER_SQLITE_PATH (default ./data/ledger.sqlite). Anything else, or a
    missing variable, selects JsonlLedger at LEDGER_PATH as before.
    """
    if env.get("LEDGER_BACKEND", "") == AGENTLEDGER_BACKEND:
        return AgentLedgerStore(env.get("LEDGER_SQLITE_PATH", DEFAULT_LEDGER_SQLITE_PATH))
    return JsonlLedger(env.get("LEDGER_PATH", DEFAULT_LEDGER_PATH))
