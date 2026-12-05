#!/usr/bin/env python3
"""CONV-001 edge: opcua-sup (OPC UA, read-only) to the DMZ broker (MQTT over mutual TLS). ADR-020.

    python3 edge.py

One cycle per second: read the seven tags (source.py), decide for each one whether it goes out and as what
(reporter.py), put it in the durable queue (durable_queue.py), which stamps its seq. A second thread copies the queue
to the broker and removes a message only on the broker's acknowledgement (publisher.py).

What this process does NOT do, on purpose:
  - it never reads the gateway, the historian or the collector (the network gives it opcua-sup and the broker, nothing else);
  - it never writes a node, and it never subscribes to anything;
  - it does not stop when the broker or the WAN is gone: the queue keeps growing up to its bound, and every drop is
    logged and counted (loss is never silent). It does not stop when opcua-sup is gone either: it retries.

Configuration comes from the environment only (FF-03: no credential in a file).
"""

from __future__ import annotations

import asyncio
import os
import signal
import sys
import time
from pathlib import Path

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "pki"))     # in the image opcuapki.py sits beside this file
import opcuapki                                                                               # noqa: E402
import message                                                                                # noqa: E402
import source                                                                                 # noqa: E402
from durable_queue import EdgeQueue                                                           # noqa: E402
from publisher import Publisher                                                               # noqa: E402
from reporter import Reporter                                                                 # noqa: E402

OPCUA_URL = os.environ.get("VIGILIMEN_OPCUA_URL", "opc.tcp://opcua-sup:4840/vigilimen/conv001/")
OPCUA_USER = os.environ.get("VIGILIMEN_OPCUA_USER", "edge")
OPCUA_PASSWORD = os.environ.get("VIGILIMEN_OPCUA_PASSWORD", "3dg3-demo")
MQTT_HOST = os.environ.get("VIGILIMEN_MQTT_HOST", "broker")
MQTT_PORT = int(os.environ.get("VIGILIMEN_MQTT_PORT", "8883"))
MQTT_CERTS = os.environ.get("VIGILIMEN_MQTT_CERTS", "/mqtt")
QUEUE_PATH = os.environ.get("VIGILIMEN_EDGE_QUEUE", "/data/edge.db")
QUEUE_MAX = int(os.environ.get("VIGILIMEN_EDGE_QUEUE_MAX", "20000"))
EDGE_ID = os.environ.get("VIGILIMEN_EDGE_ID", "edge-01")
SITE = os.environ.get("VIGILIMEN_SITE", "PilbaraSite")
ASSET = os.environ.get("VIGILIMEN_ASSET", "CONV001")
PERIOD_S = float(os.environ.get("VIGILIMEN_EDGE_PERIOD_S", "1.0"))
HEALTH_FILE = os.environ.get("VIGILIMEN_EDGE_HEALTH", "/tmp/edge.health")
STATS_EVERY_S = 30.0


def log(msg: str) -> None:
    print(f"edge: {msg}", flush=True)


def touch_health() -> None:
    Path(HEALTH_FILE).write_text(str(time.time()))


async def session(queue: EdgeQueue, reporter: Reporter, stop: asyncio.Event) -> None:
    """One OPC UA session: runs until it fails or the process is told to stop."""
    client = await opcuapki.make_client(OPCUA_URL, "edge", "opcua-sup", OPCUA_USER, OPCUA_PASSWORD, timeout=4)
    await client.connect()
    try:
        nodes = await source.resolve(client)
        log(f"reading {len(nodes)} tags from {OPCUA_URL}")
        last_stats = time.monotonic()
        while not stop.is_set():
            started = time.monotonic()
            for tag, value, quality, ts_src in await source.read_all(nodes):
                kind = reporter.decide(tag, value, quality, started)
                if kind is not None:
                    queue.enqueue(kind, message.topic(SITE, ASSET, tag),
                                  lambda seq, t=tag, v=value, q=quality, ts=ts_src:
                                  message.payload(EDGE_ID, SITE, ASSET, t, v, q, ts, seq))
            touch_health()                                       # only after a whole successful read
            if started - last_stats >= STATS_EVERY_S:
                last_stats = started
                log(f"queue {queue.stats()}")
            try:
                await asyncio.wait_for(stop.wait(), max(0.0, PERIOD_S - (time.monotonic() - started)))
            except asyncio.TimeoutError:
                pass
    finally:
        try:
            await client.disconnect()
        except Exception:                                        # noqa: BLE001
            pass


async def main() -> int:
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop.set)
        except NotImplementedError:                              # Windows
            pass
    Path(QUEUE_PATH).parent.mkdir(parents=True, exist_ok=True)
    queue = EdgeQueue(QUEUE_PATH, max_items=QUEUE_MAX,
                      on_drop=lambda seq, kind: log(f"DROP seq={seq} kind={kind} (queue full, oldest baseline first)"))
    log(f"queue {queue.stats()} at {QUEUE_PATH}")
    pub = Publisher(queue, MQTT_HOST, MQTT_PORT, MQTT_CERTS, log=log)
    pub.start()
    reporter = Reporter()
    try:
        while not stop.is_set():
            try:
                await session(queue, reporter, stop)
            except asyncio.CancelledError:
                raise
            except Exception as e:                               # noqa: BLE001
                log(f"opcua-sup {type(e).__name__}: {e}; retry in 2 s (the queue keeps what it has)")
                try:
                    await asyncio.wait_for(stop.wait(), 2.0)
                except asyncio.TimeoutError:
                    pass
    finally:
        pub.stop()
        queue.close()
        log("stopped")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
