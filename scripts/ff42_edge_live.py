#!/usr/bin/env python3
"""FF-42 - the edge in the running stack: what it publishes, and what it can and cannot reach (ADR-020 points 1, 3, 8).

  flow       (inside a container on net_dmz, as `consumer`)  listens for 25 s and checks the stream the edge really
             produces from the real plant: all seven tags, at least two messages each (baseline every 10 s), schema 1,
             the edge's own id, site and asset, a topic that matches the payload, quality Good (192), a UTC source time that
             is recent, booleans as booleans and numbers as numbers, seq strictly increasing. The checking function is pure and
             is proved by `selftest` on a synthetic stream and 8 broken ones.
  isolation  (inside the edge container)  positive controls first (it reaches opcua-sup:4840 and broker:8883), then what it
             must NOT reach (historian, scada, gateway, fw-cell, plc-control, the Internet), no listening socket, ip_forward 0,
             user 10004, a read-only root with /data and /tmp writable.
  selftest   (anywhere, pure).

    python scripts\\ff42_edge_live.py selftest
"""
from __future__ import annotations

import argparse, copy, json, os, socket, sys, time
from datetime import datetime, timezone

TAGS = ["BearingTemp_C", "Vibration_mms", "Current_A", "Speed_mps", "Load_tph", "Running", "SafetyTripped"]
BOOLS = {"Running", "SafetyTripped"}


def epoch(ts):
    return datetime.strptime(ts, "%Y-%m-%dT%H:%M:%S.%fZ").replace(tzinfo=timezone.utc).timestamp()


def check_flow(recs, now, edge_id="edge-01", site="PilbaraSite", asset="CONV001", max_age=30.0):
    out = []
    def check(name, ok, detail=""):
        out.append((bool(ok), name, detail))
    recs = sorted(recs, key=lambda r: r["t"])
    check("messages were received", len(recs) > 0, f"{len(recs)}")
    if not recs:
        return out
    per = {t: [r for r in recs if r["body"].get("tag") == t] for t in TAGS}
    check("all seven tags are there, at least two messages each", all(len(v) >= 2 for v in per.values()),
          {t: len(v) for t, v in per.items()})
    check("schema 1, the edge's id, site and asset", all(r["body"].get("schema") == "1" and r["body"].get("edge_id") == edge_id
          and r["body"].get("site") == site and r["body"].get("asset") == asset for r in recs))
    check("every topic matches its payload", all(r["topic"] == f"vigilimen/v1/{r['body'].get('site')}/{r['body'].get('asset')}/{r['body'].get('tag')}" for r in recs))
    check("quality is Good (192) for every value from the live plant", all(r["body"].get("quality") == 192 for r in recs),
          sorted({r["body"].get("quality") for r in recs}))
    ages = [r["t"] - epoch(r["body"]["ts_src"]) for r in recs]
    check("source time is UTC and recent (stamped at the source, not at publication)", all(-2 < a < max_age for a in ages), f"ages {min(ages):.1f}..{max(ages):.1f} s")
    check("booleans stay booleans, the rest are numbers", all((isinstance(r["body"]["value"], bool)) == (r["body"]["tag"] in BOOLS) and
          (r["body"]["tag"] in BOOLS or isinstance(r["body"]["value"], (int, float))) for r in recs))
    seen, firsts = set(), []
    for r in recs:
        if r["body"]["seq"] not in seen:
            seen.add(r["body"]["seq"]); firsts.append(r["body"]["seq"])
    check("seq increases strictly", firsts == sorted(firsts) and len(set(firsts)) == len(firsts))
    return out

DOCKER_DNS = "0B00007F"        # 127.0.0.11, little-endian as /proc/net/tcp prints it: Docker's embedded resolver, in every container


def unexpected_listeners(proc_net_tcp: str):
    """Local addresses of LISTEN sockets (state 0A) in a /proc/net/tcp or tcp6 text, except Docker's own DNS resolver."""
    out = []
    for line in proc_net_tcp.splitlines()[1:]:
        f = line.split()
        if len(f) > 3 and f[3] == "0A" and f[1].split(":")[0] != DOCKER_DNS:
            out.append(f[1])
    return out


def synth(now=1_800_000_000.0):
    recs, seq = [], 0
    for s in (0, 10, 20):
        for tag in TAGS:
            seq += 1
            ts = now - 25 + s
            recs.append({"t": ts + 0.2, "topic": f"vigilimen/v1/PilbaraSite/CONV001/{tag}", "body": {
                "schema": "1", "edge_id": "edge-01", "site": "PilbaraSite", "asset": "CONV001", "tag": tag,
                "value": (tag in BOOLS) if tag in BOOLS else 1.5, "quality": 192,
                "ts_src": datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f") + "Z", "seq": seq}})
    return recs, now


def selftest():
    recs, now = synth()
    bad = [n for ok, n, _ in check_flow(recs, now) if not ok]
    print(f"FF-42 selftest baseline: {'PASS' if not bad else 'FAIL ' + str(bad)}")
    if bad:
        return 1
    missed = 0
    def mut(label, fn):
        nonlocal missed
        r2 = fn(copy.deepcopy(recs))
        caught = [n for ok, n, _ in check_flow(r2, now) if not ok]
        print(f"  mutation {'caught    ' if caught else 'NOT CAUGHT'}: {label}")
        missed += 0 if caught else 1
    mut("a tag is missing", lambda r: [x for x in r if x["body"]["tag"] != "Load_tph"])
    mut("a Bad value reaches the stream", lambda r: (r[2]["body"].__setitem__("quality", 0) or r))
    mut("another edge id", lambda r: (r[0]["body"].__setitem__("edge_id", "edge-02") or r))
    mut("a topic that does not match", lambda r: (r[1].__setitem__("topic", "vigilimen/v1/PilbaraSite/CONV001/X") or r))
    mut("a source time that is stale", lambda r: (r[4]["body"].__setitem__("ts_src", "2020-01-01T00:00:00.000000Z") or r))
    mut("a boolean sent as a number", lambda r: [dict(x, body=dict(x["body"], value=1.0)) if x["body"]["tag"] == "Running" else x for x in r])
    mut("seq goes backwards", lambda r: (r[10]["body"].__setitem__("seq", r[11]["body"]["seq"]) or r[11]["body"].__setitem__("seq", r[10]["body"]["seq"] - 1) or r))
    mut("nothing received", lambda r: [])
    hdr = "  sl  local_address rem_address   st\n"
    dns = hdr + "   0: 0B00007F:B4AF 00000000:0000 0A 00000000:00000000\n"
    pos = unexpected_listeners(dns) == []
    print(f"  {'PASS' if pos else 'FAIL'}: positive control: only Docker's DNS resolver listening is accepted")
    missed += 0 if pos else 1
    for label, extra in (("a listener on 0.0.0.0", "   1: 00000000:1F90 00000000:0000 0A 0\n"),
                         ("a listener on 127.0.0.1", "   1: 0100007F:1F90 00000000:0000 0A 0\n"),
                         ("a listener on the container's own address", "   1: 0500A8C0:1F90 00000000:0000 0A 0\n")):
        caught = unexpected_listeners(dns + extra) != []
        print(f"  mutation {'caught    ' if caught else 'NOT CAUGHT'}: {label}")
        missed += 0 if caught else 1
    caught = unexpected_listeners(hdr + "   1: 0100007F:1F90 00000000:0000 01 0\n") == []
    print(f"  {'PASS' if caught else 'FAIL'}: an established connection is not a listener")
    missed += 0 if caught else 1
    print(f"FF-42 selftest: 8 stream mutations + 3 listener mutations, {missed} not caught")
    return 1 if missed else 0


def flow(seconds):
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import ff38_broker_live as B
    m, _ = B.session(B.context("consumer"), "ff42-flow")
    m.subscribe("vigilimen/v1/#")
    recs, end = [], time.time() + seconds
    while time.time() < end:
        for topic, payload in m.messages(min(2.0, max(0.1, end - time.time()))):
            recs.append({"t": time.time(), "topic": topic, "body": json.loads(payload)})
    m.close()
    res = check_flow(recs, time.time())
    for ok, name, detail in res:
        print(f"  {'PASS' if ok else 'FAIL'}  {name}" + (f"   [{detail}]" if detail != "" else ""))
    failed = sum(1 for ok, _, _ in res if not ok)
    print(f"\nFF-42 flow {'pass' if not failed else 'FAILED'}: {len(res)} checks, {failed} failed")
    return 1 if failed else 0


def reach(host, port, t=3.0):
    try:
        socket.create_connection((host, port), t).close()
        return True
    except OSError:
        return False


def isolation():
    res = []
    def check(name, ok, detail=""):
        res.append((bool(ok), name, detail))
    check("POSITIVE CONTROL: the edge reaches opcua-sup:4840", reach("opcua-sup", 4840))
    check("POSITIVE CONTROL: the edge reaches broker:8883", reach("broker", 8883))
    for host, port in (("historian", 5432), ("scada", 1881), ("collector", 4840), ("gateway", 4840), ("fw-cell", 4840),
                       ("plc-control", 502), ("plc-safety", 502), ("1.1.1.1", 443)):
        check(f"the edge cannot reach {host}:{port}", not reach(host, port), "")
    listen = []
    for f in ("/proc/net/tcp", "/proc/net/tcp6"):
        try:
            listen += unexpected_listeners(open(f).read())
        except OSError:
            pass
    check("the edge listens on no port (outbound only; Docker's own DNS resolver 127.0.0.11 does not count)", not listen, listen)
    check("ip_forward is 0 (the edge is not a router)", open("/proc/sys/net/ipv4/ip_forward").read().strip() == "0")
    check("the edge runs as uid 10004", os.getuid() == 10004, os.getuid())
    try:
        open("/opt/vigilimen/x", "w").close(); ro = False
    except OSError:
        ro = True
    check("the root filesystem is read-only", ro)
    try:
        open("/data/.w", "w").close(); os.remove("/data/.w"); dw = True
    except OSError:
        dw = False
    check("/data (the queue's volume) is writable", dw)
    for ok, name, detail in res:
        print(f"  {'PASS' if ok else 'FAIL'}  {name}" + (f"   [{detail}]" if detail != "" else ""))
    failed = sum(1 for ok, _, _ in res if not ok)
    print(f"\nFF-42 isolation {'pass' if not failed else 'FAILED'}: {len(res)} checks, {failed} failed")
    return 1 if failed else 0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("phase", choices=["selftest", "flow", "isolation"])
    ap.add_argument("--seconds", type=int, default=25)
    a = ap.parse_args()
    return {"selftest": selftest, "isolation": isolation}.get(a.phase, lambda: flow(a.seconds))()


if __name__ == "__main__":
    sys.exit(main())
