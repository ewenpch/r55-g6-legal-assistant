"""Mode Turso : l'application tourne contre un faux serveur Turso (API HTTP v2/pipeline)
adossé à un vrai fichier SQLite, qui répond comme Turso (entiers en texte, blobs en
base64 sans « = », codes d'erreur SQLITE_CONSTRAINT_*, une connexion par appel)."""

import base64
import json
import sqlite3
from collections.abc import AsyncIterator

import httpx
import pytest
from fastapi.testclient import TestClient

from app import db as db_module
from app import turso
from app.api.health import get_http_client
from app.config import Settings, get_settings
from app.main import app
from tests.test_documents_and_logs import CLAUSE, CONTENT, make_pdf

TOKEN = "jeton-turso"


def _to_value(value) -> dict:
    if value is None:
        return {"type": "null"}
    if isinstance(value, int):
        return {"type": "integer", "value": str(value)}
    if isinstance(value, float):
        return {"type": "float", "value": value}
    if isinstance(value, bytes):
        return {"type": "blob", "base64": base64.b64encode(value).decode().rstrip("=")}
    return {"type": "text", "value": value}


def _from_value(value: dict):
    if value["type"] == "blob":
        data = value["base64"]
        return base64.b64decode(data + "=" * (-len(data) % 4))
    if value["type"] == "integer":
        return int(value["value"])
    return value.get("value")


class FakeTurso:
    def __init__(self, path):
        self.path = path
        self.calls = 0

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if request.headers.get("authorization") != f"Bearer {TOKEN}":
            return httpx.Response(401, json={"error": "Unauthorized"})
        assert request.url.path == "/v2/pipeline"
        self.calls += 1
        conn = sqlite3.connect(self.path, isolation_level=None)  # autocommit, comme Turso
        results = []
        for req in json.loads(request.content)["requests"]:
            if req["type"] == "close":
                results.append({"type": "ok", "response": {"type": "close"}})
                continue
            stmt = req["stmt"]
            try:
                cursor = conn.execute(stmt["sql"], [_from_value(a) for a in stmt["args"]])
            except sqlite3.Error as exc:
                code = (
                    "SQLITE_CONSTRAINT_UNIQUE"
                    if isinstance(exc, sqlite3.IntegrityError)
                    else "SQLITE_ERROR"
                )
                error = {"message": f"SQLite error: {exc}", "code": code}
                results.append({"type": "error", "error": error})
                continue
            rows = cursor.fetchall()
            result = {
                "cols": [{"name": d[0], "decltype": None} for d in cursor.description or []],
                "rows": [[_to_value(v) for v in row] for row in rows],
                "affected_row_count": max(cursor.rowcount, 0),
                "last_insert_rowid": str(cursor.lastrowid) if cursor.lastrowid else None,
            }
            results.append({"type": "ok", "response": {"type": "execute", "result": result}})
        conn.close()
        return httpx.Response(200, json={"baton": None, "base_url": None, "results": results})


@pytest.fixture
def fake_turso(tmp_path, monkeypatch):
    server = FakeTurso(tmp_path / "turso.db")
    url = f"libsql://test-{tmp_path.name}.turso.io"

    def _client(database_url: str, auth_token: str) -> httpx.Client:
        return httpx.Client(
            base_url=turso.http_url(database_url),
            headers={"Authorization": f"Bearer {auth_token}"},
            transport=httpx.MockTransport(server),
        )

    monkeypatch.setattr(turso, "_shared_client", _client)
    monkeypatch.setattr(db_module, "_turso_ready", set())
    app.dependency_overrides[get_settings] = lambda: Settings(
        _env_file=None,
        llm_api_key="k",
        llm_model="m",
        database_path=tmp_path / "ne-doit-pas-exister.db",
        turso_database_url=url,
        turso_auth_token=TOKEN,
    )

    def llm(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"choices": [{"message": {"content": CONTENT}}]})

    async def _llm_client() -> AsyncIterator[httpx.AsyncClient]:
        async with httpx.AsyncClient(transport=httpx.MockTransport(llm)) as client:
            yield client

    app.dependency_overrides[get_http_client] = _llm_client
    yield server
    app.dependency_overrides.clear()
    assert not (tmp_path / "ne-doit-pas-exister.db").exists()


def test_http_url_converts_libsql_scheme() -> None:
    assert turso.http_url("libsql://base-org.turso.io/") == "https://base-org.turso.io"
    assert turso.http_url("http://127.0.0.1:8080") == "http://127.0.0.1:8080"


def test_full_flow_against_turso(fake_turso) -> None:
    pdf = make_pdf(2)
    with TestClient(app) as client:
        user = {"email": "a@b.fr", "password": "motdepasse1"}
        assert client.post("/api/auth/register", json=user).status_code == 201
        assert client.post("/api/auth/register", json=user).status_code == 409
        assert client.post("/api/auth/logout").status_code == 204
        assert client.get("/api/auth/me").status_code == 401
        assert client.post("/api/auth/login", json=user).status_code == 200
        assert client.get("/api/auth/me").json()["email"] == "a@b.fr"

        files = {"file": ("contrat.pdf", pdf, "application/pdf")}
        meta = client.post("/api/documents", files=files).json()
        assert meta["pages"] == 2 and meta["size"] == len(pdf)
        assert [d["id"] for d in client.get("/api/documents").json()] == [meta["id"]]
        assert "loyer" in client.get(f"/api/documents/{meta['id']}").json()["text"]
        # le PDF revient intact de la base (blob) : la recherche le relit
        assert client.get(f"/api/documents/{meta['id']}/search?q=loyer").json()["total"] == 2

        assert client.post("/api/explain", json={"text": CLAUSE}).status_code == 200
        assert client.get("/api/history").json()[0]["a_retenir"] == ["Point"]
        assert client.get("/api/llm-logs").json()[0]["model"] == "m"

        assert client.delete(f"/api/documents/{meta['id']}").status_code == 204
        assert client.delete(f"/api/documents/{meta['id']}").status_code == 404

    stored = sqlite3.connect(fake_turso.path).execute("SELECT count(*) FROM users").fetchone()
    assert stored[0] == 1


def test_schema_is_created_once_per_process(fake_turso) -> None:
    with TestClient(app, cookies={"session": "x"}) as client:
        client.get("/api/auth/me")
        first = fake_turso.calls
        client.get("/api/auth/me")
    assert first == 2  # schéma + requête
    assert fake_turso.calls == 3  # requête seule


def test_turso_errors_are_reported(fake_turso) -> None:
    conn = turso.TursoConnection("libsql://x.turso.io", "mauvais-jeton")
    with pytest.raises(turso.TursoError, match="401"):
        conn.execute("SELECT 1")

    conn = turso.TursoConnection("libsql://x.turso.io", TOKEN)
    with pytest.raises(turso.TursoError, match="no such table"):
        conn.execute("SELECT * FROM inexistante")
