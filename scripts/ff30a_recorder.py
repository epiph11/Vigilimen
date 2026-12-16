#!/usr/bin/env python3
"""FF-30a - the session recorder, on its own (no Docker, no ssh). ADR-021 point 4.

Starts plant/jump/recorder.py on a loopback port with a temporary directory and drives it as jump would. Proves what the
recorder does: acknowledges only after the file exists, stamps lines with its own clock, refuses bad names, refuses to
reopen a recording, closes on oversize or garbage, never alters earlier content. Does NOT prove that the volume is out of
the vendor's reach: that is topology (FF-22) and the live case of FF-30.
Usage: python3 scripts/ff30a_recorder.py
"""
from __future__ import annotations

import base64
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

REC = Path(__file__).resolve().parent.parent / "plant" / "jump" / "recorder.py"
fails = 0


def check(ok: bool, name: str, detail: str = "") -> None:
    global fails
    print(f"  {'PASS' if ok else 'FAIL'}  {name}" + (f"   [{detail}]" if detail else ""))
    fails += 0 if ok else 1


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def connect(port: int) -> socket.socket:
    s = socket.create_connection(("127.0.0.1", port), timeout=5)
    return s


def readline(s: socket.socket) -> bytes:
    buf = b""
    while not buf.endswith(b"\n"):
        c = s.recv(1)
        if not c:
            break
        buf += c
    return buf


def hello(port: int, principal: str, session: str) -> tuple[socket.socket, bytes]:
    s = connect(port)
    s.sendall(json.dumps({"principal": principal, "session": session}).encode() + b"\n")
    return s, readline(s)


def b64(x: bytes) -> bytes:
    return base64.b64encode(x)


def main() -> int:
    d = tempfile.mkdtemp()
    port = free_port()
    env = dict(os.environ, RECORDINGS_DIR=d, RECORDER_PORT=str(port), RECORDER_IDLE="3")
    p = subprocess.Popen([sys.executable, str(REC)], env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    for _ in range(50):
        try:
            connect(port).close()
            break
        except OSError:
            time.sleep(0.1)
    print("FF-30a - the session recorder (local, no Docker)\n")
    try:
        s, r = hello(port, "vendor-alice", "abcd1234-ef")
        check(r == b"OK\n", "a valid header is acknowledged", repr(r))
        files = sorted(Path(d).glob("*.rec"))
        check(len(files) == 1 and "vendor-alice" in files[0].name, "once OK is received the recording file exists", str([f.name for f in files]))
        s.sendall(b"i " + b64(b"SELECT 1;\n") + b"\n" + b"o " + b64(b" ?column? \n") + b"\n")
        time.sleep(0.3)
        txt = files[0].read_text()
        lines = txt.splitlines()
        check(len(lines) == 3 and lines[1].split(" ")[1] == "i" and lines[2].split(" ")[1] == "o", "typed and seen lines are recorded in order", f"{len(lines)} lines")
        check(all(l.split(" ")[0].endswith("Z") for l in lines), "every line carries the recorder's own UTC timestamp")
        before = txt
        s.close()
        time.sleep(0.4)
        after = files[0].read_text()
        check(after.startswith(before) and after.rstrip().endswith("end"), "closing appends an end line and changes nothing before it")

        s6, r6 = hello(port, "vendor-carol", "abcd1234-0s")
        f6 = [f for f in sorted(Path(d).glob("*.rec")) if "vendor-carol" in f.name][0]
        s6.sendall(b"i " + b64(b"SELECT 2;\n") + b"\n" + b"o " + b64(b"two\n") + b"\n" + b"s\n")
        ans6 = readline(s6)
        got6 = f6.read_text().splitlines()      # read at once, no sleep: the answer is the proof that it is on disk
        check(ans6 == b"S\n" and len(got6) == 3, "sync (s) is answered S only after the earlier lines are on disk", f"{ans6!r} {len(got6)} lines")
        s6.sendall(b"s\n"); check(readline(s6) == b"S\n", "sync can be repeated on the same connection")
        s6.close()
        time.sleep(0.3)

        n_before = len(list(Path(d).iterdir()))
        bad = []
        for pr, se in (("../etc", "abcd1234-ef"), ("Vendor", "abcd1234-ef"), ("a/b", "abcd1234-ef"), ("", "abcd1234-ef"), ("ok", "short"), ("ok", "x" * 41), ("ok", "abcd1234/ef")):
            s2, r2 = hello(port, pr, se)
            bad.append((pr, se, r2.startswith(b"ERR")))
            s2.close()
        check(all(b[2] for b in bad), "a principal or session id that could build a path or is malformed is refused", str([b[:2] for b in bad if not b[2]]))
        check(len(list(Path(d).iterdir())) == n_before, "a refused header creates no file")

        s3 = connect(port); s3.sendall(b"not json\n"); r3 = readline(s3); s3.close()
        check(r3.startswith(b"ERR"), "a header that is not JSON is refused", repr(r3))

        s4, r4 = hello(port, "vendor-bob", "abcd1234-01")
        s4.sendall(b"x " + b64(b"hi") + b"\n"); time.sleep(0.3)
        check(s4.recv(10) == b"", "an unknown direction closes the connection")
        s4.close()
        s5, r5 = hello(port, "vendor-bob", "abcd1234-02")
        s5.sendall(b"i !!!notbase64\n"); time.sleep(0.3)
        check(s5.recv(10) == b"", "a payload that is not base64 closes the connection")
        s5.close()
        s6, r6 = hello(port, "vendor-bob", "abcd1234-03")
        try:
            s6.sendall(b"i " + b"A" * 70000 + b"\n"); time.sleep(0.3)
            closed = s6.recv(10) == b""
        except OSError:
            closed = True
        check(closed, "a line over 64 KiB closes the connection")
        s6.close()

        s7, r7 = hello(port, "vendor-bob", "abcd1234-04")
        big = b"i " + b64(b"A" * 40000) + b"\n"
        try:
            for _ in range(300):
                s7.sendall(big)
        except OSError:
            pass
        time.sleep(0.8)
        size = max((f.stat().st_size for f in Path(d).glob("*-abcd1234-04.rec")), default=0)
        check(size <= 10 * 1024 * 1024, "a recording never grows past 10 MiB", f"{size} bytes")
        s7.close()

        s8, r8 = hello(port, "vendor-bob", "abcd1234-05")
        time.sleep(4)
        try:
            idle_closed = s8.recv(10) == b""
        except OSError:
            idle_closed = True
        check(idle_closed, "a silent connection is closed after the idle limit (3 s in this test)")
        s8.close()

        oks = 0
        for _ in range(6):                                  # same names, back to back: often the same second, so the same file name
            sA, rA = hello(port, "vendor-carol", "abcd1234-06")
            sB, rB = hello(port, "vendor-carol", "abcd1234-06")
            oks += (rA == b"OK\n") + (rB == b"OK\n")
            sA.close(); sB.close()
        time.sleep(0.5)
        m = len([f for f in Path(d).iterdir() if "abcd1234-06" in f.name])
        check(m == oks and oks >= 1, "an OK always means a file of its own: two acknowledgements never share one file", f"{oks} OK, {m} file(s)")
    finally:
        p.terminate()
        p.wait(5)
    print(f"\n{fails} failed.")
    print("FF-30a pass (recorder alone)." if not fails else "FF-30a FAIL.")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
