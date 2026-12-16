-- 002 - the vendor's database role (ADR-021 point 6). Applied by plant/tools/apply-vendor-role.ps1, which passes the
-- password as a psql variable: `psql -v vendor_pw=...`. No credential is written in this file.
-- Idempotent: run it again and the role ends up the same.
--
-- vendor_ro can read, and nothing else. It cannot write because it is never GRANTED a write, not because of a setting:
-- default_transaction_read_only is set too, but any user can switch it off for their own session, so it is not the control.
-- FF-30c proves the refusals, with a positive control, and proves the test can see a write by granting one and watching it fail.
DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'vendor_ro') THEN
    CREATE ROLE vendor_ro LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS NOINHERIT CONNECTION LIMIT 2;
  END IF;
END $$;

SELECT format('ALTER ROLE vendor_ro PASSWORD %L', :'vendor_pw') \gexec

ALTER ROLE vendor_ro SET default_transaction_read_only = on;
ALTER ROLE vendor_ro SET statement_timeout = '15s';
ALTER ROLE vendor_ro SET idle_in_transaction_session_timeout = '15s';

GRANT CONNECT ON DATABASE vigilimen TO vendor_ro;
GRANT USAGE ON SCHEMA public TO vendor_ro;
GRANT SELECT ON ALL TABLES IN SCHEMA public TO vendor_ro;
ALTER DEFAULT PRIVILEGES FOR ROLE vigilimen IN SCHEMA public GRANT SELECT ON TABLES TO vendor_ro;
