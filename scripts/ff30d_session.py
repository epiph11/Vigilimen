#!/usr/bin/env python3
"""FF-30d - the vendor's session wrapper (plant/jump/session.py), without Docker and without sshd. ADR-021 point 4.

Drives session.py as sshd's ForceCommand would (SSH_ORIGINAL_COMMAND, SSH_USER_AUTH with a REAL certificate made here with
ssh-keygen), against the REAL recorder (plant/jump/recorder.py) and a stand-in psql. Proves: what is refused and that the
client is never started for it; fail closed when the recorder is absent or does not answer OK; the principal comes from the
certificate; input and output are recorded before the vendor sees the output; a stuck statement is stopped; the operator's
SIGTERM ends the session and the recording says so; and (self-test) that the refusal checks can fail.
Does NOT prove: sshd, certificates being accepted or revoked, the network, the real psql: that is the live case, FF-30.
Linux only (the wrapper uses /tmp, process groups and SIGTERM, as it does in the jump container). On Windows, run it in the
jump image, which has the real Alpine python and ssh-keygen; from the repository root, in PowerShell:
    docker run --rm --entrypoint python3 -v "${PWD}:/repo:ro" vigilimen-plant-jump /repo/scripts/ff30d_session.py
On Linux or WSL: python3 scripts/ff30d_session.py        (needs ssh-keygen on the PATH)
"""
from __future__ import annotations

import base64
import importlib.util
import os
import signal
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SESSION = ROOT / "plant" / "jump" / "session.py"
RECORDER = ROOT / "plant" / "jump" / "recorder.py"
fails = 0


def check(ok: bool, name: str, detail: str = "") -> None:
    global fails
    print(f"  {'PASS' if ok else 'FAIL'}  {name}" + (f"   [{detail}]" if detail else ""))
    fails += 0 if ok else 1


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def load(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def make_cert(tmp: Path, principal: str) -> Path:
    """A real user certificate, and the file sshd writes for ExposeAuthInfo ("publickey <type> <base64>")."""
    ca, key = tmp / "ca", tmp / f"key-{principal}"
    if not ca.exists():
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(ca)], check=True)
    subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(key)], check=True)
    subprocess.run(["ssh-keygen", "-q", "-s", str(ca), "-I", f"id-{principal}", "-n", principal, "-V", "+30m", f"{key}.pub"], check=True)
    typ, b64 = (tmp / f"key-{principal}-cert.pub").read_text().split()[:2]
    auth = tmp / f"auth-{principal}"
    auth.write_text(f"publickey {typ} {b64}\n")
    return auth


FAKE_PSQL = """#!/usr/bin/env python3
import os, sys, time
open({mark!r}, "a").write("ran\\n")
cmd = sys.argv[sys.argv.index("-c") + 1]
if "sleep" in cmd:
    time.sleep(30)
elif "bigout" in cmd:
    sys.stdout.write("x" * 200000)
else:
    sys.stdout.write("RESULT[" + cmd + "]\\nARGS " + " ".join(sys.argv[1:-1]) + "\\nPGOPTIONS " + os.environ.get("PGOPTIONS", "") + "\\n")
"""


class Rig:
    def __init__(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="ff30d-"))
        self.rec_dir = self.tmp / "rec"
        self.rec_dir.mkdir()
        self.mark = self.tmp / "psql-ran"
        self.psql = self.tmp / "psql"
        self.psql.write_text(FAKE_PSQL.format(mark=str(self.mark)))
        self.psql.chmod(0o755)
        self.port = free_port()
        self.srv = None

    def start_recorder(self, port: int | None = None) -> None:
        env = {**os.environ, "RECORDINGS_DIR": str(self.rec_dir), "RECORDER_PORT": str(port or self.port), "RECORDER_IDLE": "20"}
        self.srv = subprocess.Popen([sys.executable, "-B", str(RECORDER)], env=env, stdout=subprocess.DEVNULL)
        for _ in range(50):
            try:
                socket.create_connection(("127.0.0.1", port or self.port), timeout=0.2).close()
                return
            except OSError:
                time.sleep(0.1)
        raise RuntimeError("the recorder did not start")

    def stop_recorder(self) -> None:
        if self.srv:
            self.srv.terminate()
            self.srv.wait(timeout=5)
            self.srv = None

    def run(self, cmd, auth: Path | None, port: int | None = None, extra: dict | None = None, wait: bool = True):
        env = {"PATH": os.environ["PATH"], "RECORDER_HOST": "127.0.0.1", "RECORDER_PORT": str(port or self.port),
               "PSQL_BIN": str(self.psql), "PYTHONDONTWRITEBYTECODE": "1", **(extra or {})}
        if cmd is not None:
            env["SSH_ORIGINAL_COMMAND"] = cmd
        if auth is not None:
            env["SSH_USER_AUTH"] = str(auth)
        p = subprocess.Popen([sys.executable, "-B", str(SESSION)], env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        if not wait:
            return p
        out, err = p.communicate(timeout=40)
        return p.returncode, out.decode(errors="replace"), err.decode(errors="replace")

    def recordings(self) -> list[Path]:
        # newest last, by modification time: names carry a one-second timestamp then a random id, so name order is not time order
        return sorted(self.rec_dir.glob("*.rec"), key=lambda f: f.stat().st_mtime_ns)

    def last_lines(self, wait_end: bool = True) -> list[list[str]]:
        # the wrapper's exit means the recorder confirmed input and output (sync); its own "end" line follows the close
        for _ in range(40):
            files = self.recordings()
            lines = [ln.split(" ", 2) for ln in files[-1].read_text().splitlines()] if files else []
            if not wait_end or (lines and lines[-1][1] == "end"):
                return lines
            time.sleep(0.1)
        return lines

    def ran(self) -> bool:
        return self.mark.exists()

    def reset_mark(self) -> None:
        if self.mark.exists():
            self.mark.unlink()


def dec(lines, direction) -> str:
    return "".join(base64.b64decode(l[2]).decode(errors="replace") for l in lines if len(l) == 3 and l[1] == direction)


def refusal_table(mod) -> list[tuple[str, str | None, bool]]:
    """(label, statement, must be refused)"""
    return [
        ("a plain SELECT is allowed (positive control)", "select 1", False),
        ("a multi-line SELECT with quotes and a colon is allowed (positive control)", "select 'a:b',\n now()", False),
        ("a read of the vendor view of the historian is allowed (positive control)", "select count(*) from sample", False),
        ("no command at all (an interactive login) is refused", None, True),
        ("an empty command is refused", "   ", True),
        ("psql shell escape \\! is refused", "\\! id", True),
        ("a shell escape after a statement is refused", "select 1; \\! id", True),
        ("a pipe to a program (\\o |) is refused", "\\o | cat", True),
        ("\\copy is refused", "\\copy sample to '/tmp/x'", True),
        ("\\i (read a file) is refused", "\\i /etc/passwd", True),
        ("a backslash inside a string literal is refused (the rule is blunt on purpose)", "select 'a\\b'", True),
        ("a NUL byte is refused", "select 1\x00; \\! id", True),
        ("an over-long statement is refused", "select " + "1+" * 1500 + "1", True),
        ("a control character is refused", "select 1\x1b[2J", True),
    ]


def main() -> int:
    if os.name == "nt":
        print("This test drives session.py, which is written for Linux (the jump container). Run it in the jump image:\n"
              '  docker run --rm --entrypoint python3 -v "${PWD}:/repo:ro" vigilimen-plant-jump /repo/scripts/ff30d_session.py\n'
              "(from the repository root, in PowerShell, after: docker compose --profile remote build jump). Stopped.")
        return 2
    if subprocess.run(["ssh-keygen", "-?"], capture_output=True).returncode not in (0, 1):
        print("ssh-keygen is needed (OpenSSH client). Stopped.")
        return 2
    mod = load(SESSION, "session_under_test")
    rig = Rig()
    auth = make_cert(rig.tmp, "alice")
    rig.start_recorder()
    try:
        print("1. Which statements may run (the pure rule)")
        for label, stmt, must_refuse in refusal_table(mod):
            why = mod.refuse_reason(stmt)
            check((why is not None) == must_refuse, label, why or "")

        print("2. Through the wrapper: allowed statement, recorded, run with the safe options")
        rig.reset_mark()
        code, out, err = rig.run("select 1", auth)
        lines = rig.last_lines()
        check(code == 0 and rig.ran(), "an allowed statement runs and exits 0", f"exit={code} err={err.strip()[:80]}")
        check("RESULT[select 1]" in out, "the vendor sees the client's output")
        check("-X" in out and "default_transaction_read_only=on" in out and "statement_timeout=15000" in out,
              "psql is started with -X, a statement timeout and a read-only default", out.replace("\n", " | ")[:140])
        check(dec(lines, "i") == "select 1", "the statement is in the recording", dec(lines, "i"))
        check(dec(lines, "o") == out, "the recording holds exactly the output the vendor saw")
        check(len(lines) >= 4 and lines[0][1] == "start" and lines[-1][1] == "end", "the recording starts and ends with the recorder's own lines")
        order = [l[1] for l in lines]
        check(order.index("i") < order.index("o"), "the input is recorded before the output")
        check("-alice-" in rig.recordings()[-1].name and "principal=alice" in rig.recordings()[-1].read_text(),
              "the principal in the recording is the certificate's", rig.recordings()[-1].name)

        print("3. Refused statements: psql is never started, and the refusal is recorded")
        for label, stmt, must_refuse in refusal_table(mod):
            if not must_refuse or stmt is None or "\x00" in stmt:
                continue
            rig.reset_mark()
            code, out, err = rig.run(stmt, auth)
            lines = rig.last_lines()
            check(code == 1 and not rig.ran() and out == "" and "refused" in err and "refused" in dec(lines, "o"),
                  f"refused, client not started, refusal recorded: {label}", f"exit={code} ran={rig.ran()}")
        rig.reset_mark()
        code, out, err = rig.run(None, auth)
        check(code == 1 and not rig.ran() and "no command" in err, "no SSH_ORIGINAL_COMMAND (a shell login): refused, client not started")

        print("4. Fail closed")
        rig.reset_mark()
        code, out, err = rig.run("select 1", auth, port=free_port())      # nothing listens there
        check(code == 1 and not rig.ran() and out == "", "recorder unreachable: nothing runs, nothing is shown", f"exit={code} {err.strip()[:70]}")
        silent = free_port()
        s = socket.socket(); s.bind(("127.0.0.1", silent)); s.listen(1)
        rig.reset_mark()
        code, out, err = rig.run("select 1", auth, port=silent)           # accepts, never answers OK
        s.close()
        check(code == 1 and not rig.ran() and out == "", "recorder does not answer OK: nothing runs", f"exit={code} {err.strip()[:70]}")
        rig.reset_mark()
        code, out, err = rig.run("select 1", None)
        check(code == 1 and not rig.ran() and "principal" in err, "no certificate information: refused, nothing runs")
        bad = rig.tmp / "auth-plainkey"
        bad.write_text("publickey ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIPlainKeyNotACertificate0000000000000000000\n")
        rig.reset_mark()
        code, out, err = rig.run("select 1", bad)
        check(code == 1 and not rig.ran(), "a plain key without a certificate: refused, nothing runs")
        rig.reset_mark()
        code, out, err = rig.run("select 1", rig.tmp / "does-not-exist")
        check(code == 1 and not rig.ran(), "an auth file that does not exist: refused, nothing runs")

        print("5. Limits: output size, stuck statement, operator termination")
        rig.reset_mark()
        code, out, err = rig.run("select bigout", auth)
        lines = rig.last_lines()
        check(code == 0 and len(out) < 70000 and "cut at 64 KB" in out, "200 KB of output is cut at 64 KB", f"len={len(out)}")
        check(dec(lines, "o") == out, "the recording of the cut output equals what the vendor saw")
        t0 = time.time()
        code, out, err = rig.run("select sleep", auth, extra={"STATEMENT_TIMEOUT_MS": "500"})
        check("ran too long" in out and time.time() - t0 < 15, "a statement that outlives its timeout is stopped", f"{time.time() - t0:.1f}s")
        p = rig.run("select sleep", auth, wait=False)
        for _ in range(50):
            if list(Path("/tmp/sess").glob("alice.*")):
                break
            time.sleep(0.1)
        markers = list(Path("/tmp/sess").glob("alice.*"))
        check(len(markers) >= 1, "a live session leaves a marker the end script can find", str([m.name for m in markers]))
        for m in markers:
            os.kill(int(m.name.rsplit(".", 1)[1]), signal.SIGTERM)
        try:
            p.communicate(timeout=10)
            code = p.returncode
        except subprocess.TimeoutExpired:
            p.kill(); code = None
        lines = rig.last_lines()
        check(code == 143, "SIGTERM ends the session (exit 143)", f"exit={code}")
        check("terminated by the operator" in dec(lines, "o"), "the recording says the operator ended it")
        check(not list(Path("/tmp/sess").glob("alice.*")), "the marker is removed")
        time.sleep(0.3)
        ps = subprocess.run(["pgrep", "-f", str(rig.psql)], capture_output=True, text=True).stdout.split()
        check(ps == [], "the client process is gone too", f"left: {ps}")

        print("6. Self-test: the refusal checks must be able to fail")
        src = SESSION.read_text()
        weak = src.replace('if "\\\\" in cmd:', 'if False:', 1)
        check(weak != src, "the weakened copy differs from the original (the backslash rule is removed)")
        wpath = rig.tmp / "session_weak.py"
        wpath.write_text(weak)
        wmod = load(wpath, "session_weak")
        broke = [l for l, s, m in refusal_table(wmod) if m and (wmod.refuse_reason(s) is None)]
        check(len(broke) >= 6, "without the backslash rule the escape cases are accepted, so section 1 would FAIL", f"{len(broke)} cases accepted")
    finally:
        rig.stop_recorder()
    print(f"\n{fails} failed.")
    print("FF-30d pass (the wrapper refuses, fails closed and records)" if fails == 0 else "FF-30d FAIL: write SYMPTOM / CAUSE / FIX in docs/runs/NOTES.md before changing anything.")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
