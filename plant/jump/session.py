#!/usr/bin/env python3
"""session.py - the vendor's one command, recorded before and after it runs (ADR-021 point 4, amendment 9 Dec 2026).

sshd runs this as the ForceCommand. The vendor never gets a shell: SSH_ORIGINAL_COMMAND is one SQL statement.
  1. no command, a backslash, a NUL, an over-long statement  -> refused (psql meta-commands such as \\! run a shell on jump);
  2. the recording stream to jump-recorder is opened first; no "OK" -> nothing runs (fail closed);
  3. the statement is recorded and confirmed on disk (sync), then run as `psql -X -c` with a statement timeout; the output is
     recorded and confirmed BEFORE the vendor sees it, so nothing the vendor reads is unrecorded;
  4. SIGTERM (the operator's end script) kills psql, records "terminated" and exits.
It writes a marker /tmp/sess/<principal>.<pid> so the end script can find one individual's live session.
Who the vendor is comes from the certificate (ExposeAuthInfo), never from anything the vendor sends.
"""
from __future__ import annotations

import base64
import json
import os
import re
import signal
import socket
import subprocess
import sys
import uuid

RECORDER = (os.environ.get("RECORDER_HOST", "jump-recorder"), int(os.environ.get("RECORDER_PORT", "9000")))
PSQL = os.environ.get("PSQL_BIN", "psql")
MAX_CMD = 2000
MAX_OUT = 64 * 1024
CHUNK = 32 * 1024
STMT_TIMEOUT_MS = int(os.environ.get("STATEMENT_TIMEOUT_MS", "15000"))   # the same 15 s the role itself carries (migration 002)
PG_ENV_FILE = os.environ.get("PG_ENV_FILE", "/tmp/pgenv")
PRINCIPAL_OK = re.compile(r"^[a-z0-9][a-z0-9._-]{0,31}$")


def refuse_reason(cmd: str | None) -> str | None:
    """None when the statement may run; otherwise why not. Pure function: tested without ssh or Docker (FF-30d)."""
    if cmd is None or not cmd.strip():
        return "no command: this door runs one SQL statement per connection and offers no shell"
    if len(cmd) > MAX_CMD:
        return f"statement longer than {MAX_CMD} characters"
    if "\x00" in cmd:
        return "NUL byte"
    if "\\" in cmd:
        return "backslash: psql meta-commands are not allowed (they run a shell)"
    if any(ord(c) < 32 and c not in "\t\n\r" for c in cmd):
        return "control character"
    return None


def principal_from_auth(auth_file: str | None) -> str | None:
    """The certificate's principal, read from the file sshd writes for ExposeAuthInfo. None if it cannot be established."""
    if not auth_file or not os.path.isfile(auth_file):
        return None
    try:
        for line in open(auth_file, encoding="ascii"):
            parts = line.split()
            if len(parts) >= 3 and parts[0] == "publickey" and "cert" in parts[1]:
                tmp = f"/tmp/cert-{uuid.uuid4().hex}.pub"
                with open(tmp, "w", encoding="ascii") as f:
                    f.write(f"{parts[1]} {parts[2]}\n")
                try:
                    out = subprocess.run(["ssh-keygen", "-L", "-f", tmp], capture_output=True, text=True, timeout=5).stdout
                finally:
                    os.unlink(tmp)
                m = re.search(r"Principals:\s*\n\s+(\S+)\s*\n", out)
                return m.group(1) if m and PRINCIPAL_OK.match(m.group(1)) else None
    except (OSError, subprocess.SubprocessError, UnicodeDecodeError):
        return None
    return None


def pg_settings() -> dict[str, str]:
    """Where psql connects. sshd gives a session a clean environment, so the entrypoint leaves these in a 0600 file on the
    tmpfs (PG_ENV_FILE, KEY=VALUE lines); defaults are the historian on its access segment and the vendor's read-only role."""
    out = {"PGHOST": "historian", "PGPORT": "5432", "PGUSER": "vendor_ro", "PGDATABASE": "vigilimen"}
    try:
        for line in open(PG_ENV_FILE, encoding="utf-8"):
            k, sep, v = line.rstrip("\n").partition("=")
            if sep and k in ("PGHOST", "PGPORT", "PGUSER", "PGPASSWORD", "PGDATABASE"):
                out[k] = v
    except OSError:
        pass
    return out


class Recorder:
    def __init__(self, principal: str, session: str):
        self.sock = socket.create_connection(RECORDER, timeout=5)
        self.sock.settimeout(10)
        self.sock.sendall(json.dumps({"principal": principal, "session": session}).encode() + b"\n")
        ans = b""
        while not ans.endswith(b"\n"):
            c = self.sock.recv(1)
            if not c:
                break
            ans += c
        if ans != b"OK\n":
            raise OSError(f"recorder did not acknowledge: {ans!r}")

    def put(self, direction: str, data: bytes) -> None:
        for i in range(0, max(len(data), 1), CHUNK):
            self.sock.sendall(f"{direction} ".encode() + base64.b64encode(data[i:i + CHUNK]) + b"\n")

    def sync(self) -> None:
        """Returns only when the recorder confirms every earlier line is on disk; otherwise OSError (fail closed)."""
        self.sock.sendall(b"s\n")
        ans = b""
        while not ans.endswith(b"\n"):
            c = self.sock.recv(1)
            if not c:
                break
            ans += c
        if ans != b"S\n":
            raise OSError(f"recorder did not confirm: {ans!r}")

    def close(self) -> None:
        try:
            self.sock.close()
        except OSError:
            pass


def main() -> int:
    cmd = os.environ.get("SSH_ORIGINAL_COMMAND")
    principal = principal_from_auth(os.environ.get("SSH_USER_AUTH"))
    if principal is None:
        sys.stderr.write("jump: refused: the certificate carries no usable principal\n")
        return 1
    session = uuid.uuid4().hex[:16]
    try:
        rec = Recorder(principal, session)
    except OSError as e:
        sys.stderr.write(f"jump: refused: the session cannot be recorded ({e})\n")   # fail closed: nothing has run
        return 1

    os.makedirs("/tmp/sess", exist_ok=True)
    marker = f"/tmp/sess/{principal}.{os.getpid()}"
    open(marker, "w").close()
    child: list[subprocess.Popen] = []

    def on_term(signum, frame):                      # the operator ended the session
        for p in child:
            try:
                os.killpg(p.pid, signal.SIGKILL)
            except OSError:
                pass
        try:
            rec.put("o", b"[session terminated by the operator]\n")
        except OSError:
            pass
        rec.close()
        try:
            os.unlink(marker)
        except OSError:
            pass
        os._exit(143)

    signal.signal(signal.SIGTERM, on_term)
    try:
        try:
            rec.put("i", (cmd or "").encode("utf-8", "replace"))
            rec.sync()                               # the statement is on disk before anything runs
            why = refuse_reason(cmd)
            if why:
                msg = f"jump: refused: {why}\n".encode()
                rec.put("o", msg)
                rec.sync()                           # recorded first, then shown
                sys.stderr.write(msg.decode())
                return 1
            pg = pg_settings()
            env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "PGCONNECT_TIMEOUT": "5", **pg,
                   "PGOPTIONS": f"-c statement_timeout={STMT_TIMEOUT_MS} -c default_transaction_read_only=on",
                   }
            p = subprocess.Popen([PSQL, "-X", "-q", "-v", "ON_ERROR_STOP=1", "-c", cmd], env=env, stdin=subprocess.DEVNULL,
                                 stdout=subprocess.PIPE, stderr=subprocess.STDOUT, start_new_session=True)
            child.append(p)
            try:
                out, _ = p.communicate(timeout=STMT_TIMEOUT_MS / 1000 + 5)
            except subprocess.TimeoutExpired:
                os.killpg(p.pid, signal.SIGKILL)
                out = b"jump: the statement ran too long and was stopped\n"
            if len(out) > MAX_OUT:
                out = out[:MAX_OUT] + b"\n[output cut at 64 KB]\n"
            rec.put("o", out)
            rec.sync()                               # the recorder has it, on disk, before the vendor does
            sys.stdout.buffer.write(out)
            sys.stdout.buffer.flush()
            return 0 if p.returncode == 0 else 2
        except OSError as e:
            sys.stderr.write(f"jump: the recording failed, the session ends ({e})\n")
            return 1
    finally:
        rec.close()
        try:
            os.unlink(marker)
        except OSError:
            pass


if __name__ == "__main__":
    sys.exit(main())
