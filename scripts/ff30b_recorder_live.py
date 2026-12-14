#!/usr/bin/env python3
"""FF-30b - the session recorder in Docker (needs Docker; run on the project machine). ADR-021 point 4.

Needs the recorder running:   cd plant ; docker compose --profile remote up -d jump-recorder
Usage:                         python scripts/ff30b_recorder_live.py

Sends one session to the recorder from a throwaway container on net_jump_rec (the only network that reaches it), then reads
the recording from inside the recorder. Also tries from the default bridge (positive control for the refusal): it must NOT
reach the recorder. Proves: the recorder writes to its named volume under its own uid with a read-only root; a client on
net_jump_rec gets OK; a client elsewhere cannot connect. Does NOT prove anything about jump or ssh (not built yet).
"""
from __future__ import annotations

import subprocess
import sys

REC = "vigilimen-jump-recorder"
NET = "vigilimen-plant_net_jump_rec"
IMG = "vigilimen-plant-jump-recorder"
fails = 0

CLIENT = r'''
import base64, json, socket, sys
s = socket.create_connection(("jump-recorder", 9000), timeout=5)
s.sendall(json.dumps({"principal": "vendor-test", "session": "live-0001-ff30b"}).encode() + b"\n")
r = s.makefile("rb").readline()
print("ACK", r)
s.sendall(b"i " + base64.b64encode(b"SELECT 1;\n") + b"\n")
s.sendall(b"o " + base64.b64encode(b"ok\n") + b"\n")
s.close()
'''
BLOCKED = r'''
import socket
try:
    socket.create_connection(("RECORDER_IP", 9000), timeout=4).close()
    print("CONNECTED")
except Exception as e:
    print("UNREACHABLE", type(e).__name__, e)
'''


def run(args: list[str], stdin: str | None = None) -> tuple[int, str]:
    p = subprocess.run(args, input=stdin, capture_output=True, text=True, timeout=90)
    return p.returncode, (p.stdout + p.stderr).strip()


def check(ok: bool, name: str, detail: str = "") -> None:
    global fails
    print(f"  {'PASS' if ok else 'FAIL'}  {name}" + (f"   [{detail}]" if detail else ""))
    fails += 0 if ok else 1


def main() -> int:
    print("FF-30b - the session recorder in Docker\n")
    rc, out = run(["docker", "inspect", "-f", "{{.State.Running}}", REC])
    if rc != 0 or out != "true":
        print(f"STOPPED: {REC} is not running ({out}). Start it: docker compose --profile remote up -d jump-recorder")
        return 2
    rc, out = run(["docker", "run", "--rm", "-i", "--network", NET, "--entrypoint", "python3", IMG, "-"], CLIENT)
    check("ACK b'OK\\n'" in out or "ACK b'OK" in out, "a client on net_jump_rec is acknowledged", out[-120:])
    rc, out = run(["docker", "exec", REC, "sh", "-c", "ls -l /rec; cat /rec/*live-0001-ff30b.rec"])
    check("-vendor-test-live-0001-ff30b.rec" in out, "the recording exists in /rec inside the recorder", out[-300:])
    lines = [l for l in out.splitlines() if l[:4].isdigit() and "Z " in l]
    check(any(" start principal=vendor-test" in l for l in lines) and sum(1 for l in lines if l.split(" ")[1] in ("i", "o")) == 2 and any(l.endswith(" end") for l in lines),
          "start, the typed line, the seen line and end are all there, each with the recorder's own timestamp", f"{len(lines)} lines")
    rc, out = run(["docker", "exec", REC, "sh", "-c", "id -u; stat -c '%u %a' /rec; touch /opt/x 2>&1 | head -1"])
    parts = out.splitlines()
    check(parts and parts[0] == "10006" and "10006" in (parts[1] if len(parts) > 1 else ""), "the recorder runs as uid 10006 and /rec belongs to it", out.replace("\n", " | "))
    check(any("Read-only" in p or "read-only" in p for p in parts), "the recorder's root filesystem is read-only", out.replace("\n", " | "))
    rc, ip = run(["docker", "inspect", "-f", '{{(index .NetworkSettings.Networks "' + NET + '").IPAddress}}', REC])
    check(rc == 0 and ip.count(".") == 3, "the recorder's address on net_jump_rec is known (the refusal below is tried BY ADDRESS, so DNS cannot be the reason)", ip)
    rc, out = run(["docker", "run", "--rm", "-i", "--network", NET, "--entrypoint", "python3", IMG, "-"], BLOCKED.replace("RECORDER_IP", ip))
    check(out.startswith("CONNECTED"), "POSITIVE CONTROL: from net_jump_rec the same address answers", out[-110:])
    rc, out = run(["docker", "run", "--rm", "-i", "--entrypoint", "python3", IMG, "-"], BLOCKED.replace("RECORDER_IP", ip))
    check(out.startswith("UNREACHABLE"), "a container on the default bridge cannot reach the recorder's address", out[-110:])
    print(f"\n{fails} failed.")
    print("FF-30b pass (recorder in Docker)." if not fails else "FF-30b FAIL: write SYMPTOM / CAUSE / FIX in docs/runs/NOTES.md before changing anything.")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
