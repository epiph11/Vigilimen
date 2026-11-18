#!/usr/bin/env python3
"""
CONV-001 collector — OPC UA to TimescaleDB at 1 Hz.

    python3 plant/historian/collector.py

Three decisions carry this file, and each of them is a mistake that a
historian makes silently.

1. THE SAMPLE IS STAMPED AT THE SOURCE, NOT AT THE INSERT.
   Every read returns a DataValue, and the DataValue carries the server's
   SourceTimestamp. Using `now()` at insert time instead looks identical on
   a healthy day and is wrong on exactly the days that matter: a collector
   that stalls for forty seconds and then flushes writes forty samples that
   all claim to be from the moment the queue drained. The trend then shows
   a vertical wall of data where the plant was actually unobserved.

2. QUALITY IS CARRIED, NOT DISCARDED.
   StatusCode maps to the OPC UA convention the schema stores: 192 Good,
   64 Uncertain, 0 Bad. A collector that throws quality away turns "the
   transmitter was disconnected" into "the temperature was 0 degrees", and
   S13's maintenance model will cheerfully learn from it.

3. READING IS THE ONLY THING THIS PROCESS DOES, BUT NOT THE ONLY THING IT MAY DO.
   It authenticates as `historian`, and the code never writes a node. That is
   a property of THIS CODE, not of the account: both accounts hold the same
   role and any authenticated session can write StartCommand, StopCommand and
   the Fault* tags (ADR-017). A compromised collector can therefore start the
   conveyor. An earlier version of this comment said the account could write
   nothing; that was wrong.
"""

from __future__ import annotations

import asyncio
import os
import signal
import sys
from datetime import datetime, timezone

from asyncua import Client, ua

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "pki"))   # in the image opcuapki.py sits beside this file
import opcuapki                       # noqa: E402  (ADR-023 point 7)
from engine import build_conv001   # plant/alarms/engine.py, copied next to this file
import store                       # plant/alarms/store.py, copied next to this file

try:
    import psycopg
except ImportError:                                        # pragma: no cover
    print("psycopg 3 is required:  pip install 'psycopg[binary]'", file=sys.stderr)
    raise

# ---------------------------------------------------------------------------
# Configuration — environment only. Nothing here is read from a file, so
# there is no path on which a credential can be committed (FF-03).
# ---------------------------------------------------------------------------

OPCUA_URL = os.environ.get("VIGILIMEN_OPCUA_URL", "opc.tcp://127.0.0.1:14840/vigilimen/conv001/")
OPCUA_USER = os.environ.get("VIGILIMEN_OPCUA_USER", "historian")
OPCUA_PASSWORD = os.environ.get("VIGILIMEN_OPCUA_PASSWORD", "h1st0r1an-demo")
PGDSN = os.environ.get("VIGILIMEN_PGDSN", "postgresql://vigilimen:vigilimen-local-only@127.0.0.1:15432/vigilimen")
PERIOD_S = float(os.environ.get("VIGILIMEN_PERIOD_S", "1.0"))
# Alarm state in the database (ADR-019). OFF by default: the table only exists on
# a volume that has had migrations/001_alarm_state.sql applied, and the default
# must keep working on the volume that existed before it.
PERSIST_ALARMS = os.environ.get("VIGILIMEN_ALARM_PERSIST", "off").strip().lower() in ("1", "on", "true", "yes")

# ---------------------------------------------------------------------------
# The name map.
#
# The OPC UA browse name and the historian tag_id are NOT the same string,
# and pretending they are is how a historian acquires two names for one
# measurement. `MotorCurrent_A` on the wire is `CONV001.Current_A` in the
# database, because the database prefixes by asset and the address space
# already expresses the asset through its hierarchy.
#
# The map is explicit and it is the ONLY place the translation happens. A
# collector that derives the tag_id with string manipulation works until the
# first tag that does not follow the pattern, and then fails quietly on that
# one tag.
# ---------------------------------------------------------------------------

TAG_MAP: dict[str, str] = {
    "Running":        "CONV001.Running",
    "SafetyTripped":  "CONV001.SafetyTripped",
    "BeltSpeed_mps":  "CONV001.Speed_mps",
    "Load_tph":       "CONV001.Load_tph",
    "BearingTemp_C":  "CONV001.BearingTemp_C",
    "Vibration_mms":  "CONV001.Vibration_mms",
    "MotorCurrent_A": "CONV001.Current_A",
}

INSERT = "INSERT INTO sample (ts, tag_id, value, quality) VALUES (%s, %s, %s, %s)"
INSERT_ALARM = ("INSERT INTO alarm_event (ts, tag_id, condition, from_state, to_state, priority, actor, note) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s, %s)")


class AlarmFeed:
    """Feeds each 1 Hz sample to the ISA-18.2 engine and persists transitions.

    The engine's clock is the SAMPLE's source timestamp, not wall time, for
    the same reason as decision 1 above. Alarm latency is therefore measured
    from when the plant produced the value.

    Speed alarms are gated: LO/LO_LO on belt speed are arithmetic, not news,
    while the belt is stopped or still ramping, so they are evaluated only once
    the belt has been up to speed since the last start ("armed"). Without this
    every Start raises a LO_LO. A stopped belt feeds a nominal value so any
    standing speed alarm clears rather than hanging forever.

    STATE. With persist=False it lives in memory only: a restart forgets an
    ACKED alarm still in condition and re-raises it as a NEW UNACK, which
    discards the acknowledgement and writes a second NORMAL->UNACK into a
    history that is supposed to be a record. With persist=True (ADR-019) the
    engine's state is loaded at start and every change is saved in the SAME
    transaction as the events that explain it.
    """

    NOMINAL_SPEED = 2.5
    ARM_AT = 2.1                       # LO limit 2.0 + deadband, with margin

    def __init__(self, persist: bool = False) -> None:
        self.engine = build_conv001()
        self.flushed = 0
        self.armed = False
        self.persist = persist
        self.restored = False
        self.saved: dict = {}          # what the database holds, as of the last commit

    def restore(self, conn) -> None:
        """Load saved state once per process. A reconnect after a database blip
        must NOT reload: the in-memory state is newer than the table."""
        if not self.persist or self.restored:
            return
        try:
            with conn.cursor() as cur:
                rows = store.load(cur)
            conn.commit()
        except psycopg.errors.UndefinedTable:
            conn.rollback()
            raise RuntimeError(store.MIGRATION_HINT) from None
        n = self.engine.restore(rows)
        # Baseline = the restored state, so alarms that have no row are not
        # written back as NORMAL on the first cycle.
        self.saved = self.engine.snapshot()
        self.restored = True
        active = [(a.tag_id, a.condition, a.state.value) for a in self.engine.active()]
        print(f"alarms: restored {n} saved state(s); active: {active or 'none'}", flush=True)

    def dirty(self) -> dict:
        return store.changed(self.saved, self.engine.snapshot()) if self.persist else {}

    def committed(self, mark: int, saved_rows: dict) -> None:
        """Called only after the transaction committed."""
        self.flushed = mark
        self.saved.update(saved_rows)

    def feed(self, values: dict[str, float], ts: datetime) -> None:
        running = values.get("CONV001.Running", 0.0) >= 0.5
        speed = values.get("CONV001.Speed_mps")
        if not running:
            self.armed = False
        elif speed is not None and speed >= self.ARM_AT:
            self.armed = True
        for tag_id, v in values.items():
            if tag_id == "CONV001.Speed_mps":
                v = speed if self.armed else self.NOMINAL_SPEED
            self.engine.evaluate(tag_id, v, ts)
        self.engine.unshelve_expired(ts)

    def pending(self) -> tuple[list[tuple], int]:
        """Events not yet committed, and the mark to pass to committed().

        The mark is NOT advanced here. It used to be, which meant a failed insert
        lost the events for good: the transition had happened, the history never
        heard of it, and nothing would ever say so.
        """
        ev = self.engine.events[self.flushed:]
        return ([(e.ts, e.tag_id, e.condition, e.from_state.value, e.to_state.value,
                  int(e.priority), e.actor, e.note) for e in ev], len(self.engine.events))


def quality_of(status: ua.StatusCode | None) -> int:
    """OPC UA StatusCode to the schema's smallint.

    The severity lives in the top two bits of the 32-bit code: 00 Good,
    01 Uncertain, 10/11 Bad. Anything unrecognised is treated as Bad, which
    is the only safe default — an unknown status assumed Good is a lie the
    database cannot later detect.
    """
    if status is None:
        return 0
    try:
        v = int(status.value)
    except Exception:
        return 0
    severity = (v >> 30) & 0b11
    return {0: 192, 1: 64}.get(severity, 0)


def value_of(v) -> float | None:
    """Everything becomes a double, because `sample.value` is one column.

    Booleans become 1.0 and 0.0. A separate table per datatype is the
    textbook answer and it makes every cross-tag query a join; one column
    of double precision is what every real historian does, and the cost is
    that a boolean loses its type on the way in. The tag dictionary carries
    that knowledge instead.
    """
    if v is None:
        return None
    if isinstance(v, bool):
        return 1.0 if v else 0.0
    if isinstance(v, (int, float)):
        return float(v)
    return None


async def resolve(client: Client) -> list[tuple[str, object]]:
    """Walk the ISA-95 path once and hold the node objects.

    Browsing by path on every cycle would be correct and would put five
    extra round trips per second on a link that, on a real site, is the
    slowest thing in the architecture.
    """
    ns = await client.get_namespace_index("urn:vigilimen:plant:conv001")
    root = client.nodes.objects
    for name in ("Enterprise", "PilbaraSite", "ProcessingArea", "ConveyingCell", "CONV001"):
        root = await root.get_child(f"{ns}:{name}")

    out: list[tuple[str, object]] = []
    for browse, tag_id in TAG_MAP.items():
        out.append((tag_id, await root.get_child(f"{ns}:{browse}")))
    return out


async def cycle(client: Client, nodes, conn, feed: AlarmFeed) -> int:
    """One acquisition. Returns the number of rows written."""
    # read_data_value on each node rather than read_value: the DataValue is
    # the whole point (see decisions 1 and 2 at the top of this file).
    rows = []
    values: dict[str, float] = {}
    sample_ts = None
    for tag_id, node in nodes:
        # raise_on_bad_status=False: a Bad reading is DATA (stored with quality 0), not an exception.
        # With the default, a mirror reporting BadNoCommunication would send the collector into its
        # reconnect loop and the historian would show a gap instead of a Bad-quality row.
        dv = await node.read_data_value(raise_on_bad_status=False)
        ts = dv.SourceTimestamp or dv.ServerTimestamp or datetime.now(timezone.utc)
        if ts.tzinfo is None:
            # asyncua returns naive UTC in some paths. Stamping it as local
            # time here would put the whole history an hour out for half the
            # year in any DST zone — ADR-010 exists because of exactly this.
            ts = ts.replace(tzinfo=timezone.utc)
        val, q = value_of(dv.Value.Value), quality_of(dv.StatusCode)
        rows.append((ts, tag_id, val, q))
        sample_ts = max(sample_ts, ts) if sample_ts else ts
        # Only GOOD numeric values reach the alarm engine: a Bad reading is a
        # data-quality problem, not a process excursion.
        if val is not None and q == 192:
            values[tag_id] = val

    feed.feed(values, sample_ts)
    alarm_rows, mark = feed.pending()
    dirty = feed.dirty()
    with conn.cursor() as cur:
        cur.executemany(INSERT, rows)
        if alarm_rows:
            cur.executemany(INSERT_ALARM, alarm_rows)
        if dirty:
            store.save(cur, dirty, datetime.now(timezone.utc))
    conn.commit()
    # Only after the commit: samples, events and state became durable together.
    feed.committed(mark, dirty)
    for r in alarm_rows:
        print(f"alarm: {r[1]} {r[2]} {r[3]}->{r[4]} P{r[5]}", flush=True)
    return len(rows)


async def main() -> int:
    stop = asyncio.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            asyncio.get_running_loop().add_signal_handler(sig, stop.set)
        except NotImplementedError:                        # pragma: no cover
            pass

    written = 0
    feed = AlarmFeed(persist=PERSIST_ALARMS)
    while not stop.is_set():
        try:
            conn = psycopg.connect(PGDSN)
            feed.restore(conn)
            # set_user/set_password BEFORE connect (make_client does both). `async with Client(url)`
            # calls __aenter__, which connects anonymously before any
            # credential is set — a mistake that presents as "the server
            # accepts anonymous sessions" when it does not.
            # Sign and Encrypt with the collector's own certificate, pinned to opcua-sup's (ADR-023 point 7).
            client = await opcuapki.make_client(OPCUA_URL, "collector", "opcua-sup", OPCUA_USER, OPCUA_PASSWORD, timeout=4)
            await client.connect()
            try:
                nodes = await resolve(client)
                print(f"collector: {len(nodes)} tags at {1 / PERIOD_S:.0f} Hz -> {PGDSN.split('@')[-1]}"
                      f" (alarm state persistence: {'on' if PERSIST_ALARMS else 'off'})", flush=True)
                next_at = asyncio.get_running_loop().time()
                while not stop.is_set():
                    written += await cycle(client, nodes, conn, feed)
                    if written % 600 == 0:
                        print(f"collector: {written} samples written", flush=True)
                    # Fixed-rate, not fixed-delay. Sleeping a constant period
                    # after a cycle that took 120 ms produces a 1.12 s
                    # interval, and the historian's idea of "1 Hz" drifts
                    # about two minutes a day.
                    next_at += PERIOD_S
                    delay = next_at - asyncio.get_running_loop().time()
                    if delay < 0:
                        next_at = asyncio.get_running_loop().time()
                        delay = 0
                    try:
                        await asyncio.wait_for(stop.wait(), timeout=delay)
                    except asyncio.TimeoutError:
                        pass
            finally:
                await client.disconnect()
                conn.close()
        except Exception as e:                             # noqa: BLE001
            # Reconnect rather than die. A collector that exits on the first
            # network blip needs a human, and a historian gap that needed a
            # human at 3 a.m. is a historian gap.
            print(f"collector: {type(e).__name__}: {e} — retrying in 5 s", file=sys.stderr, flush=True)
            try:
                await asyncio.wait_for(stop.wait(), timeout=5.0)
            except asyncio.TimeoutError:
                pass

    print(f"collector: stopped after {written} samples", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
