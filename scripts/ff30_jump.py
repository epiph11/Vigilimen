#!/usr/bin/env python3
"""FF-30 - the vendor's door, live (ADR-021): open only on approval, recorded, terminable, and nothing else.

Needs the plant up, the vendor role applied and jump running. From plant\\ :
    docker compose up -d
    powershell -ExecutionPolicy Bypass -File tools\\apply-vendor-role.ps1
    powershell -ExecutionPolicy Bypass -File tools\\jump-ca-init.ps1
    docker compose --profile remote up -d --build jump jump-recorder
then from the repository root:      python scripts\\ff30_jump.py
Uses the real ssh client, the real operator scripts (tools\\jump-approve.ps1, jump-end.ps1) and the real containers.
Proves (each with a negative step): a session opens only for an approved individual with an unexpired certificate from the CA;
it is recorded in a volume jump cannot see, and no recorder means no session; the operator ends it and the revoked
certificate cannot come back; jump reaches the historian and no other asset; the shell escape, forwarding and a shell login
are refused; writes are refused by the database. Does NOT prove: a hardware-backed key (none in the lab), or that Docker is a
firewall. The unit-level rules of the wrapper are FF-30d; the role itself is FF-30c.
"""
from __future__ import annotations

import base64
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PLANT = ROOT / "plant"
CA = PLANT / "jump" / "ca" / "ca"
PORT = "12222"
JUMP, REC = "vigilimen-jump", "vigilimen-jump-recorder"
fails = 0
tmp = Path(tempfile.mkdtemp(prefix="ff30-"))
kh = tmp / "known_hosts"


def check(ok: bool, name: str, detail: str = "") -> None:
    global fails
    print(f"  {'PASS' if ok else 'FAIL'}  {name}" + (f"   [{detail}]" if detail else ""))
    fails += 0 if ok else 1


def run(args, timeout=60, **kw):
    return subprocess.run(args, capture_output=True, text=True, timeout=timeout, **kw)


def ps(script: str, *a: str):
    return run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(PLANT / "tools" / script), *a], timeout=90)


def keypair(name: str) -> Path:
    k = tmp / name
    r = run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(k)])
    assert r.returncode == 0, r.stderr
    return k


def q(p) -> str:
    """A path for an ssh -o option: quoted, forward slashes (the repository path has spaces; ssh splits an unquoted value)."""
    return '"' + str(p).replace("\\", "/") + '"'


def denied(r) -> bool:
    """A refusal by the server, not a local ssh error: a non-zero exit AND the server's words, and no output from the statement."""
    e = (r.stderr or "").lower()
    return (r.returncode != 0 and "command-line" not in e and "?column?" not in (r.stdout or "")
            and any(w in e for w in ("permission denied", "authentication failure", "jump: refused", "connection closed")))


def ssh(key: Path, cert: Path | None, cmd: str | None, user="vendor", extra=(), timeout=40, popen=False):
    a = ["ssh", "-p", PORT, "-i", str(key), "-o", "IdentitiesOnly=yes", "-o", "BatchMode=yes", "-o", f"UserKnownHostsFile={q(kh)}",
         "-o", "StrictHostKeyChecking=yes", "-o", "ConnectTimeout=10", "-o", "LogLevel=ERROR", *extra]
    if cert:
        a += ["-o", f"CertificateFile={q(cert)}"]
    a += [f"{user}@127.0.0.1"] + ([cmd] if cmd is not None else [])
    if popen:
        return subprocess.Popen(a, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    return run(a, timeout=timeout)


def sign(pub: Path, principal: str, minutes: str, ca: Path = CA, serial: int = 9000) -> Path:
    """A certificate made directly with a CA key: the test plays an attacker or a stale credential, outside the operator script."""
    r = run(["ssh-keygen", "-q", "-s", str(ca), "-I", f"ff30-{principal}", "-n", principal, "-z", str(serial), "-V", minutes, "-O", "clear", str(pub)])
    assert r.returncode == 0, r.stderr
    return Path(str(pub).replace(".pub", "-cert.pub"))


def dsh(c: str, sh: str):
    return run(["docker", "exec", c, "sh", "-c", sh])


def recordings() -> list[str]:
    r = run(["docker", "exec", REC, "sh", "-c", "ls -1 /rec"])
    return sorted(x for x in r.stdout.split() if x.endswith(".rec"))


def read_rec(name: str) -> list[list[str]]:
    r = run(["docker", "exec", REC, "cat", f"/rec/{name}"])
    return [ln.split(" ", 2) for ln in r.stdout.splitlines()]


def dec(lines, d) -> str:
    return "".join(base64.b64decode(l[2]).decode(errors="replace") for l in lines if len(l) == 3 and l[1] == d)


def main() -> int:
    print("FF-30 - vendor access, live\n")
    up = run(["docker", "ps", "--format", "{{.Names}}"]).stdout.split()
    missing = [c for c in (JUMP, REC, "vigilimen-historian") if c not in up]
    if missing or not CA.exists() or not (PLANT / "jump" / "runtime" / "ca.pub").exists():
        print(f"Not ready: containers not running: {missing or 'none'}; CA present: {CA.exists()}.\nSee the header of this script for the steps. Stopped.")
        return 2
    hk = run(["docker", "exec", JUMP, "cat", "/tmp/ssh_host_ed25519_key.pub"])
    if hk.returncode != 0 or not hk.stdout.startswith("ssh-ed25519"):
        print(f"jump has no host key yet (is sshd running? see: docker logs {JUMP}). Stopped.\n{hk.stderr[:300]}")
        return 2
    kh.write_text(f"[127.0.0.1]:{PORT} {hk.stdout.strip()}\n")           # the host key is verified, not trusted blindly

    who = "ffa" + str(int(time.time()) % 100000)
    key = keypair("alice")
    r = ps("jump-approve.ps1", "-Principal", who, "-PublicKey", str(key) + ".pub", "-Minutes", "30")
    cert = PLANT / "jump" / "ca" / "issued"
    cert = next(iter(sorted(cert.glob(f"{who}-*-cert.pub"))), None) if cert.exists() else None
    check(r.returncode == 0 and cert is not None, "the operator script approves an individual and issues a certificate", (r.stderr or r.stdout).strip()[:120])
    if cert is None:
        return 1
    praw = (PLANT / "jump" / "runtime" / "principals").read_bytes()
    check(who.encode() in praw.split() and b"\r" not in praw, "precondition: the principals file lists the individual, with LF line ends only (sshd does not trim a CR)", repr(praw[-40:]))
    before = set(recordings())

    print("1. Open only on approval")
    r = ssh(key, cert, "select count(*) as samples from sample")
    ok_run = r
    check(r.returncode == 0 and "samples" in r.stdout, "an approved individual runs one statement on the historian", f"rc={r.returncode} {r.stdout.strip()[:60]!r} {r.stderr.strip()[:80]}")
    r = ssh(key, None, "select 1")
    check(denied(r), "the same key without a certificate is refused", r.stderr.strip()[:80])
    mal = keypair("mallory")
    mc = sign(Path(str(mal) + ".pub"), "vendor-mallory", "+30m")
    r = ssh(mal, mc, "select 1")
    check(denied(r), "a valid CA certificate for a principal the operator did not approve is refused", r.stderr.strip()[:80])
    ex = keypair("expired")
    ec = sign(Path(str(ex) + ".pub"), who, "-20m:-10m")
    r = ssh(ex, ec, "select 1")
    check(denied(r), "an expired certificate for an approved principal is refused", r.stderr.strip()[:80])
    rogue = keypair("rogueca")
    rk = keypair("roguekey")
    rc_ = sign(Path(str(rk) + ".pub"), who, "+30m", ca=rogue)
    r = ssh(rk, rc_, "select 1")
    check(denied(r), "a certificate from another CA is refused", r.stderr.strip()[:80])
    r = ssh(key, cert, "select 1", user="root")
    check(denied(r), "login as another account is refused", r.stderr.strip()[:80])

    if ok_run.returncode != 0 or "samples" not in ok_run.stdout:
        lg = run(["docker", "logs", "--tail", "25", JUMP])
        print("\nThe approved session did not open. sshd's own reason (last lines of its log):")
        print("  " + "\n  ".join((lg.stdout + lg.stderr).strip().splitlines()[-25:]))
        print("\nStopped here: every later case depends on a working session, so their results would mean nothing.")
        print(f"\n{fails} failed.\nFF-30 FAIL: write SYMPTOM / CAUSE / FIX in docs/runs/NOTES.md before changing anything.")
        return 1
    print("2. Recorded")
    new = [n for n in recordings() if n not in before]
    mine = [n for n in new if f"-{who}-" in n]
    check(len(mine) >= 1, "the approved session produced a recording, named with the principal", str(mine[:2]))
    if mine:
        lines = read_rec(mine[0])
        check("select count(*) as samples from sample" in dec(lines, "i") and "samples" in dec(lines, "o"), "it holds the statement and the output the vendor saw")
        check(lines[0][1] == "start" and lines[-1][1] == "end", "it starts and ends with the recorder's own lines")
    r = dsh(JUMP, "ls /rec 2>&1; echo rc=$?")
    check("No such file" in r.stdout or "cannot access" in r.stdout, "jump has no view of the recordings volume", r.stdout.strip()[:80])
    n0 = len(recordings())
    run(["docker", "stop", REC])
    r = ssh(key, cert, "select 1")
    check(r.returncode != 0 and "cannot be recorded" in r.stderr and r.stdout.strip() == "", "recorder stopped: the login is refused and nothing is shown", r.stderr.strip()[:100])
    run(["docker", "start", REC])
    time.sleep(3)
    r = ssh(key, cert, "select 1 as back")
    check(r.returncode == 0 and "back" in r.stdout and len(recordings()) > n0, "recorder started again: the same certificate works again (positive control)", r.stderr.strip()[:80])

    print("3. Nothing but one statement")
    for label, stmt in (("the psql shell escape", "\\! id"), ("a shell escape after a statement", "select 1; \\! id"), ("a pipe to a program", "\\o | cat")):
        r = ssh(key, cert, stmt)
        check(r.returncode != 0 and "uid=" not in r.stdout + r.stderr and "refused" in r.stderr, f"{label} is refused", r.stderr.strip()[:90])
    r = ssh(key, cert, None)
    check(r.returncode != 0 and "no command" in r.stderr, "a login without a command (a shell) is refused", r.stderr.strip()[:90])
    r = ssh(key, cert, "select 1", extra=("-t", "-t"))
    check("uid=" not in r.stdout and "pty allocation request failed" in r.stderr.lower(), "a forced pty is refused and gives no shell", r.stderr.strip()[:80])
    r = ssh(key, cert, None, extra=("-W", "historian:5432"))
    check(r.returncode != 0 and ("forwarding failed" in r.stderr.lower() or "prohibited" in r.stderr.lower()), "stdio forwarding (-W) to the historian is refused", r.stderr.strip()[:90])
    r = ssh(key, cert, "create table ff30_probe(a int)")
    check(r.returncode != 0 and ("denied" in r.stdout + r.stderr or "read-only" in r.stdout + r.stderr), "a write is refused by the database", (r.stdout + r.stderr).strip()[:90])
    r = ssh(key, cert, "select 1; drop table sample")
    r2 = ssh(key, cert, "select count(*) as still from sample")
    check(r.returncode != 0 and r2.returncode == 0 and "still" in r2.stdout, "a DROP is refused and the table is still there (positive control after)", (r.stdout + r.stderr).strip()[:90])

    print("4. Jump reaches the historian and nothing else")
    probe = ("import socket,sys\ntry:\n socket.create_connection((sys.argv[1],int(sys.argv[2])),timeout=3).close();print('open')\n"
             "except socket.gaierror:print('noname')\nexcept Exception:print('closed')")
    r = run(["docker", "exec", JUMP, "python3", "-c", probe, "historian", "5432"])
    check(r.stdout.strip() == "open", "jump reaches the historian on 5432 (positive control)", r.stdout.strip() + r.stderr.strip()[:60])
    for host, port in (("gateway", "4840"), ("plc-control", "502"), ("plc-safety", "502"), ("scada", "1881"), ("collector", "9000"), ("opcua-sup", "4841"), ("fw-cell", "4840")):
        r = run(["docker", "exec", JUMP, "python3", "-c", probe, host, port])
        check(r.stdout.strip() == "noname", f"jump cannot even resolve {host} (no shared network)", r.stdout.strip() + r.stderr.strip()[:60])

    print("5. The operator ends a live session")
    p = ssh(key, cert, "select pg_sleep(14)", popen=True)
    time.sleep(3)
    live = dsh(JUMP, f"ls /tmp/sess 2>&1").stdout
    check(f"{who}." in live, "before the operator acts, the session is live on jump (marker present)", live.strip()[:80])
    t0 = time.time()
    r = ps("jump-end.ps1", "-Principal", who, "-Certificate", str(cert))
    check(r.returncode == 0, "the operator end script runs", (r.stderr or r.stdout).strip()[:120])
    try:
        p.communicate(timeout=12)
        took = time.time() - t0
        check(p.returncode != 0 and took < 9, "the live session is cut before its statement would have finished", f"{took:.1f}s rc={p.returncode}")
    except subprocess.TimeoutExpired:
        p.kill()
        check(False, "the live session is cut before its statement would have finished", "still running after 12 s")
    time.sleep(1)
    cut = [n for n in recordings() if f"-{who}-" in n]
    ended = [n for n in cut if "terminated by the operator" in dec(read_rec(n), "o")]
    check(len(ended) >= 1, "the recording says the operator ended it", f"{len(cut)} recordings, {len(ended)} with the line")
    r = ssh(key, cert, "select 1")
    check(denied(r), "the revoked certificate cannot reconnect", r.stderr.strip()[:80])
    pr = (PLANT / "jump" / "runtime" / "principals").read_text().split()
    check(who not in pr, "the principal left the list: a new certificate needs a new approval", str(pr))
    key2 = keypair("alice2")
    c2 = sign(Path(str(key2) + ".pub"), who, "+30m", serial=9100)
    r = ssh(key2, c2, "select 1")
    check(denied(r), "a fresh CA certificate for the removed principal is refused too", r.stderr.strip()[:80])

    print("6. Evidence in the daemon's own log")
    lg = run(["docker", "logs", JUMP])
    txt = lg.stdout + lg.stderr
    check(f"ID {who}-" in txt and "Accepted publickey for vendor" in txt, "sshd logged the accepted certificate with its ID", "")
    check(txt.count("Accepted publickey") >= 2, "sshd accepted the approved certificate more than once, and the log shows each (positive control)", str(txt.count("Accepted publickey")))

    print(f"\n{fails} failed.")
    print("FF-30 pass (the vendor's door is open on approval only, recorded, terminable, and one statement wide)" if fails == 0
          else "FF-30 FAIL: write SYMPTOM / CAUSE / FIX in docs/runs/NOTES.md before changing anything.")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
