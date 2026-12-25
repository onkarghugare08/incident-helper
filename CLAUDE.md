# Incident Helper — LangGraph + Ollama log analyzer

A local AI helper for DevOps incidents: give it a log (file, pasted text, later a Docker
container), it finds the errors, groups them, and explains the likely cause and next steps.
Built in phases, the same way as JARVIS (`../AI Agent/CLAUDE.md`), then deployed to AWS.

## Working rules

- **No code is written without a plan.** Every phase gets a written plan in this file,
  which the user approves before implementation starts.
- **Every decision goes into this file** (the "Decisions" section below).
- Build only the current phase. No hooks or abstractions for later phases.
- **Every graph has a visualization**: an auto-generated Mermaid diagram in `docs/`, kept
  fresh by a test. Diagrams are generated from the compiled graph, never hand-drawn.
- Platform: Windows 11, PowerShell. Use `uv` for all Python commands (`uv run ...`).

## Hardware constraints (dev laptop)

Same laptop as JARVIS: i3-1115G4, **8 GB RAM**, no GPU, often under 1 GB free.
Small model only (`qwen2.5:1.5b`), `num_ctx` 2048 (about 6,000 characters in total).

**What this means for logs:** a real log is thousands of lines, so the model must never see
the raw log. Plain Python code does the heavy work (find error lines, group repeats, keep
the top few); the model only explains a short, prepared summary.

## Decisions

| # | Topic | Decision | Why |
|---|-------|----------|-----|
| D1 | Framework | LangGraph, hand-built `StateGraph` | Same as JARVIS D1; explicit nodes extend cleanly to RAG and more sources |
| D2 | Local LLM | Ollama `qwen2.5:1.5b`, `TEMPERATURE=0`, `NUM_CTX=2048`, behind `get_llm()` reading `LLM_PROVIDER` | Proven on this laptop (JARVIS D2, D5); provider can change at deploy time |
| D3 | Python env | `uv`, Python 3.12 pinned | JARVIS D3 |
| D4 | Config | `pydantic-settings` + `.env` (git-ignored) + `.env.example` | JARVIS D9 |
| D5 | Code reuse | New code in this repo, following JARVIS patterns; no imports from `../AI Agent` | The JARVIS folder has no code in it any more (only `CLAUDE.md`, checked 2026-12-25), and separate projects stay independent |
| D6 | Code first, LLM second | Error detection and grouping are deterministic Python. The LLM only gets the top issues (≤ 1,500 chars) | A 1.5B model can't scan thousands of lines in a 2,048-token context; code is exact, fast and testable |
| D7 | Fixed pipeline, no tool routing | Phase 1 graph is `parse → explain`, with no tools for the model to choose | JARVIS showed a 1.5B model skips or mixes up tools (D22, D42); a fixed path always runs |
| D8 | Secret masking | Mask obvious secrets before anything is printed or sent to the model: AWS keys (`AKIA…`), `Bearer` tokens, `password=`/`secret=`/`token=` values, private-key blocks | Logs often hold secrets and output gets pasted into tickets/chats |
| D9 | Interface | CLI (`uv run incident analyze <file>`, or stdin) and FastAPI `POST /analyze`, sharing one graph | Same as JARVIS D4; the API is what gets deployed |
| D10 | Quality | pytest with sample logs in `tests/fixtures/`; offline tests use a fake model; one live test skipped when Ollama is down; a small eval `incident-eval` scores the explanations | JARVIS D8 + Phase 3 eval approach |
| D11 | Model down | If the model call fails, `explain` returns "AI explanation unavailable (…)" and the grouped report is still shown | The grouped evidence is useful on its own; Ollama is often stopped to save RAM |
| D12 | Multi-line errors | Consecutive problem lines are joined into one event when neither has a timestamp, both have the same text before the level word (e.g. `#7 1.204 npm`), and the text is not an exact repeat | *Added during build:* each `npm ERR!` line was its own group; the model saw fragments and said "npm is not installed" (eval 5/6). After joining: 6/6. Timestamped logs (nginx, app logs) are never joined |
| D13 | API shape | Two endpoints: `POST /analyze` (JSON `{text, source}`) and `POST /analyze/file` (upload) | *Changed during build:* one endpoint taking both JSON and uploads is awkward in FastAPI and documents badly in `/docs` |
| D14 | k8s ranking | `OOMKilled` = FATAL, `CrashLoopBackOff` = ERROR | CrashLoopBackOff is the symptom; the reason the container dies should rank first |
| D15 | Runbook store | Chroma 1.5.9 in Docker (your choice), port 8002 on 127.0.0.1 only, `mem_limit` 512 MB; thin `chromadb-client` in the app | Chroma has no login, so it is not opened to the network. Uses ~33 MB itself; Docker Desktop is the real RAM cost |
| D16 | Distance threshold | `MAX_DISTANCE=0.33` (cosine), measured | Top issues match at 0.18-0.33; most unrelated errors are at 0.34-0.45 |
| D17 | What the model gets | Any section may match, but the model gets that runbook's Fix, then Cause, then other sections (not Symptoms) | *Changed during build:* logs nearly always match "Symptoms", which has no fix in it |
| D18 | Runbook rule goes last | "Copy the numbered Fix steps" stands after the runbook text, not in the system prompt | *Added during build:* in the system prompt the 1.5B model ignored it (docker_build 0/2 facts, eval fail) |
| D19 | `127.0.0.1`, not `localhost` | Default for Chroma and Ollama URLs | Windows tries IPv6 first: +2 s per connection. Retrieval went from 8.4 s to 0.2 s |
| D20 | Runbook secrets | Runbook text is masked (D8) before it is indexed | Runbooks often hold passwords too |
| D21 | Exact Fix steps in the report | The matched runbook's Fix section is printed word for word above the AI text (JSON: `runbooks[].fix`), once per runbook | The 1.5B model sometimes changes commands; the correct ones are now always visible |
| D22 | Container logs | `incident docker <name>`: fixed read-only `docker ps` / `inspect` / `logs` argument lists, no shell; the user picks the container | The model never chooses a command; nothing can start, stop or exec |
| D23 | Container state | A failed container gets a first line with exit code, `OOMKilled` and Docker's error. Exit codes 130 and 143 (Ctrl+C, `docker stop`) do not count as failures. Environment variables are never requested | A container killed for memory often logs nothing |
| D24 | CLI only | No container endpoint in the API | The API has no login; revisit in Phase 6 |
| D25 | kubectl later | `kubectl logs` is its own later step | A context can point at a real cluster, so it needs its own safety rules |
| D26 | Colour codes | Terminal colour codes are removed in `parse`, before masking (files too) | *Added during build:* container logs often have them, and they hid `ERROR` from the level search |
| D27 | Real use case | Trendify (your MERN shop) with a real MongoDB outage; trimmed real logs are the test fixtures | You asked for a real use case (2026-12-25) |
| D28 | Report facts | Code writes every time, count and command; the model only drafts Summary and Likely cause, marked "AI draft" | The 1.5B model changes commands and mixes up issues (D21) |
| D29 | Report times | `docker logs --timestamps`, prefix cut off before parsing, UTC. Masking must keep the number of lines | Trendify's backend writes no timestamps; this also restores the order of stdout and stderr |
| D30 | Report name | The container whose worst error came first | It is closest to the cause; the frontend only passes the error on |
| D31 | Answer form last | The SUMMARY/CAUSE form stands at the end of the prompt | *Added during build:* same as D18; the model left out CAUSE when it stood in the system prompt |

## Roadmap

| Phase | Goal | Planned tech (confirmed when that phase is planned) |
|-------|------|------------------------------------------------------|
| **1** | Analyze a log file: find + group errors, explain the top issues, CLI + API | LangGraph, langchain-ollama, FastAPI |
| **2** | Runbook RAG: answers use your own runbooks / past fixes | `nomic-embed-text`, `retrieve` node (JARVIS D42 pattern); Chroma in Docker (your choice) |
| 3 | Live sources (read-only): `docker logs <container>`, later `kubectl logs` | Fixed allowlist of read-only commands, never shell strings from the model |
| 4 | Incident report: write a Markdown postmortem draft (timeline, impact, cause, actions) | Template + LLM fill-in, saved to `reports/` |
| 5 | Follow-up chat about the same incident (memory) | LangGraph checkpointer (SQLite), `thread_id` |
| 6 | AWS deployment, CloudWatch Logs as a source | Docker → ECS/EC2; LLM choice decided then |

---

## Phase 1 plan — Analyze a log file (STATUS: DONE, 2026-12-25)

Goal: `uv run incident analyze app.log` prints a short report: the top error groups (with
counts, first/last time seen and one example line) and, for the top issues, the likely
cause and 2-3 next steps.

### Graph

```
START → parse → explain → END
```

- State: `log_text`, `source` (file name), `issues` (list of groups), `explanation` (str).
- `parse` node (no LLM): mask secrets (D8) → find problem lines → group → rank → keep top 5.
- `explain` node (LLM): system prompt + the top 3 issues as text → likely cause and next
  steps for each. If there are no issues, it is skipped and the report says "No errors found."

### How `parse` finds and groups problems

1. **Problem lines**: levels `ERROR`, `FATAL`, `CRITICAL`, `WARN(ING)`, `panic`, `Exception`,
   `Traceback` (the whole traceback block is kept as one event), `exit code` ≠ 0,
   `OOMKilled`, `CrashLoopBackOff`, `connection refused`, `timed out`, HTTP 5xx in access logs.
2. **Signature** for grouping: the line with timestamps, numbers, hex ids, UUIDs, IPs and
   paths with ids replaced by placeholders, so `user 4812 not found` and
   `user 77 not found` become one group.
3. **Each group**: signature, severity, count, first and last timestamp (if the log has
   them), one full example line (≤ 300 chars), up to 2 lines of context before it.
4. **Rank**: severity first (FATAL > ERROR > WARN), then count, then first seen (the
   earliest error is often the root cause). Top 5 shown; top 3 sent to the model.
5. **Limits**: file up to 50 MB read line by line; text sent to the model ≤ 1,500 chars.

### Files

```
Incident Helper/
├── CLAUDE.md
├── pyproject.toml           # uv project, deps, scripts, pytest config
├── .python-version          # 3.12
├── .env.example             # LLM_PROVIDER, OLLAMA_MODEL, OLLAMA_BASE_URL, TEMPERATURE, NUM_CTX, TOP_ISSUES
├── .gitignore
├── src/incident/
│   ├── __init__.py
│   ├── config.py            # Settings
│   ├── llm.py               # get_llm()
│   ├── redact.py            # mask_secrets(text)
│   ├── parser.py            # find_events(), signature(), group_and_rank() — no LLM
│   ├── graph.py             # State, parse + explain nodes, build_graph(llm=None)
│   ├── report.py            # format the final report (terminal text + JSON for the API)
│   ├── viz.py               # to_mermaid(), write_docs() → docs/graph.md (`incident-graph`)
│   ├── cli.py               # `incident analyze <file>` / reads stdin when no file
│   ├── api.py               # GET /health, POST /analyze (upload or {"text": ...})
│   └── eval.py              # `incident-eval`: runs the sample logs, scores the explanations
├── docs/graph.md            # generated
└── tests/
    ├── fixtures/            # sample logs, see below
    ├── test_redact.py
    ├── test_parser.py       # grouping, ranking, traceback blocks, timestamps, big file
    ├── test_graph.py        # fake model; skip explain when no issues; live test
    ├── test_api.py
    └── test_viz.py          # docs/graph.md is fresh
```

### Sample logs (`tests/fixtures/`, written by Claude, no real data)

| File | Problem inside | Expected cause in the explanation |
|------|----------------|-----------------------------------|
| `python_app.log` | `psycopg2.OperationalError: connection refused`, repeated, plus a traceback | Database down or wrong host/port |
| `nginx_error.log` | `upstream timed out` + many 502/504 | Backend app slow or down |
| `k8s_pod.log` | `OOMKilled`, `CrashLoopBackOff`, exit code 137 | Container memory limit too low / memory leak |
| `docker_build.log` | `npm ERR! ... ENOENT package.json` | Wrong build context / `COPY` path |
| `healthy.log` | Only INFO lines | No errors found; model not called |
| `secrets.log` | Errors containing an AWS key and a `password=` | Secrets masked in output |

`incident-eval` checks each explanation for expected keywords (whole-word regex, JARVIS D44)
and shows the answers for a manual read. Results get recorded here.

### Dependencies

- Runtime: `langgraph`, `langchain-core`, `langchain-ollama`, `fastapi`, `uvicorn`,
  `pydantic-settings`, `python-multipart` (file upload)
- Dev: `pytest`, `httpx`
- Ollama with `qwen2.5:1.5b` is already on this laptop (from JARVIS).

### Done when

- [x] `uv run pytest` passes offline (parser, masking, graph with fake model, API, diagram)
- [x] `uv run incident analyze tests/fixtures/k8s_pod.log` shows the OOMKilled group at the
      top and an explanation naming memory limits
- [x] `healthy.log` → "No errors found", model not called
- [x] `secrets.log` → no secret visible in the output
- [x] `POST /analyze` gives the same result as JSON
- [x] `uv run incident-eval` run on the 5 problem logs; results recorded here
- [x] `docs/graph.md` generated

### Results (qwen2.5:1.5b, 2026-12-25)

`uv run pytest`: 50 passed (incl. the live Ollama test). `POST /analyze/file` checked against a
running server with the real model. Each analysis takes 15-26 s on this laptop (model time;
parsing 100,000 lines takes well under a second).

| Log | Top issue (parser) | Explanation | Notes |
|-----|--------------------|-------------|-------|
| python_app.log | connection refused x5 | pass | Says check DB running / host / firewall. Gives the same text for all 3 issues |
| nginx_error.log | upstream timed out x6 | pass | Names the upstream 10.0.1.15 not responding; suggests raising the timeout |
| k8s_pod.log | OOMKilled (FATAL) | pass | Memory limits / leak. Weak: does not link exit code 137 to the OOM kill |
| docker_build.log | npm ENOENT (joined, D12) | pass | Was **fail** before D12 ("npm not installed"); now "package.json missing in /app". Does not spot that only `src/` was copied |
| secrets.log | AccessDenied | pass | All secrets masked in report, JSON and prompt |
| healthy.log | none | model not called | |
| **Total** | **6/6 correct top issue** | **6/6** | |

The parser does the reliable part; the model's answers are plausible but shallow and repeat
across issues. Next levers: runbooks (Phase 2) or a bigger model.

### Implementation notes

- The whole log is read into memory (max 50 MB), not line by line as first planned: secret
  masking needs the full text for multi-line private keys. Fine on 8 GB at this size.
- The fake model in tests is a plain object with `invoke()`; the graph calls `model.invoke`
  directly, so no LangChain fake class is needed.
- Grouping placeholders (`<n>`, `<ip>`, `<s>`, `<hex>`, `<uuid>`) live in `parser.signature()`.
  Quoted strings are replaced too, so e.g. different request URLs in nginx lines merge.

### Risks

- **Grouping too loose or too strict** (different errors merged, or one error split into
  many groups). Covered by parser tests on the sample logs; tune the placeholder rules.
- **Model explanations wrong or generic** (1.5B). The grouped evidence is the main value
  and is always correct; the explanation is labelled "likely cause". Next lever: Phase 2
  runbooks, or `qwen2.5:3b` if RAM allows.
- **Unusual log formats** (no levels, JSON logs). Phase 1 handles plain text and
  one-JSON-object-per-line logs with a `level`/`msg` field; others fall back to keyword search.

### How to run

```powershell
uv run incident analyze app.log          # report in the terminal (Ollama must run for the AI part)
Get-Content app.log | uv run incident analyze
uv run uvicorn incident.api:app          # API on http://localhost:8000 (docs at /docs)
uv run pytest                            # tests (live test needs Ollama)
uv run incident-eval                     # explanation accuracy on the sample logs
uv run incident-graph                    # regenerate docs/graph.md after changing the graph
```

### Out of scope for Phase 1

Runbooks/RAG, live `docker`/`kubectl` logs, reports, chat follow-ups, streaming,
auth, Docker image, AWS.

---

## Phase 2 plan — Runbook RAG (STATUS: DONE, 2026-12-25)

Goal: explanations use your own runbooks and past fixes, not only the model's general
knowledge, and the report shows which runbook section was used.

### Graph

```
START → parse → retrieve → explain → END      (explain still skipped when there are no issues)
```

- `retrieve` runs every time; there is no search tool for the model to choose (JARVIS D42:
  the 1.5B model called a search tool 0/7 times).
- Query: one search per top issue (example + exception line); keep the best matching
  section only if it is close enough (threshold below).

### Runbooks

- Markdown files in `runbooks/`, git-ignored (like JARVIS D38). Suggested layout:
  `# Title`, `## Symptoms`, `## Cause`, `## Fix`.
- 4 made-up sample runbooks in `tests/fixtures/runbooks/` (Postgres down, nginx upstream
  timeout, k8s OOMKilled, Docker build context). Each holds one specific fact the model
  can't guess (e.g. "our DB host is db-primary.internal, restart with `make db-restart`"),
  so the eval can tell whether the runbook was really used.
- One chunk per `##` section, max ~800 chars, with the runbook title and file name attached.

### Store and embeddings

- Embeddings: Ollama `nomic-embed-text` (already pulled, ~270 MB RAM), with its
  `search_document:` / `search_query:` prefixes.
- **Store: Chroma in Docker (your choice, 2026-12-25)** instead of the local index file I
  recommended. Costs ~1-2 GB RAM for Docker Desktop while it runs; close Chrome first.
  - `docker-compose.yml` with one service `chroma`: official `chromadb/chroma` image, pinned
    version, named volume for data, host port **8002** (JARVIS used 8001; avoids a clash).
  - Collection `runbooks` with cosine distance. The app talks to it over HTTP with the thin
    `chromadb-client` package (no local database inside the app).
  - Ingest runs on the host (`uv run incident-ingest`), not in a container: JARVIS's ingest
    image was 929 MB for a job that takes seconds. A container can come in Phase 6 (AWS).
- `uv run incident-ingest`: idempotent (hash IDs, unchanged sections skipped, deleted
  files removed), prints a summary.
- Start order: Docker Desktop → `docker compose up -d chroma` → `uv run incident-ingest` (once,
  and after changing runbooks) → `uv run incident analyze ...`.

### Context budget (`num_ctx` 2048)

- Issues ≤ 1,200 chars + runbook sections ≤ 1,200 chars + system prompt; leaves ~600 tokens
  for the answer.
- Distance threshold (like JARVIS D43), measured on the samples: issues with no matching
  runbook get none, so their prompt stays as in Phase 1.
- Prompt adds: "If a runbook section is given, follow it and name it." Re-test on qwen2.5:1.5b.

### Output and fallback

- Report: a "Runbooks used" line per issue (`postgres-down.md › Fix`, distance). API JSON
  gets a `runbooks` field.
- Docker/Chroma not running, empty collection, or the embedding model down → one warning,
  Phase 1 behaviour (same idea as D11). Chroma connect timeout ~3 s so the CLI doesn't hang.

### Tests and eval

- Offline (fake embeddings): chunking by heading, stable IDs, re-ingest removes stale
  chunks, threshold filtering, budget cap, fallback when the index is missing.
- Live (skipped without Ollama): each sample log retrieves the right runbook.
- `incident-eval` adds a check for each runbook's specific fact and a with/without-runbooks
  comparison; results recorded here. `docs/graph.md` regenerated.

### Open questions (answer before approval)

1. ~~Real runbooks or samples only?~~ **Answered 2026-12-25: you have no runbooks yet, so
   start with the 4 made-up samples.** Because of that, the samples live in
   `runbooks/examples/` (committed, since they are made up) instead of `tests/fixtures/`, so
   `incident-ingest` indexes them by default and the app shows runbook answers out of the box.
   Tests use the same files. Your own runbooks go in `runbooks/` (git-ignored except
   `examples/`) whenever you write them.
2. ~~Local index file or Chroma in Docker?~~ **Answered 2026-12-25: Chroma in Docker**
   (details under "Store and embeddings").

### Results (qwen2.5:1.5b + nomic-embed-text, 2026-12-25)

"Facts" = commands/values that exist only in the runbook and appear in the answer.

| Log | Runbook found | Facts with / without runbooks | Notes |
|-----|---------------|-------------------------------|-------|
| python_app.log | postgres-down | 2/2 / 0/2 | Fix steps copied exactly |
| k8s_pod.log | k8s-oomkilled | 3/3 / 0/3 | Fix steps copied exactly; now links exit code 137 to the OOM kill |
| nginx_error.log | nginx-upstream-timeout | 1/3 / 0/3 | Weak: still suggests raising the timeout, which the runbook says not to do |
| docker_build.log | docker-build-context | 1/2 / 0/2 | Weak: changed the `COPY` line of the runbook to a wrong one |
| secrets.log | none for the top issue | - | Issue 3 (login failed) wrongly gets postgres-down |
| healthy.log | - | - | Model not called |
| **Total** | **4/4** | **7/10 / 0/10** | **eval 6/6** (needs the right runbook and at least 1 fact) |

- An analysis takes 23-44 s (Phase 1: 15-26 s); the extra time is the model reading and writing more.
- "Connection refused" from another service (e.g. SMTP, distance 0.28) also matches
  postgres-down. No threshold fixes this; more runbooks of your own will.
- **The model may change commands.** Run commands from the "Fix steps" block (D21), not from the AI text.
- `test_big_log_is_fast` is a timing test: it fails if the model is running at the same time.

### How to run

```powershell
docker compose up -d chroma              # Docker Desktop must be running
uv run incident-ingest                   # once, and after changing runbooks
uv run incident analyze app.log
uv run incident-eval --compare k8s_pod.log   # one log, with and without runbooks
docker compose stop chroma               # frees RAM; the index is kept
```

### Out of scope for Phase 2

Live `docker`/`kubectl` logs, writing reports, chat follow-ups, PDF/Word runbooks,
re-ranking, hybrid keyword search.

---

## Phase 3 plan — Read logs from a Docker container (STATUS: DONE, 2026-12-25)

Goal: `uv run incident docker <container>` reads a container's logs and prints the same
report as for a file, without saving the log first.

### Commands

```powershell
uv run incident docker                       # list containers (name, image, status)
uv run incident docker my-app                # analyze the last 5,000 lines
uv run incident docker my-app --since 30m    # only the last 30 minutes
uv run incident docker my-app --tail 500
```

Stopped containers work too; a crashed container is the most useful case.

### Graph

No change: `parse → retrieve → explain`. Reading the log happens before the graph, as it
does for files, so `docs/graph.md` stays the same.

### How it works

- New file `src/incident/sources.py` with `list_containers()` and `docker_logs(name, since, tail)`.
- **Read-only, fixed commands (allowlist):** only `docker ps -a`, `docker logs` and
  `docker inspect`. Each is a fixed argument list, run without a shell. The user chooses the
  container; the model never chooses or sees a command. Nothing can start, stop or exec.
- **Input checks:** container names must match Docker's own rule
  (`[a-zA-Z0-9][a-zA-Z0-9_.-]*`), so a name can't be read as an option. `--since` accepts
  `30m`, `2h` or an ISO time; `--tail` is a number from 1 to 100,000.
- **Both output streams** are read together: apps log to stdout and stderr.
- **Container state:** `docker inspect` adds one line before the log when the container has
  failed, e.g. `Container state: exited, exit code 137, OOMKilled`. An app killed for memory
  often logs nothing, so the log alone would show "No errors found". Only the state fields
  are requested, never the environment variables (they often hold passwords).
- No `--timestamps` option: Docker's prefix would break traceback and multi-line grouping (D12).
- Limits: 50 MB (as for files) and 30 s; no `--follow`.
- Secret masking (D8) applies unchanged, because the text goes through `parse`.

### Errors (one clear line, no traceback)

Docker not installed; Docker Desktop not running; no such container (lists the available
names); logging driver that can't be read; empty log; timeout.

### CLI only, not in the API

The API has no login. An endpoint that reads container logs would let anyone who can reach
it read the logs of every container on the machine. Revisit with auth in Phase 6.

### Tests

- Offline (fake `subprocess.run`): exact argument lists, bad names/options rejected before
  anything runs, state line only on failure (`OOMKilled` never appears when it is false),
  every error above, size limit, secrets masked.
- Live (skipped when Docker is down): short-lived containers from the `postgres:17-alpine`
  image already on this laptop (no download), removed afterwards: one that prints errors to
  both streams, one that exits with a code and logs nothing.
- `incident-eval` is unchanged: same graph and prompts.

### Done when

- [x] `uv run incident docker` lists the containers
- [x] A container that logs errors on both streams gives the same groups as the same text in a file
- [x] A container that fails without logging anything is reported with its exit code
- [x] Every error case prints one clear line
- [x] All tests pass; results recorded here

### Open question

1. ~~kubectl now or later?~~ **Answered 2026-12-25: later**, as its own small step. `kubectl` is installed
   (v1.36.1, comes with Docker Desktop) and has contexts configured, but a context can point
   at a real cluster, so it needs its own safety rules (always show the context and
   namespace), and a local test cluster needs more RAM than this laptop has free.

### Results (2026-12-25)

- `uv run pytest`: 100 passed, incl. live containers: errors on both streams, silent exit 3,
  a real out-of-memory kill, missing container, Docker unreachable.
- Demo container killed for memory (its log had only one INFO line): reported as FATAL
  `exit code 137, OOMKilled`, runbook k8s-oomkilled found (distance 0.26).
- That runbook's steps are for Kubernetes (`order-worker`), so they do not fit a plain Docker
  container. A Docker memory runbook of your own would fix this.
- Docker does not promise the order between stdout and stderr, so lines from the two streams
  written at almost the same moment can swap places.

### Out of scope for Phase 3

`kubectl logs` (unless you choose it above), following logs live, several containers at once,
Docker Compose service names, remote Docker hosts, API access to containers.

---

## Phase 4 plan — Incident report from a real incident (STATUS: DONE, 2026-12-25)

Goal: `uv run incident report <container> [<container> ...]` writes a Markdown postmortem
draft to `reports/`, tested on a real outage of **Trendify**, your own MERN shop
(https://github.com/onkarghugare08/trendify-ecommerce).

### Real use case: Trendify's database goes down

Trendify (chosen 2026-12-25) has three containers: `mern-frontend` (nginx) → `mern-backend`
(Node/Express) → `mern-mongo` (MongoDB 7). The outage is caused on purpose, on this laptop:

1. Clone Trendify next to this project (`../trendify-ecommerce`; its code is not changed) and
   start it with its own `docker-compose.yml` and a local `.env` with throwaway values.
2. Load the shop's product list normally, then `docker stop mern-mongo`.
3. Keep requesting products for about 2 minutes, start MongoDB again, check it recovers.
4. `uv run incident report mern-frontend mern-backend mern-mongo --since 30m`.

RAM: Trendify is stopped before the analysis (`docker logs` works on stopped containers), so
it never runs at the same time as the model. The first setup downloads base images (MongoDB
is the big one).

### The report (`reports/2026-12-25-1030-mern-backend.md`)

| Section | Filled by |
|---------|-----------|
| Title, containers, time range | code |
| Summary (2-3 sentences) and likely cause | **model**, marked "AI draft, check" |
| Impact: first/last error, duration, failed requests (HTTP 5xx count) | code |
| Timeline: container started/stopped, first and last time of each error group | code |
| Evidence: top error groups per container, with example lines | code |
| Actions: exact Fix steps from the matched runbook as a checklist (D21) | code |
| Users affected, owner, follow-ups | left as `TODO` for you |

The model never writes times, counts or commands. If it is down, the report is still
written, with `TODO` in its two sections (D11).

### Gaps found with Trendify-style logs (tried on the current parser, 2026-12-25)

- **MongoDB logs are not understood:** `{"s":"E", "t":{"$date":...}}` gives 0 problems. Add
  its level letters (F/E/W) and date.
- **Node errors are split:** one error and its `[cause]:` line become 2 groups. Join the
  indented `at ...` lines and the cause into one event, like Python tracebacks.
- **The backend writes no timestamps**, so its errors can't be put on a timeline. For
  reports, use `docker logs --timestamps`, cut the prefix off each line before parsing (so
  D12 and traceback grouping still work) and keep it as the event's time, in UTC.

### Graph

`parse → retrieve → explain` stays for `analyze` and `docker`. The report gets its own small
graph, `collect → retrieve → draft → write`, with its own generated diagram in `docs/`.

### Files

- New: `src/incident/postmortem.py` (graph, template), `tests/test_postmortem.py`,
  `runbooks/examples/mongodb-down.md` (written for Trendify's containers).
- Changed: `parser.py` (MongoDB, Node), `sources.py` (timestamps, start/stop times), `cli.py`,
  `viz.py`, `eval.py`.
- Real logs from the outage are saved as `tests/fixtures/trendify_*.log` after a check that
  they hold no secrets or personal data, so the tests keep using the real incident.
- `reports/` stays git-ignored; an existing report is never overwritten.

### Done when

- [x] The Trendify outage gives one report covering all three containers
- [x] Its timeline has MongoDB stopping, the first backend error and the recovery, in order
- [x] Failed-request count and duration match what the outage script measured
- [x] The MongoDB runbook's Fix steps are in the report word for word
- [x] No secret in the report; the report is still written when the model is down
- [x] All tests and `incident-eval` pass; results recorded here

### Results (2026-12-25)

| Measured by | Failed requests | Failures from / to (UTC) | MongoDB stopped / started |
|-------------|-----------------|--------------------------|---------------------------|
| Outage script | 31 of its 58 | 07:12:25 / 07:13:55 | 07:11:54 / 07:13:55 |
| Report | 31 (of 88 in the log, incl. browser visits) | 07:12:25 / 07:13:55 | 07:11:55 / 07:13:55 |

- The model named the right cause (MongoDB container stopped); mongodb-down matched and its
  Fix steps are in the report word for word. A report takes about 22 s.
- `uv run pytest`: 117 passed. `incident-eval`: 7/7 (new: trendify_backend, 2/2 facts).
- Trendify stayed running while the report was made (about 360 MB), not stopped first as
  planned: stopping it would replace MongoDB's stop time from the outage.
- **Run the report before stopping the containers.** Docker only keeps the last stop, and
  `mern-backend` ends with exit code 137 on `docker stop`, which counts as a failure (D23).
- "Duration" is first to last *logged* error. Users were stuck about 30 s earlier: the
  backend waits 30 s for MongoDB before it logs an error.

Seen in Trendify (not changed): the shop's pages call `https://mern-ecommerce-ngdf.onrender.com`
(`frontend/src/utils/Api.ts`), not the local backend; `/health` answers 200 without a database;
login tokens fall back to `secret123`; there is no root `.gitignore`, so `.env` can be committed.

### Out of scope for Phase 4

Changing Trendify, its Kubernetes manifests, `kubectl logs`, PDF/Word export, sending reports
to Slack or email, an API endpoint for reports.
