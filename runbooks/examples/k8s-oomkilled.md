# Kubernetes pod OOMKilled

## Symptoms
`kubectl describe pod` shows `Reason: OOMKilled`, `Exit Code: 137` and `CrashLoopBackOff`, and
the restart count of the container keeps going up.

## Cause
The container used more memory than its limit, so the kernel killed it (exit code 137). For
order-worker this happens when the product cache grows above 1 GB.

## Fix
1. Set `CACHE_MAX_ITEMS=500000` in `deploy/order-worker/values.yaml`.
2. Raise the memory limit to `3Gi` in the same file.
3. Roll out with `make deploy-worker` and watch `kubectl top pod`.
