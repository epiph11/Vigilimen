#!/usr/bin/env python3
"""FF-40 - the edge reads opcua-sup and nothing else, and cannot write (ADR-020 points 1 and 9, ADR-023).

  STATIC  plant/edge/source.py and the lab PKI plan (plant/pki/opcuapki.py):
            - the OPC UA to stream tag map holds exactly the tags the reporter knows;
            - Bad / Uncertain / unknown statuses never become Good; time zones are never guessed;
            - source.py has no call that writes a node;
            - `edge` holds its own identity, opcua-sup trusts it, the edge pins opcua-sup only (not the gateway),
              the gateway does not trust it, and opcua-sup has an account for it.
          Self-tested with mutations.
  LIVE    (needs asyncua + cryptography; skipped with a message otherwise) starts a real opcua-sup on a lab PKI whose
          upstream is down, then reads it as the edge: secure channel, account `edge`, all seven tags resolved, values
          returned with quality 0 (Bad, the truth while the upstream is down) and a UTC source time; a wrong
          password is refused. Good values from the real gateway are checked in Docker, not here.

    python3 scripts/ff40_edge_source.py
"""
from __future__ import annotations

import asyncio, importlib.util, os, re, shutil, subprocess, sys, tempfile, time
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "plant" / "edge" / "source.py"
UASEC = ROOT / "plant" / "pki" / "opcuapki.py"
SUP = ROOT / "plant" / "opcua-sup" / "opcua_sup.py"
sys.path.insert(0, str(ROOT / "plant" / "edge"))
sys.path.insert(0, str(ROOT / "plant" / "pki"))
PASS, FAIL = "PASS", "FAIL"
WRITE_CALLS = ("write_value", "set_value", "write_attribute", "set_attribute", "call_method", "add_variable", "delete_nodes", "set_writable")


def code_of(text):
    text = re.sub(r'""".*?"""', "", text, flags=re.S)
    return "\n".join(re.sub(r"#.*", "", ln) for ln in text.splitlines())


def load(text, name):
    spec = importlib.util.spec_from_loader(name, loader=None)
    mod = importlib.util.module_from_spec(spec)
    exec(compile(text, name, "exec"), mod.__dict__)
    return mod


def static(src_text, opcuapki_text, sup_text):
    out = []
    def check(n, ok):
        out.append((PASS if ok else FAIL, n))
    S = load(src_text, "source_under_test")
    U = load(opcuapki_text.replace('if __name__ == "__main__":', "if False:"), "opcuapki_under_test")
    import reporter
    check("the tag map holds exactly the tags the reporter knows", set(S.TAG_MAP.values()) == set(reporter.TAGS) and len(S.TAG_MAP) == len(reporter.TAGS))
    st = lambda v: SimpleNamespace(value=v)
    check("Good, Uncertain and Bad map to 192, 64, 0", (S.quality_of(st(0)), S.quality_of(st(0x40000000)), S.quality_of(st(0x80000000))) == (192, 64, 0))
    check("no status, or an unreadable one, is Bad", S.quality_of(None) == 0 and S.quality_of(SimpleNamespace()) == 0)
    check("a boolean stays a boolean, a number becomes a float, text becomes null",
          S.value_of(True) is True and S.value_of(3) == 3.0 and isinstance(S.value_of(3), float) and S.value_of("x") is None and S.value_of(None) is None)
    naive = datetime(2026, 11, 18, 9, 0, 0)
    aware = datetime(2026, 11, 18, 9, 0, 0, tzinfo=timezone.utc)
    check("a naive source time is read as UTC", S.source_time(SimpleNamespace(SourceTimestamp=naive, ServerTimestamp=None)) == aware)
    check("the source time wins over the server time", S.source_time(SimpleNamespace(SourceTimestamp=aware, ServerTimestamp=datetime(2000, 1, 1, tzinfo=timezone.utc))) == aware)
    code = code_of(src_text)
    check("source.py has no call that writes a node", not any(w in code for w in WRITE_CALLS))
    check("source.py never mentions the gateway", "gateway" not in code and "fw-cell" not in code)
    check("edge holds its own identity", U.HOLDS.get("edge") == ["edge"])
    check("opcua-sup trusts the edge", "edge" in U.TRUSTS["opcua-sup"])
    check("the gateway does not trust the edge", "edge" not in U.TRUSTS["gateway"])
    check("the edge pins opcua-sup and nothing else", U.PEERS.get("edge") == ["opcua-sup"])
    check("the edge has its own uid, shared with nobody", U.UIDS.get("edge") == 10004 and sorted(U.UIDS.values()).count(10004) == 1)
    check("opcua-sup has an account named edge", re.search(r'"edge":\s*\(', sup_text) is not None)
    return out


def mutations(src_text, opcuapki_text, sup_text):
    yield "tag map: a tag the reporter does not know", src_text.replace('"Load_tph": "Load_tph"', '"Load_tph": "Load_tph_x"'), opcuapki_text, sup_text
    yield "quality: unknown status counts as Good", src_text.replace("    if status is None:\n        return 0", "    if status is None:\n        return 192"), opcuapki_text, sup_text
    yield "quality: Uncertain counts as Good", src_text.replace("{0: 192, 1: 64}", "{0: 192, 1: 192}"), opcuapki_text, sup_text
    yield "value: boolean turned into a float", src_text.replace("        return v\n    if isinstance(v, (int", "        return float(v)\n    if isinstance(v, (int"), opcuapki_text, sup_text
    yield "time: naive time taken as local", src_text.replace("ts.replace(tzinfo=timezone.utc)", "ts.replace(tzinfo=None)"), opcuapki_text, sup_text
    yield "time: server time preferred to source time", src_text.replace("dv.SourceTimestamp or dv.ServerTimestamp", "dv.ServerTimestamp or dv.SourceTimestamp"), opcuapki_text, sup_text
    yield "source: a write appears", src_text + "\nasync def poke(node):\n    await node.write_value(1)\n", opcuapki_text, sup_text
    yield "source: the gateway is read", src_text.replace("URI = ", "GATEWAY = 'opc.tcp://gateway:4840'\nURI = ", 1), opcuapki_text, sup_text
    yield "pki: opcua-sup does not trust the edge", src_text, opcuapki_text.replace('"scada", "edge", "opcua-sup-local"', '"scada", "opcua-sup-local"'), sup_text
    yield "pki: the gateway trusts the edge", src_text, opcuapki_text.replace('"opcua-sup", "scada", "gateway-local"', '"opcua-sup", "scada", "edge", "gateway-local"'), sup_text
    yield "pki: the edge also pins the gateway", src_text, opcuapki_text.replace('"edge":      ["opcua-sup"],', '"edge":      ["opcua-sup", "gateway"],'), sup_text
    yield "pki: the edge shares the collector's uid", src_text, opcuapki_text.replace('"edge": 10004', '"edge": 10002'), sup_text
    yield "account: opcua-sup has no account for the edge", src_text, opcuapki_text, sup_text.replace('"edge":      ("3dg3-demo"', '"edgx":      ("3dg3-demo"')


async def live():
    try:
        import asyncua, cryptography  # noqa: F401
    except ImportError as e:
        return [("SKIP", f"live part needs asyncua and cryptography ({e.name} missing)")]
    import opcuapki
    import source
    out = []
    def check(n, ok):
        out.append((PASS if ok else FAIL, n))
    d = Path(tempfile.mkdtemp())
    opcuapki.init(d)
    port = 14861
    env = dict(os.environ, VIGILIMEN_PKI_DIR=str(d / "opcua-sup"))
    log = open(d / "sup.log", "w")
    p = subprocess.Popen([sys.executable, str(SUP), "--port", str(port), "--upstream", "opc.tcp://127.0.0.1:1/x/"], env=env, stdout=log, stderr=log)
    url = f"opc.tcp://127.0.0.1:{port}/vigilimen/conv001/"
    try:
        client = None
        for _ in range(40):
            await asyncio.sleep(0.5)
            if p.poll() is not None:
                break
            try:
                client = await opcuapki.make_client(url, "edge", "opcua-sup", "edge", "3dg3-demo", pki=d / "edge")
                await client.connect()
                break
            except Exception:
                client = None
        check("the edge connects (secure channel, certificate, account edge)", client is not None)
        if client is not None:
            try:
                nodes = await source.resolve(client)
                check("all seven tags resolve", [t for t, _ in nodes] == list(source.TAG_MAP.values()))
                rows = await source.read_all(nodes)
                check("seven readings come back", len(rows) == 7)
                check("every reading is Bad while the upstream is down", all(r[2] == 0 for r in rows))
                check("every source time is UTC-aware", all(r[3].tzinfo is not None and r[3].utcoffset().total_seconds() == 0 for r in rows))
            finally:
                await client.disconnect()
        try:
            bad = await opcuapki.make_client(url, "edge", "opcua-sup", "edge", "wrong", pki=d / "edge")
            await bad.connect(); await bad.disconnect(); refused = False
        except Exception:
            refused = True
        check("a wrong password is refused", refused)
    finally:
        p.terminate()
        try:
            p.wait(5)
        except Exception:
            p.kill()
        shutil.rmtree(d, ignore_errors=True)
    return out


def show(rows):
    for r in rows:
        print(f"  {r[0]}: {r[1]}")
    return sum(1 for r in rows if r[0] == FAIL)


def main():
    s, u, h = SRC.read_text(), UASEC.read_text(), SUP.read_text()
    print("FF-40 static")
    failed = show(static(s, u, h))
    missed = 0
    if not failed:
        n = 0
        for name, *texts in mutations(s, u, h):
            n += 1
            try:
                caught = any(r[0] == FAIL for r in static(*texts))
            except Exception:
                caught = True
            print(f"  mutation {'caught    ' if caught else 'NOT CAUGHT'}: {name}")
            missed += 0 if caught else 1
        print(f"FF-40 static: {n} mutations, {missed} not caught")
    print("FF-40 live")
    lf = show(asyncio.run(live()))
    print("FF-40:", "PASS" if not (failed or missed or lf) else "FAIL")
    return 1 if failed or missed or lf else 0


if __name__ == "__main__":
    sys.exit(main())
