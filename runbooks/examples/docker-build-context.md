# Docker build cannot find package.json

## Symptoms
`docker build` stops at `RUN npm ci` with `npm ERR! code ENOENT` and
`no such file or directory, open '/app/package.json'`. The build ends with exit code 254.

## Cause
The Dockerfile runs `npm ci` before `package.json` is copied. `COPY src/ ./` copies only the
source folder, and `package.json` is in the repo root.

## Fix
1. Put `COPY package.json package-lock.json ./` above `RUN npm ci`.
2. Build from the repo root with `make image`, not from inside `src/`.
3. Check that `.dockerignore` does not exclude `package.json`.
