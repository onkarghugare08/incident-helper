"""Runbook index: Markdown sections in Chroma, embedded with Ollama (`uv run incident-ingest`)."""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
from langchain_ollama import OllamaEmbeddings

from incident.config import Settings
from incident.redact import mask_secrets

MAX_CHUNK = 800
CONNECT_TIMEOUT = 3  # seconds; the Chroma client itself has no timeout


class RunbooksUnavailable(Exception):
    """The index can't be used right now; the message says what to do."""


@dataclass
class Chunk:
    id: str
    file: str
    title: str
    section: str
    part: int
    text: str

    @property
    def document(self) -> str:
        """The embedded text: a section alone often doesn't say what it is about."""
        return f"{self.title} - {self.section}\n{self.text}"


@dataclass
class Match:
    file: str
    title: str
    section: str  # the section that matched the log
    distance: float
    text: str  # what the model gets: the runbook's Fix, Cause, ... (see _advice)
    fix: str = ""  # the Fix section word for word, shown in the report (D21)


def _split(text: str, size: int = MAX_CHUNK) -> list[str]:
    """Split at line ends into parts of at most `size` chars (longer lines are cut)."""
    parts, current = [], ""
    for line in text.splitlines():
        for piece in [line[k : k + size] for k in range(0, len(line), size)] or [""]:
            if current and len(current) + 1 + len(piece) > size:
                parts.append(current)
                current = piece
            else:
                current = f"{current}\n{piece}" if current else piece
    if current.strip():
        parts.append(current)
    return parts


def chunk_markdown(text: str, file: str, model: str = "") -> list[Chunk]:
    """One chunk per `##` section. Secrets are masked first (D8)."""
    title, section = Path(file).stem, "Overview"
    sections: list[tuple[str, list[str]]] = [(section, [])]
    in_code = False
    for line in mask_secrets(text).splitlines():
        if line.lstrip().startswith("```"):
            in_code = not in_code
        heading = None if in_code else re.match(r"(#{1,2})\s+(.+)", line)
        if heading and heading.group(1) == "#":
            title = heading.group(2).strip()
        elif heading:
            sections.append((heading.group(2).strip(), []))
        else:
            sections[-1][1].append(line)

    chunks: dict[str, Chunk] = {}
    for name, lines in sections:
        for part, body in enumerate(_split("\n".join(lines).strip()), 1):
            # the model is in the ID so that changing EMBED_MODEL re-embeds everything
            key = "\0".join([model, file, title, name, str(part), body])
            chunk_id = hashlib.sha256(key.encode()).hexdigest()[:32]
            chunks[chunk_id] = Chunk(chunk_id, file, title, name, part, body)
    return list(chunks.values())


def load_chunks(folder: Path, model: str = "") -> list[Chunk]:
    chunks = []
    for path in sorted(folder.rglob("*.md")):
        text = path.read_text(encoding="utf-8-sig", errors="replace")
        chunks += chunk_markdown(text, path.relative_to(folder).as_posix(), model)
    return chunks


def get_embeddings(settings: Settings) -> OllamaEmbeddings:
    return OllamaEmbeddings(
        model=settings.embed_model,
        base_url=settings.ollama_base_url,
        client_kwargs={"timeout": 120},
    )


def connect(settings: Settings) -> Any:
    """Chroma client, or RunbooksUnavailable within a few seconds when Chroma is down."""
    host, port = settings.chroma_host, settings.chroma_port
    try:
        httpx.get(f"http://{host}:{port}/api/v2/heartbeat", timeout=CONNECT_TIMEOUT).raise_for_status()
    except httpx.HTTPError as exc:
        raise RunbooksUnavailable(
            f"Chroma is not running on {host}:{port}; start it with `docker compose up -d chroma`"
        ) from exc

    import chromadb  # slow import, only needed when Chroma is up
    from chromadb.config import Settings as ChromaSettings

    return chromadb.HttpClient(
        host=host, port=port, settings=ChromaSettings(_env_file=None, anonymized_telemetry=False)
    )


def ingest(chunks: list[Chunk], collection: Any, embeddings: Any) -> dict[str, int]:
    """Make the collection match `chunks`: add new ones, delete stale ones, keep the rest."""
    existing = set(collection.get(include=[])["ids"])
    new = [c for c in chunks if c.id not in existing]
    stale = sorted(existing - {c.id for c in chunks})
    if new:
        vectors = embeddings.embed_documents([f"search_document: {c.document}" for c in new])
        collection.add(
            ids=[c.id for c in new],
            embeddings=vectors,
            documents=[c.text for c in new],
            metadatas=[
                {"file": c.file, "title": c.title, "section": c.section, "part": c.part} for c in new
            ],
        )
    if stale:
        collection.delete(ids=stale)
    return {"added": len(new), "unchanged": len(chunks) - len(new), "removed": len(stale)}


def _advice(collection: Any, file: str, matched_text: str) -> tuple[str, str]:
    """(text for the model, exact Fix section). D17: logs match "Symptoms", but the useful part is the fix, so return Fix, then Cause,
    then any other section. "Symptoms" is left out: the model already has the log lines."""
    found = collection.get(where={"file": file}, include=["documents", "metadatas"])
    order = {"fix": 0, "cause": 1}
    sections = sorted(
        (order.get(meta["section"].lower(), 2), meta["section"], meta["part"], doc)
        for doc, meta in zip(found["documents"], found["metadatas"])
        if meta["section"].lower() != "symptoms"
    )
    text = "\n".join(f"{name}: {doc}" for _, name, _, doc in sections) or matched_text
    return text, "\n".join(doc for rank, _, _, doc in sections if rank == 0)


def search(
    queries: list[str], collection: Any, embeddings: Any, max_distance: float
) -> list[Match | None]:
    """The closest runbook for each query, or None when it is further than max_distance."""
    vectors = embeddings.embed_documents([f"search_query: {q}" for q in queries])
    found = collection.query(
        query_embeddings=vectors, n_results=1, include=["documents", "metadatas", "distances"]
    )
    matches: list[Match | None] = []
    for docs, metas, distances in zip(found["documents"], found["metadatas"], found["distances"]):
        if not docs or distances[0] > max_distance:
            matches.append(None)
            continue
        meta = metas[0]
        text, fix = _advice(collection, meta["file"], docs[0])
        matches.append(Match(meta["file"], meta["title"], meta["section"], distances[0], text, fix))
    return matches


def get_retriever(settings: Settings):
    """A function queries -> matches. Connects on each call, so Chroma may start later."""

    def retrieve(queries: list[str]) -> list[Match | None]:
        client = connect(settings)
        names = [c.name for c in client.list_collections()]
        if settings.chroma_collection not in names:
            raise RunbooksUnavailable("no runbooks indexed yet; run `uv run incident-ingest`")
        collection = client.get_collection(settings.chroma_collection, embedding_function=None)
        if collection.count() == 0:
            raise RunbooksUnavailable("no runbooks indexed yet; run `uv run incident-ingest`")
        return search(queries, collection, get_embeddings(settings), settings.max_distance)

    return retrieve


def main() -> None:
    settings = Settings()
    folder = Path(settings.runbooks_dir)
    if not folder.is_dir():
        raise SystemExit(f"Runbook folder not found: {folder.resolve()}")
    chunks = load_chunks(folder, settings.embed_model)
    try:
        client = connect(settings)
    except RunbooksUnavailable as exc:
        raise SystemExit(str(exc)) from exc
    collection = client.get_or_create_collection(
        settings.chroma_collection,
        embedding_function=None,
        configuration={"hnsw": {"space": "cosine"}},
    )
    try:
        counts = ingest(chunks, collection, get_embeddings(settings))
    except Exception as exc:
        raise SystemExit(f"Ingest failed ({type(exc).__name__}: {exc}). Is Ollama running?") from exc
    files = len({c.file for c in chunks})
    print(
        f"{files} runbooks, {len(chunks)} sections: {counts['added']} added, "
        f"{counts['unchanged']} unchanged, {counts['removed']} removed"
    )


if __name__ == "__main__":
    main()
