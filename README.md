# Incident Helper

Give it a log file or a Docker container. It groups the errors, finds the matching runbook, explains the likely cause, and can draft an incident report. The AI models run on your own computer, so logs never leave it.

**Stack:** Python 3.12, LangGraph, Ollama (`qwen2.5:1.5b`, `nomic-embed-text`), Chroma, FastAPI, pytest

## How it works

```mermaid
flowchart LR
    A[Log file or<br/>Docker container] --> B[Mask secrets, then find,<br/>group and rank errors]
    B -->|no errors| E[Done, no AI used]
    B --> C[Find the matching runbook<br/>embeddings + Chroma]
    C --> D[Explain the cause<br/>or draft a report<br/>local LLM]
```

The main idea is **code first, AI second**. A small model can't read thousands of log lines or be trusted with exact numbers, so:

| Done by code | Done by the AI |
|---|---|
| Finding and counting errors | Explaining the likely cause |
| Every time, count and duration in a report | Drafting the summary, marked "AI draft" |
| Fix commands, copied word for word from the runbook | Suggesting next steps |

## Example

From a [real failure drill](https://github.com/onkarghugare08/trendwear-aiops/tree/main/aiops) on an online shop, where MongoDB was stopped on purpose (shortened):

```text
Failed requests: 20 of 38 in the frontend access log (HTTP 5xx)

15:35:58  mongo     container stopped
15:36:29  backend   first error: getaddrinfo ENOTFOUND mongo
15:36:38  mongo     container started
15:36:39  frontend  failed requests work again

Likely cause (AI draft): the mongo container was stopped or still starting,
preventing the backend from accessing the database.

From runbook mongodb-down.md:
[ ] If it is stopped, start it with `docker compose start mongo`
```

## Set up

You need [uv](https://docs.astral.sh/uv/), [Ollama](https://ollama.com) and Docker.

```bash
ollama pull qwen2.5:1.5b
ollama pull nomic-embed-text
uv sync
docker compose up -d chroma     # stores the runbooks
uv run incident-ingest          # index the runbooks; run again after editing them
```

The defaults work as they are. To change a model or port, copy `.env.example` to `.env`.

## Use it

```bash
uv run incident analyze app.log                  # a log file, or pipe one in
uv run incident docker                           # list containers
uv run incident docker my-api --since 1h         # explain one container's errors
uv run incident report my-web my-api my-db       # write a report to reports/
uv run uvicorn incident.api:app                  # HTTP API, docs at localhost:8000/docs
```

Runbooks are Markdown files in `runbooks/` with `Symptoms`, `Cause` and `Fix` sections. See [runbooks/examples](runbooks/examples).

## Safety

- It only reads. It runs `docker ps`, `docker inspect` and `docker logs`, and the AI never chooses a command.
- Common passwords, tokens and keys are masked before anything is printed or sent to the model.
- If the model or Chroma is down, you still get the grouped errors.
- The API has no login, so keep it on your own machine.

## Tests

```bash
uv run pytest           # tests that need Ollama, Chroma or Docker are skipped without them
uv run incident-eval    # runs sample logs through the real model and scores the answers
```

The secrets in `tests/` are fake, and are there to test the masking.

## Limits

- The model is very small and can be wrong. In one drill it guessed a reason for an outage that wasn't true, so check its draft against the evidence.
- It explains problems after they happen. It does not predict them or send alerts.
- It reads files and Docker logs, not Kubernetes or CloudWatch yet.

Design decisions and test results for each phase are in [CLAUDE.md](CLAUDE.md).
