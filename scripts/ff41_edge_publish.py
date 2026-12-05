#!/usr/bin/env python3
"""FF-41 - the edge publishes through a real broker, and a message leaves the queue only on the broker's ack
(ADR-020 points 3, 4, 7).

Starts a real Mosquitto with the PRODUCTION configuration and ACL (plant/broker, only the paths changed) and a lab
MQTT CA, then drives plant/edge/publisher.py through four situations while a consumer (identity `consumer`) listens:

  0 backlog     200 messages are queued BEFORE the start and must drain (publish() is slowed by 2 ms to widen a race: the
                deadlock found on 19 Nov 2026 only shows when an acknowledgement arrives while the pump is inside publish()).
  1 normal      20 messages go through; the queue empties; the consumer sees seq 1..20 in order.
  2 frozen      the broker process is stopped (SIGSTOP): the edge is connected but nothing is acknowledged. The queue
                MUST keep all 10 messages (this is the per-message acknowledgement proof). On SIGCONT they arrive.
  3 cut         the broker is killed, 10 messages are queued, the broker comes back: all arrive, first-arrivals in seq order.
  4 restart     the broker is killed, 10 messages are queued, the EDGE is stopped and started again on the same file,
                the broker comes back: all arrive (the queue, not the process memory, is the authority).
  end           the consumer saw exactly (edge, 1..250), the queue is empty, the drop counters are 0.

Then 4 mutations of the publisher (ack on send, replay in reverse, queue discarded at start, the lock held across paho's publish()) must each be caught.
Needs: mosquitto, paho-mqtt 2.x, cryptography, a POSIX system. Skipped, with a message, when one is missing.

    python3 scripts/ff41_edge_publish.py
"""
from __future__ import annotations

import json, os, shutil, signal, socket, subprocess, sys, tempfile, threading, time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "plant" / "edge"))
sys.path.insert(0, str(ROOT / "plant" / "pki"))
PORT = 18884
BACKLOG = 200
T0_ISO = None


def need():
    miss = []
    if not shutil.which("mosquitto"):
        miss.append("mosquitto")
    for m in ("paho.mqtt.client", "cryptography"):
        try:
            __import__(m)
        except ImportError:
            miss.append(m)
    if os.name != "posix":
        miss.append("POSIX")
    return miss


class Broker:
    def __init__(self, d: Path):
        self.d, self.p = d, None
        pki = d / "pki"
        import mqttpki
        mqttpki.init(pki)
        conf = (ROOT / "plant" / "broker" / "mosquitto.conf").read_text()
        conf = conf.replace("/mosquitto/certs", str(pki / "broker")).replace("/mosquitto/data", str(d / "data")).replace(
            "/mosquitto/config/acl", str(d / "acl")).replace("listener 8883", f"listener {PORT}")
        (d / "acl").write_text((ROOT / "plant" / "broker" / "acl").read_text())
        (d / "mosquitto.conf").write_text(conf)
        (d / "data").mkdir()
        for p in [d, d / "data", d / "acl", d / "mosquitto.conf"]:
            os.chmod(p, 0o755 if p.is_dir() else 0o644)
        shutil.chown(d / "data", "mosquitto", "mosquitto")
        for p in (pki / "broker").iterdir():
            shutil.chown(p, "mosquitto", "mosquitto")
        for p in (d, pki, pki / "broker"):
            os.chmod(p, 0o755)
        self.pki = pki

    def start(self):
        self.log = open(self.d / "broker.log", "a")
        self.p = subprocess.Popen(["mosquitto", "-c", str(self.d / "mosquitto.conf")], stdout=self.log, stderr=self.log)
        for _ in range(60):
            try:
                socket.create_connection(("127.0.0.1", PORT), 0.2).close()
                return
            except OSError:
                time.sleep(0.1)
        raise RuntimeError("broker did not start: " + (self.d / "broker.log").read_text()[-500:])

    def kill(self):
        if self.p:
            self.p.kill(); self.p.wait(); self.p = None

    def freeze(self):
        os.kill(self.p.pid, signal.SIGSTOP)

    def thaw(self):
        os.kill(self.p.pid, signal.SIGCONT)


class Consumer:
    def __init__(self, certs: Path):
        import paho.mqtt.client as mqtt
        self.seen, self.first, self.lock = [], [], threading.Lock()
        self.c = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id="consumer", clean_session=False)
        self.c.tls_set(ca_certs=str(certs / "ca.pem"), certfile=str(certs / "client.pem"), keyfile=str(certs / "client.key"))
        self.c.reconnect_delay_set(1, 2)
        self.c.on_connect = lambda c, u, f, rc, p: c.subscribe("vigilimen/v1/#", qos=1)
        self.c.on_message = self._msg
        self.c.connect_async("localhost", PORT, 30)
        self.c.loop_start()

    def _msg(self, c, u, m):
        body = json.loads(m.payload)
        with self.lock:
            self.seen.append((body["edge_id"], body["seq"], m.topic))
            if (body["edge_id"], body["seq"]) not in [(e, s) for e, s in self.first]:
                self.first.append((body["edge_id"], body["seq"]))

    def got(self):
        with self.lock:
            return {s for _, s in self.first}

    def stop(self):
        self.c.disconnect(); self.c.loop_stop()


def wait(cond, t=12.0):
    end = time.time() + t
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.1)
    return cond()


def stop_bounded(pub, seconds=5.0):
    """Stop a publisher without trusting it to stop: a deadlocked one (the mutation) never returns from loop_stop()."""
    t = threading.Thread(target=pub.stop, daemon=True)
    t.start()
    t.join(seconds)


def widen(pub):
    """The instrument widens the race: publish() takes 2 ms more, so that an acknowledgement is likely to arrive while the
    pump is inside it. Without this a fast local broker hides a locking fault that a slow volume or network exposes."""
    orig = pub.client.publish
    def slow(*a, **k):
        time.sleep(0.002)
        return orig(*a, **k)
    pub.client.publish = slow
    return pub


def scenario(PubClass):
    """Return the list of failed property names for this publisher class."""
    import message as M
    from durable_queue import EdgeQueue
    from datetime import datetime, timezone
    bad = []
    def check(n, ok):
        if not ok:
            bad.append(n)
    d = Path(tempfile.mkdtemp(prefix="ff41-"))
    os.chmod(d, 0o755)
    b = Broker(d)
    b.start()
    cons = Consumer(b.pki / "consumer")
    time.sleep(1.5)                                   # let the consumer's subscription settle
    qpath = str(d / "edge.db")
    q = EdgeQueue(qpath, max_items=1000)
    pub = widen(PubClass(q, "localhost", PORT, str(b.pki / "edge")))
    t0 = datetime(2026, 11, 18, 9, 0, tzinfo=timezone.utc)
    nxt = [0]
    def add(n):
        for _ in range(n):
            q.enqueue("baseline", M.topic("mine1", "CONV-001", "Speed_mps"),
                      lambda s: M.payload("edge1", "mine1", "CONV-001", "Speed_mps", 1.0, 192, t0, s))
    try:
        add(BACKLOG)                                  # queued BEFORE the start: what a restart after an outage looks like
        pub.start()
        wait(lambda: pub.connected_once, 8)
        check("the edge connects with its certificate", pub.connected_once)
        check("0 backlog: 200 messages queued before the start drain (no deadlock under load)", wait(lambda: q.stats()["depth"] == 0, 30))
        check("0 backlog: the consumer sees 1..200", wait(lambda: cons.got() >= set(range(1, BACKLOG + 1)), 10))
        add(20)
        check("1 normal: the queue empties", wait(lambda: q.stats()["depth"] == 0))
        check("1 normal: the consumer sees the next 20", wait(lambda: cons.got() >= set(range(BACKLOG + 1, BACKLOG + 21))))
        check("1 normal: topics and order are right", [s for _, s in cons.first] == sorted(s for _, s in cons.first)
              and all(t == "vigilimen/v1/mine1/CONV-001/Speed_mps" for _, _, t in cons.seen))
        # 2 frozen: connected, but no acknowledgement
        b.freeze()
        add(10)
        time.sleep(1.5)
        check("2 frozen: nothing is acknowledged, so the queue keeps all 10", q.stats()["depth"] == 10)
        b.thaw()
        check("2 frozen: they are acknowledged once the broker answers", wait(lambda: q.stats()["depth"] == 0))
        check("2 frozen: the consumer sees the next 10", wait(lambda: cons.got() >= set(range(BACKLOG + 21, BACKLOG + 31))))
        # 3 cut
        b.kill()
        time.sleep(0.5)
        add(10)
        time.sleep(1.0)
        check("3 cut: the queue keeps all 10 while the broker is gone", q.stats()["depth"] == 10)
        b.start()
        check("3 cut: they are delivered after the reconnect", wait(lambda: q.stats()["depth"] == 0, 20))
        check("3 cut: the consumer sees the next 10", wait(lambda: cons.got() >= set(range(BACKLOG + 31, BACKLOG + 41)), 15))
        # 4 restart of the edge during an outage
        b.kill()
        time.sleep(0.5)
        add(10)
        stop_bounded(pub); q.close()
        q = EdgeQueue(qpath, max_items=1000)
        check("4 restart: the 10 messages are still on disk", q.stats()["depth"] == 10)
        pub = widen(PubClass(q, "localhost", PORT, str(b.pki / "edge")))
        pub.start()
        b.start()
        check("4 restart: they are delivered by the new process", wait(lambda: q.stats()["depth"] == 0, 20))
        check("4 restart: the consumer sees the last 10", wait(lambda: cons.got() >= set(range(BACKLOG + 41, BACKLOG + 51)), 15))
        st = q.stats()
        check("end: the consumer saw exactly seq 1..250", cons.got() == set(range(1, BACKLOG + 51)))
        firsts = [s for _, s in cons.first]
        check("end: first arrivals are in seq order", firsts == sorted(firsts))
        check("end: nothing was dropped", st["dropped_baseline"] == 0 and st["dropped_exception"] == 0 and st["depth"] == 0)
    finally:
        stop_bounded(pub)
        cons.stop(); b.kill()
        shutil.rmtree(d, ignore_errors=True)
    return bad


def main():
    miss = need()
    if miss:
        print(f"FF-41 SKIPPED: needs {', '.join(miss)}")
        return 0
    from publisher import Publisher
    quiet = lambda *a, **k: None
    class Quiet(Publisher):
        def __init__(s, *a, **k):
            super().__init__(*a, log=quiet, **k)
    bad = scenario(Quiet)
    print(f"FF-41 baseline: {'PASS' if not bad else 'FAIL'}")
    for x in bad:
        print("  FAILED:", x)
    missed = 0
    class OldLocking(Quiet):
        """The 19 Nov 2026 fault: the lock is held across paho's publish()."""
        def _send_pending(self):
            for seq, topic, payload, _k in self._pending():
                with self._lock:
                    if len(self._sent) >= self.window:
                        return
                    if seq in self._sent:
                        continue
                    info = self.client.publish(topic, payload, qos=1)
                    self._sent.add(seq)
                    self._inflight[info.mid] = seq
                self.published += 1
    muts = [
        ("publisher: the queue is acknowledged when the message is SENT, not when the broker answers",
         type("M1", (Quiet,), {"_after_send": lambda s, seq: s.queue.ack(seq)})),
        ("publisher: the backlog is replayed newest first",
         type("M2", (Quiet,), {"_pending": lambda s: list(reversed(s.queue.peek(0, s.window * 2)))})),
        ("publisher: the queue is discarded at start",
         type("M3", (Quiet,), {"_on_start": lambda s: [s.queue.ack(r[0]) for r in s.queue.peek(0, 100000)]})),
        ("publisher: the lock is held across paho's publish() (the deadlock found on 19 Nov 2026)", OldLocking),
    ]
    if not bad:
        for name, cls in muts:
            caught = scenario(cls)
            print(f"  mutation {'caught    ' if caught else 'NOT CAUGHT'}: {name}")
            missed += 0 if caught else 1
        print(f"FF-41: {len(muts)} mutations, {missed} not caught")
    print("FF-41:", "PASS" if not bad and not missed else "FAIL")
    return 1 if bad or missed else 0


if __name__ == "__main__":
    sys.exit(main())
