# Postgres connection refused

## Symptoms
The app logs `connection refused` or `psycopg2.OperationalError` for port 5432, connection
attempts fail again and again, and `/ready` returns 503 because the database is unavailable.

## Cause
The primary Postgres server stopped, or the app still points at the old host. The primary is
`db-primary.internal`; `db.internal` is only an alias and goes stale after a failover.

## Fix
1. Check the primary: `pg_isready -h db-primary.internal -p 5432`.
2. If it is down, restart it with `make db-restart` from the infra repo.
3. If it is up, set `DB_HOST=db-primary.internal` in the app and redeploy.
