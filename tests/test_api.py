from fastapi.testclient import TestClient

from conftest import FIXTURES, RecordingModel, fixture_text, no_runbooks
from incident import api
from incident.graph import build_graph

client = TestClient(api.app)
api.app.dependency_overrides[api.get_graph] = lambda: build_graph(llm=RecordingModel("cause"), retriever=no_runbooks)


def test_health():
    assert client.get("/health").json() == {"status": "ok"}


def test_analyze_text():
    body = client.post("/analyze", json={"text": fixture_text("nginx_error.log"), "source": "nginx"}).json()
    assert body["source"] == "nginx" and body["stats"]["groups"] == 3
    assert body["issues"][0]["count"] == 6 and body["explanation"] == "cause"


def test_analyze_file_upload():
    with open(FIXTURES / "secrets.log", "rb") as f:
        response = client.post("/analyze/file", files={"file": ("secrets.log", f, "text/plain")})
    assert response.status_code == 200
    assert response.json()["source"] == "secrets.log"
    assert "AKIAIOSFODNN7EXAMPLE" not in response.text and "SuperSecret123" not in response.text


def test_too_large(monkeypatch):
    monkeypatch.setattr(api, "MAX_BYTES", 10)
    assert client.post("/analyze", json={"text": "x" * 11}).status_code == 413
    assert client.post("/analyze/file", files={"file": ("a.log", b"x" * 11)}).status_code == 413
