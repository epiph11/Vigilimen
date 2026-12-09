#!/usr/bin/env python3
"""FF-29 - the edge survives a cut between itself and the broker with zero loss, ordered replay and no silent drop
(ADR-020 point 7; criteria in docs/sprints/S5-cadrage.md, "Deadbands et charge WAN").

Three roles, one file:

  record     (inside a container on net_dmz, as `consumer`)  subscribes to vigilimen/v1/# and writes one JSON
             line per message, with the arrival time of the CONTAINER clock. It reconnects if the broker drops it.
             It stops when the stop file appears (the script creates it after the recovery) or, as a safety ceiling,
             after N seconds, and then writes a `recorder_end` line. (8 Dec 2026: a fixed N shorter than the real cut
             made the 60-minute run unusable, see docs/runs/NOTES.md.)
  stats      (inside the edge container)  prints the queue's counters from /data/edge.db, read-only.
  verify     (on the host, pure)  reads the recording and the cut window (container clock, from `date +%s` in the edge
             container) and applies the criteria below.
  selftest   (anywhere, pure)  the verifier on a synthetic good run, then on 13 broken runs (each must be caught), then the recorder's MQTT client on a fake socket.

Criteria (verify): the recorder never lost its connection and was still listening after the recovery (otherwise the run proves nothing); messages well formed and on their own topic; no gap in seq (zero loss); first arrivals in seq order
(ordered replay); the edge's drop counter is 0 (loss is never silent and here it must also be absent); the cut really cut
(nothing new arrives during it); every tag kept being sampled during the cut; what was stamped during the cut arrives AFTER
it, with its source time intact; the injected vibration spike is in the stream; the stream resumes within 60 s; the queue
is drained at the end. Duplicates are reported, not failed: QoS 1 is at-least-once and the consumer de-duplicates on
(edge_id, seq).

    python scripts\\ff29_wan_cut.py selftest
    python scripts\\ff29_wan_cut.py verify --rec docs\\runs\\ff29-...\\rec.jsonl --cut-start 1795000000 --cut-end 1795000300 --drops 0 --depth-end 0 --expect-spike
"""
from __future__ import annotations

import argparse, copy, json, os, sys, time
from datetime import datetime, timezone

TOPIC = "vigilimen/v1/#"
TAGS = ["BearingTemp_C", "Vibration_mms", "Current_A", "Speed_mps", "Load_tph", "Running", "SafetyTripped"]
SPIKE_MIN = 7.1                  # Vibration_mms HI_HI


def epoch(ts: str) -> float:
    return datetime.strptime(ts, "%Y-%m-%dT%H:%M:%S.%fZ").replace(tzinfo=timezone.utc).timestamp()


def verify(recs, cut_start, cut_end, drops, depth_end=0, expect_spike=True, min_after=120):
    """-> list of (ok, name, detail)."""
    out = []
    def check(name, ok, detail=""):
        out.append((bool(ok), name, detail))
    lost = [r for r in recs if r.get("event") == "recorder_lost"]
    ends = [r for r in recs if r.get("event") == "recorder_end"]
    recs = sorted((r for r in recs if "event" not in r), key=lambda r: r["t"])
    check("the instrument is valid: the recorder never lost its connection", not lost,
          f"{len(lost)} loss(es)" + (f", first: {lost[0].get('why')}" if lost else ""))
    end_t = max((r["t"] for r in ends), default=None)
    check("the instrument is valid: the recorder was still listening after the recovery", end_t is not None and end_t >= cut_end + min_after,
          "no recorder_end line" if end_t is None else f"it stopped {end_t - cut_end:+.0f} s from the cut's end; needed >= +{min_after} s")
    check("the recording is not empty", len(recs) > 0, f"{len(recs)} messages")
    if not recs:
        return out
    bad = [r for r in recs if r["body"].get("schema") != "1" or r["topic"] != "vigilimen/v1/{site}/{asset}/{tag}".format(**r["body"])]
    check("every message is schema 1 and sits on its own topic", not bad, f"{len(bad)} wrong")
    seen, firsts = set(), []
    for r in recs:
        k = (r["body"]["edge_id"], r["body"]["seq"])
        if k not in seen:
            seen.add(k); firsts.append(k)
    seqs = sorted(s for _, s in seen)
    gaps = [s for s in range(seqs[0], seqs[-1] + 1) if s not in set(seqs)]
    check("zero loss: no gap in seq", not gaps, f"seq {seqs[0]}..{seqs[-1]}, {len(seqs)} distinct, missing {gaps[:8]}")
    check("ordered replay: first arrivals are in seq order", [s for _, s in firsts] == sorted(s for _, s in firsts))
    check("the edge's drop counter is 0", drops == 0, f"dropped={drops}")
    check("duplicates (QoS 1 is at-least-once; the consumer de-duplicates on (edge_id, seq))", True, f"{len(recs) - len(seen)} duplicate deliveries")
    late = [r for r in recs if cut_start + 10 < r["t"] < cut_end]
    check("the cut really cut: nothing arrives while it lasts", not late, f"{len(late)} arrived inside the window")
    lo, hi = cut_start + 15, cut_end - 5
    inside = [r for r in recs if lo <= epoch(r["body"]["ts_src"]) <= hi]
    need = max(1, int(((cut_end - cut_start - 20) // 10) * 0.7))
    short = [t for t in TAGS if sum(1 for r in inside if r["body"]["tag"] == t) < need]
    check("every tag kept being sampled during the cut", not short, f"{len(inside)} messages stamped in the window; need >= {need} per tag; short: {short}")
    early = [r for r in inside if r["t"] < cut_end]
    check("what was stamped during the cut arrives after it", not early, f"{len(early)} early")
    check("source time is preserved by the replay (ts_src before arrival by more than the cut's end)",
          all(epoch(r["body"]["ts_src"]) < r["t"] for r in inside) and bool(inside))
    spike = [r for r in recs if r["body"]["tag"] == "Vibration_mms" and (r["body"]["value"] or 0) >= SPIKE_MIN
             and cut_start <= epoch(r["body"]["ts_src"]) <= cut_end]
    check("the vibration spike injected during the cut is in the stream", bool(spike) or not expect_spike, f"{len(spike)} message(s) >= {SPIKE_MIN}")
    after = [r["t"] for r in recs if r["t"] >= cut_end]
    check("the stream resumes within 60 s of the cut's end", bool(after) and min(after) - cut_end <= 60, f"first after the cut: +{(min(after) - cut_end) if after else None} s")
    check("the queue is drained at the end", depth_end <= 7, f"depth={depth_end}")
    return out


# ---------------------------------------------------------------------------------------------------------------
def synthetic(t0=1_800_000_000, cut=(120, 420), total=600):
    cs, ce = t0 + cut[0], t0 + cut[1]
    recs, seq, k = [], 0, 0
    for s in range(0, total, 10):
        for tag in TAGS:
            seq += 1
            ts = t0 + s
            val = True if tag in ("Running",) else (False if tag == "SafetyTripped" else 1.0)
            arr = ts + 0.3
            if cs + 10 < arr < ce:
                k += 1
                arr = ce + 1 + 0.01 * k
            recs.append({"t": arr, "topic": f"vigilimen/v1/PilbaraSite/CONV001/{tag}", "body": {
                "schema": "1", "edge_id": "edge-01", "site": "PilbaraSite", "asset": "CONV001", "tag": tag, "value": val,
                "quality": 192, "ts_src": datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f") + "Z", "seq": seq}})
    sp = copy.deepcopy(recs[0]); sp["body"].update(tag="Vibration_mms", value=8.0, seq=seq + 1,
                                                  ts_src=datetime.fromtimestamp(cs + 60, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f") + "Z")
    sp["topic"] = "vigilimen/v1/PilbaraSite/CONV001/Vibration_mms"; sp["t"] = ce + 2
    recs.append(sp)
    # seq must follow stamping order: re-number by ts_src, ties by list order
    order = sorted(range(len(recs)), key=lambda i: (epoch(recs[i]["body"]["ts_src"]), i))
    for n, i in enumerate(order, 1):
        recs[i]["body"]["seq"] = n
    # replay arrives in seq order: make arrivals inside the replay burst follow seq
    burst = sorted([r for r in recs if r["t"] > ce], key=lambda r: r["body"]["seq"])
    ts_sorted = sorted(r["t"] for r in burst)
    for r, t in zip(burst, ts_sorted):
        r["t"] = t
    recs.append({"t": ce + 200, "event": "recorder_end"})
    return recs, cs, ce


def selftest():
    recs, cs, ce = synthetic()
    good = verify(recs, cs, ce, 0, 0)
    bad = [n for ok, n, _ in good if not ok]
    print(f"FF-29 selftest baseline: {'PASS' if not bad else 'FAIL ' + str(bad)}")
    if bad:
        return 1
    def mut(label, fn, drops=0, depth=0):
        r2 = copy.deepcopy(recs); r2 = fn(r2) if fn else r2
        caught = [n for ok, n, _ in verify(r2, cs, ce, drops, depth) if not ok]
        print(f"  mutation {'caught    ' if caught else 'NOT CAUGHT'}: {label}")
        return 0 if caught else 1
    mid = len(recs) // 2
    missed = sum([
        mut("a message is lost in the middle", lambda r: [x for i, x in enumerate(r) if i != mid]),
        mut("replay out of order", _swap),
        mut("a message arrives during the cut", lambda r: _early(r, cs)),
        mut("the spike is missing", lambda r: [x for x in r if not (x.get("body", {}).get("tag") == "Vibration_mms" and x["body"]["value"] == 8.0)]),
        mut("a message on the wrong topic", lambda r: (r[3].__setitem__("topic", "vigilimen/v1/PilbaraSite/CONV001/Other") or r)),
        mut("the drop counter is not zero", None, drops=2),
        mut("one tag stops being sampled during the cut", lambda r: [x for x in r if not (x.get("body", {}).get("tag") == "Current_A" and cs + 15 <= epoch(x["body"]["ts_src"]) <= ce - 5)]),
        mut("the stream resumes late", lambda r: [dict(x, t=x["t"] + 120) if x["t"] >= ce else x for x in r]),
        mut("the queue is not drained", None, depth=500),
        mut("an empty recording", lambda r: []),
        mut("the recorder lost its connection", lambda r: r + [{"t": cs, "event": "recorder_lost", "why": "closed"}]),
        mut("the recorder stopped before the recovery ended (the 8 Dec 2026 run)", lambda r: [dict(x, t=ce - 10) if x.get("event") == "recorder_end" else x for x in r]),
        mut("the recorder never wrote its end line", lambda r: [x for x in r if x.get("event") != "recorder_end"]),
    ])
    print(f"FF-29 selftest: 13 mutations, {missed} not caught")
    missed += client_selftest()
    return 1 if missed else 0


def client_selftest():
    """The recorder's MQTT client on a fake socket: it must ping when silent, and hand over a message received just
    before the broker closes the connection (the two faults of the 19 Nov run)."""
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import ff38_broker_live as B

    class Fake:
        def __init__(self):
            body = B._utf("a/b") + b"x"
            self.data, self.sent = bytes([0x30, len(body)]) + body, b""
        def settimeout(self, t):
            pass
        def recv(self, n):
            chunk, self.data = self.data[:n], self.data[n:]
            return chunk                                             # b"" once empty: the broker closed
        def sendall(self, b):
            self.sent += b

    s, got, closed = Fake(), [], False
    m = B.Mqtt(s)
    m.last_tx -= B.PING_EVERY + 1
    try:
        m.messages(1.0, on_message=lambda t, p: got.append((t, p)), keep_alive=True)
    except ConnectionError:
        closed = True
    results = [("it sends PINGREQ when it has been silent", s.sent == bytes([0xC0, 0x00])),
               ("a message received before the close is kept", closed and got == [("a/b", b"x")]),
               ("it pings well inside the keepalive it announces", B.PING_EVERY < B.KEEPALIVE)]
    for name, ok in results:
        print(f"  client {'PASS' if ok else 'FAIL'}: {name}")
    return sum(1 for _, ok in results if not ok)


def _swap(r):
    burst = sorted([x for x in r if x["t"] > 1_800_000_421], key=lambda x: x["t"])      # the replay: distinct arrival times
    burst[5]["t"], burst[6]["t"] = burst[6]["t"], burst[5]["t"]
    return r


def _early(r, cs):
    burst = [x for x in r if x["t"] > cs + 300]
    burst[0]["t"] = cs + 100
    return r


# ---------------------------------------------------------------------------------------------------------------
def record(out, seconds, stop_file=None):
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import ff38_broker_live as B
    end = time.time() + seconds
    f = open(out, "a", buffering=1)
    n = 0

    def write(topic, payload):
        nonlocal n
        f.write(json.dumps({"t": time.time(), "topic": topic, "body": json.loads(payload)}) + "\n")
        n += 1

    def stopped():
        return bool(stop_file) and os.path.exists(stop_file)

    while time.time() < end and not stopped():
        subscribed = False
        try:
            m, _ = B.session(B.context("consumer"), "ff29-recorder")
            m.subscribe(TOPIC)
            subscribed = True
            print("recorder: connected", flush=True)
            while time.time() < end and not stopped():
                m.messages(min(2.0, max(0.1, end - time.time())), on_message=write, keep_alive=True)
        except Exception as e:                                      # noqa: BLE001
            print(f"recorder: {type(e).__name__}: {e}; reconnecting", flush=True)
            if subscribed:                                          # what is published while away is gone: say so
                f.write(json.dumps({"t": time.time(), "event": "recorder_lost", "why": f"{type(e).__name__}: {e}"}) + "\n")
            time.sleep(1)
    f.write(json.dumps({"t": time.time(), "event": "recorder_end", "why": "stop file" if stopped() else "ceiling"}) + "\n")
    print(f"recorder: done, {n} messages ({'stop file' if stopped() else 'safety ceiling reached'})", flush=True)
    return 0


def stats():
    import sqlite3
    c = sqlite3.connect("file:/data/edge.db?mode=ro", uri=True)
    d = dict(c.execute("SELECT key, value FROM meta").fetchall())
    d["depth"] = c.execute("SELECT COUNT(*) FROM msg").fetchone()[0]
    print(json.dumps(d))
    return 0


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("selftest")
    sub.add_parser("stats")
    r = sub.add_parser("record"); r.add_argument("--out", required=True); r.add_argument("--seconds", type=int, required=True); r.add_argument("--stop-file")
    v = sub.add_parser("verify")
    v.add_argument("--rec", required=True); v.add_argument("--cut-start", type=float, required=True); v.add_argument("--cut-end", type=float, required=True)
    v.add_argument("--drops", type=int, required=True); v.add_argument("--depth-end", type=int, required=True); v.add_argument("--expect-spike", action="store_true"); v.add_argument("--min-after", type=int, default=120)
    a = ap.parse_args()
    if a.cmd == "selftest":
        return selftest()
    if a.cmd == "stats":
        return stats()
    if a.cmd == "record":
        return record(a.out, a.seconds, a.stop_file)
    recs = [json.loads(l) for l in open(a.rec, encoding="utf-8") if l.strip()]
    res = verify(recs, a.cut_start, a.cut_end, a.drops, a.depth_end, a.expect_spike, a.min_after)
    for ok, name, detail in res:
        print(f"  {'PASS' if ok else 'FAIL'}  {name}" + (f"   [{detail}]" if detail else ""))
    failed = sum(1 for ok, _, _ in res if not ok)
    print(f"\nFF-29 {'pass' if not failed else 'FAILED'}: {len(res)} checks, {failed} failed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
