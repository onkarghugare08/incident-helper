"""FastAPI: GET /health, POST /analyze (JSON text), POST /analyze/file (upload)."""

from __future__ import annotations

from functools import lru_cache

from fastapi import Depends, FastAPI, HTTPException, UploadFile
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel

from incident.graph import analyze, build_graph
from incident.report import to_json

MAX_BYTES = 50 * 1024 * 1024

app = FastAPI(title="Incident Helper")


class AnalyzeRequest(BaseModel):
    text: str
    source: str = "pasted text"


@lru_cache
def get_graph():
    return build_graph()


@app.get("/health")
def health() -> dict:
    return {"status": "ok"}


@app.post("/analyze")
def analyze_text_endpoint(req: AnalyzeRequest, graph=Depends(get_graph)) -> dict:
    if len(req.text.encode("utf-8")) > MAX_BYTES:
        raise HTTPException(413, "Log is larger than 50 MB")
    return to_json(analyze(graph, req.text, req.source))


@app.post("/analyze/file")
async def analyze_file_endpoint(file: UploadFile, graph=Depends(get_graph)) -> dict:
    data = await file.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise HTTPException(413, "Log is larger than 50 MB")
    text = data.decode("utf-8", errors="replace")
    result = await run_in_threadpool(analyze, graph, text, file.filename or "upload")
    return to_json(result)
