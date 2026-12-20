-- Only on the first initialization of an empty volume. Keep administrative
-- access on the container's local socket and run the API as a separate role.
\set ON_ERROR_STOP on
\getenv app_password POSTGRES_PASSWORD
BEGIN;
CREATE EXTENSION IF NOT EXISTS vector WITH SCHEMA public;
CREATE ROLE memweave LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE PASSWORD :'app_password';
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
GRANT USAGE, CREATE ON SCHEMA public TO memweave;
ALTER ROLE postgres PASSWORD NULL;
COMMIT;
\unset app_password
