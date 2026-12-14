#!/usr/bin/env python3
"""FF-30c - the vendor's database role is read-only (needs Docker; run on the project machine). ADR-021 point 6.

Needs the stack up and the role applied:   cd plant ; powershell -File tools\\apply-vendor-role.ps1
Usage:                                     python scripts/ff30c_vendor_role.py

Runs psql INSIDE the historian container as vendor_ro, over TCP to the container's own hostname (a connection to 127.0.0.1
is trusted in the image and would prove nothing about the password). Proves: the role can read; it can write nothing,
create nothing, run nothing on the server, read no password hash; a wrong password is refused. Then it grants ONE write to
the role on purpose and checks that the same test now FAILS: a test that cannot see a write proves nothing. The grant is
revoked at the end, whatever happens.
"""
from __future__ import annotations

import subprocess
import sys

H = "vigilimen-historian"
PW = "v3nd0r-demo"
fails = 0


def sh(args: list[str]) -> tuple[int, str]:
    p = subprocess.run(args, capture_output=True, text=True, timeout=120)
    return p.returncode, (p.stdout + p.stderr).strip()


def vendor(sql: str, pw: str = PW) -> tuple[int, str]:
    return sh(["docker", "exec", "-e", f"PGPASSWORD={pw}", H, "psql", "-X", "-h", "historian", "-U", "vendor_ro", "-d", "vigilimen", "-v", "ON_ERROR_STOP=1", "-At", "-c", sql])


def admin(sql: str) -> tuple[int, str]:
    return sh(["docker", "exec", H, "psql", "-X", "-U", "vigilimen", "-d", "vigilimen", "-v", "ON_ERROR_STOP=1", "-At", "-c", sql])


def check(ok: bool, name: str, detail: str = "") -> None:
    global fails
    print(f"  {'PASS' if ok else 'FAIL'}  {name}" + (f"   [{detail[:150]}]" if detail else ""))
    fails += 0 if ok else 1


def denied(sql: str, name: str, word: str = "permission denied") -> None:
    rc, out = vendor(sql)
    check(rc != 0 and word in out, name, out.replace("\n", " "))


def main() -> int:
    print("FF-30c - the vendor's read-only role\n")
    rc, out = sh(["docker", "inspect", "-f", "{{.State.Health.Status}}", H])
    if out != "healthy":
        print(f"STOPPED: {H} is not healthy ({out}). docker compose up -d")
        return 2
    rc, out = admin("SELECT rolname FROM pg_roles WHERE rolname = 'vendor_ro'")
    if out != "vendor_ro":
        print("STOPPED: the role does not exist. Run: powershell -File plant\\tools\\apply-vendor-role.ps1")
        return 2

    print("Positive controls (without these, the refusals prove nothing):")
    rc, out = vendor("SELECT count(*) FROM tag")
    check(rc == 0 and out.isdigit() and int(out) > 0, "vendor_ro logs in with its password and reads tag", out)
    rc, out = vendor("SELECT count(*) FROM sample")
    check(rc == 0 and out.isdigit(), "vendor_ro reads the hypertable sample", out)
    rc, out = vendor("SELECT count(*) FROM alarm_event")
    check(rc == 0 and out.isdigit(), "vendor_ro reads alarm_event", out)

    print("\nRefusals, layer 1 (default_transaction_read_only: a plain write is refused as read-only):")
    rc, out = vendor("SELECT 1", pw="not-the-password")
    check(rc != 0 and "authentication failed" in out, "a wrong password is refused", out.replace("\n", " "))
    W = {
        "INSERT": "INSERT INTO asset (asset_id, level, display_name) VALUES ('zz-ff30', 'site', 'x')",
        "UPDATE": "UPDATE asset SET display_name = display_name",
        "DELETE": "DELETE FROM asset",
        "TRUNCATE": "TRUNCATE sample",
        "CREATE TABLE": "CREATE TABLE zz_ff30 (a int)",
        "DROP TABLE": "DROP TABLE asset",
        "ALTER TABLE": "ALTER TABLE asset ADD COLUMN zz int",
    }
    for k, q in W.items():
        denied(q, f"{k} is refused (layer 1)", "read-only transaction")
    print("\nRefusals, layer 2 (the role switches layer 1 off for its transaction; only the privileges are left):")
    RW = "BEGIN; SET TRANSACTION READ WRITE; "
    for k, q in W.items():
        denied(RW + q, f"{k} is refused by privileges even in a read-write transaction", "permission denied" if k in ("INSERT", "UPDATE", "DELETE", "TRUNCATE", "CREATE TABLE") else "must be owner")
    print("\nOther refusals:")
    denied("COPY (SELECT 1) TO PROGRAM 'id'", "COPY ... TO PROGRAM (run a command on the server) is refused", "")
    denied("SELECT pg_read_file('/etc/passwd')", "reading a server file is refused")
    denied("SELECT * FROM pg_authid", "reading the password hashes is refused")
    denied(RW + "ALTER ROLE vendor_ro SUPERUSER", "promoting itself is refused", "")
    denied(RW + "CREATE EXTENSION IF NOT EXISTS dblink", "creating an extension is refused", "")
    rc, out = vendor("SELECT pg_sleep(20)")
    check(rc != 0 and "statement timeout" in out, "a statement over 15 s is cancelled by the role's statement_timeout", out.replace("\n", " "))

    print("\nSelf-test: can this test see a write? Grant one on purpose:")
    ins = "INSERT INTO asset (asset_id, level, display_name) VALUES ('zz-ff30', 'site', 'x')"
    try:
        admin("GRANT INSERT ON asset TO vendor_ro")
        rc, out = vendor(RW + ins + "; ROLLBACK")
        check(rc == 0, "with INSERT granted, a read-write INSERT succeeds (rolled back): the test can see a write", out.replace("\n", " "))
        denied(ins, "with INSERT granted, a plain INSERT is still refused by layer 1", "read-only transaction")
    finally:
        admin("REVOKE INSERT ON asset FROM vendor_ro")
    denied(RW + ins, "after the revoke, the read-write INSERT is refused by privileges again", "permission denied")
    rc, out = admin("SELECT count(*) FROM asset WHERE asset_id = 'zz-ff30'")
    check(out == "0", "no test row was left behind", out)

    print(f"\n{fails} failed.")
    print("FF-30c pass (vendor_ro is read-only)." if not fails else "FF-30c FAIL: write SYMPTOM / CAUSE / FIX in docs/runs/NOTES.md before changing anything.")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
