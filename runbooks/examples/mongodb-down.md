# Trendify backend cannot reach MongoDB

## Symptoms
The `mern-backend` log shows `Error fetching products MongooseError: Operation products.find()
buffering timed out after 10000ms`, `MongoServerSelectionError`, `MongoNetworkError` or
`getaddrinfo ENOTFOUND mongo`. The shop shows no products and nginx logs HTTP 500 for
`/products/`.

## Cause
The `mern-mongo` container is stopped, so the backend has no database. The backend itself keeps
running and its health check stays green, because `/health` answers 200 without a database.

## Fix
1. Check the container: `docker ps -a --filter name=mern-mongo`.
2. If it is stopped, start it with `docker start mern-mongo`; the backend reconnects by itself.
3. Check that `curl http://localhost:3000/health` shows `"database":"connected"`.
4. Find out why it stopped: `uv run incident docker mern-mongo --since 1h`.
