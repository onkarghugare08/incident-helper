# Nginx upstream timed out (502/504)

## Symptoms
The nginx error log shows `upstream timed out (110: Connection timed out) while reading response
header from upstream`, or `connect() failed (111: Connection refused) while connecting to
upstream`. Users see 502 and 504 errors.

## Cause
All shop-api workers are busy with slow report queries, so new requests wait until nginx gives
up. Raising the nginx timeout only hides the problem.

## Fix
1. Look for slow requests: `curl http://10.0.1.15:8000/debug/slow`.
2. Add workers with `./scripts/scale-shop-api.sh 6` (the default is 2).
3. If it continues, pause the reports with `make reports-pause`.
