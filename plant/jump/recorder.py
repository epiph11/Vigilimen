#!/usr/bin/env python3
"""jump-recorder - writes the vendor's session where the vendor cannot reach it (ADR-021 point 4, amended 9 Dec 2026).

Why a separate container: jump runs sshd as an unprivileged user (FF-22), so the vendor's session runs as the same uid as
anything else inside jump and could rewrite its own recording. Here the recording volume belongs to another uid in another
container; jump can only SEND to this listener (net_jump_rec holds exactly these two services).

Protocol (TCP, port 9000, one session per connection):
  1. client sends one JSON line {"principal": "...", "session": "..."}; both are validated (no path can be built from them);
  2. the recorder creates the file (exclusive: it never reopens an existing recording), writes a header, fsyncs, answers OK\\n.
     No OK, no session: jump fails closed;
  3. client then sends lines "i <base64>" (what the vendor typed) or "o <base64>" (what the vendor saw). The recorder adds ITS
     OWN timestamp to every line (the vendor cannot backdate), appends it and fsyncs;
  3b. the client may send the line "s": the recorder answers "S\\n" once every earlier line of this connection is on disk
     (each line is fsynced as it is written, so the answer only confirms nothing is still in flight). jump uses it so that
     the vendor sees no output before its recording is confirmed;
  4. a write error, an oversize line, a file over the limit or silence for IDLE seconds closes the connection: jump ends the
     session (fail closed). The recorder never deletes or rewrites anything.
"""
from __future__ import annotations

import base64
import binascii
import json
import os
import re
import socketserver
import sys
import time
from datetime import datetime, timezone

REC_DIR = os.environ.get("RECORDINGS_DIR", "/rec")
PORT = int(os.environ.get("RECORDER_PORT", "9000"))
MAX_LINE = 64 * 1024
MAX_FILE = 10 * 1024 * 1024
IDLE = float(os.environ.get("RECORDER_IDLE", "120"))
PRINCIPAL = re.compile(r"^[a-z0-9][a-z0-9._-]{0,31}$")
SESSION = re.compile(r"^[A-Za-z0-9-]{8,40}$")


def now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


class Handler(socketserver.StreamRequestHandler):
    timeout = IDLE

    def _line(self) -> bytes | None:
        raw = self.rfile.readline(MAX_LINE + 1)
        if not raw or len(raw) > MAX_LINE or not raw.endswith(b"\n"):
            return None
        return raw[:-1]

    def handle(self) -> None:
        try:
            self._session()
        except (OSError, ValueError):                     # timeout, reset, disk error: the session ends, nothing is repaired
            pass

    def _session(self) -> None:
        head = self._line()
        if head is None:
            return
        try:
            h = json.loads(head)
            principal, session = h["principal"], h["session"]
        except (ValueError, KeyError, TypeError):
            self.wfile.write(b"ERR header\n")
            return
        if not (isinstance(principal, str) and isinstance(session, str) and PRINCIPAL.match(principal) and SESSION.match(session)):
            self.wfile.write(b"ERR name\n")
            return
        name = f"{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}-{principal}-{session}.rec"
        fd = os.open(os.path.join(REC_DIR, name), os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_APPEND, 0o640)
        size = 0
        try:
            def put(s: str) -> None:
                nonlocal size
                b = (s + "\n").encode("utf-8")
                size += len(b)
                if size > MAX_FILE:
                    raise ValueError("recording over the limit")
                os.write(fd, b)
                os.fsync(fd)

            put(f"{now()} start principal={principal} session={session} peer={self.client_address[0]}")
            self.wfile.write(b"OK\n")
            self.wfile.flush()
            while True:
                ln = self._line()
                if ln is None:
                    break
                if ln == b"s":                                 # sync: everything before this line is written and fsynced
                    self.wfile.write(b"S\n")
                    self.wfile.flush()
                    continue
                d, _, payload = ln.partition(b" ")
                if d not in (b"i", b"o"):
                    raise ValueError("bad direction")
                try:
                    base64.b64decode(payload, validate=True)
                except (binascii.Error, ValueError):
                    raise ValueError("bad payload")
                put(f"{now()} {d.decode()} {payload.decode('ascii')}")
            put(f"{now()} end")
        finally:
            os.close(fd)


class Server(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True
    request_queue_size = 4


if __name__ == "__main__":
    os.makedirs(REC_DIR, exist_ok=True)
    print(f"jump-recorder: listening on :{PORT}, writing to {REC_DIR}", flush=True)
    with Server(("0.0.0.0", PORT), Handler) as srv:
        srv.serve_forever()
