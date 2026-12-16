#!/bin/sh
# jump entrypoint: check what the operator must provide, make the host key and the psql settings on the tmpfs, run sshd.
set -eu
R=/etc/ssh/runtime
for f in ca.pub principals revoked.krl; do
  if [ ! -r "$R/$f" ]; then
    echo "jump: $R/$f is missing. Run plant\\tools\\jump-ca-init.ps1 first (it creates the CA, the principals list and an empty revocation list)." >&2
    exit 1
  fi
done
[ -s "$R/ca.pub" ] || { echo "jump: $R/ca.pub is empty" >&2; exit 1; }

# The host key lives on the tmpfs: a new one at every start. The test reads its public half from the container (FF-30).
ssh-keygen -q -t ed25519 -N '' -f /tmp/ssh_host_ed25519_key

# sshd gives the session a clean environment, so psql's settings are left for session.py in a file only this uid can read.
umask 077
{
  echo "PGHOST=${PGHOST:-historian}"
  echo "PGUSER=${PGUSER:-vendor_ro}"
  echo "PGDATABASE=${PGDATABASE:-vigilimen}"
  [ -z "${VENDOR_DB_PASSWORD:-}" ] || echo "PGPASSWORD=${VENDOR_DB_PASSWORD}"
} > /tmp/pgenv
unset VENDOR_DB_PASSWORD

exec /usr/sbin/sshd -D -e -f /etc/ssh/sshd_config
