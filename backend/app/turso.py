"""Client minimal de Turso (libSQL hébergé) par son API HTTP, imitant sqlite3.

Chaque `execute` envoie une requête à `POST {url}/v2/pipeline` et la requête SQL
est validée tout de suite (pas de transaction entre deux appels). Les lignes
sont des dict : `row["col"]` et `dict(row)` marchent comme avec sqlite3.Row.
Une violation de contrainte lève `sqlite3.IntegrityError`, comme en local.
`PRAGMA foreign_keys` n'est pas renvoyé à chaque appel : aucune route ne dépend des
suppressions en cascade (pas de suppression de compte).

Protocole : https://docs.turso.tech/sdk/http/reference
"""

import base64
import sqlite3
from collections.abc import Sequence
from functools import lru_cache
from typing import Any

import httpx

TIMEOUT_SECONDS = 15.0


class TursoError(sqlite3.OperationalError):
    """Erreur renvoyée par Turso (ou réseau), hors violation de contrainte."""


def http_url(database_url: str) -> str:
    """`libsql://base-org.turso.io` (format donné par Turso) → `https://...`."""
    url = database_url.strip().rstrip("/")
    if url.startswith("libsql://"):
        url = "https://" + url.removeprefix("libsql://")
    return url


@lru_cache
def _shared_client(database_url: str, auth_token: str) -> httpx.Client:
    """Un client par base, réutilisé entre requêtes (connexion TLS gardée ouverte)."""
    headers = {"Authorization": f"Bearer {auth_token}"} if auth_token else {}
    return httpx.Client(base_url=http_url(database_url), headers=headers, timeout=TIMEOUT_SECONDS)


def _encode(value: Any) -> dict:
    if value is None:
        return {"type": "null"}
    if isinstance(value, bool):
        return {"type": "integer", "value": str(int(value))}
    if isinstance(value, int):
        return {"type": "integer", "value": str(value)}
    if isinstance(value, float):
        return {"type": "float", "value": value}
    if isinstance(value, str):
        return {"type": "text", "value": value}
    if isinstance(value, bytes | bytearray | memoryview):
        return {"type": "blob", "base64": base64.b64encode(bytes(value)).decode()}
    raise TypeError(f"Type non pris en charge par la base : {type(value).__name__}")


def _decode(value: dict) -> Any:
    kind = value["type"]
    if kind == "null":
        return None
    if kind == "integer":
        return int(value["value"])
    if kind == "float":
        return float(value["value"])
    if kind == "text":
        return value["value"]
    if kind == "blob":
        data = value["base64"]
        # le serveur peut omettre le remplissage « = » final
        return base64.b64decode(data + "=" * (-len(data) % 4))
    raise TursoError(f"Type de valeur inconnu renvoyé par Turso : {kind}")


class TursoCursor:
    def __init__(self, result: dict):
        names = [col.get("name") for col in result.get("cols", [])]
        self._rows = [
            dict(zip(names, (_decode(v) for v in row), strict=True))
            for row in result.get("rows", [])
        ]
        self.rowcount: int = result.get("affected_row_count", 0)
        rowid = result.get("last_insert_rowid")
        self.lastrowid: int | None = int(rowid) if rowid is not None else None

    def fetchone(self) -> dict | None:
        return self._rows.pop(0) if self._rows else None

    def fetchall(self) -> list[dict]:
        rows, self._rows = self._rows, []
        return rows


class TursoConnection:
    """Les méthodes de sqlite3.Connection utilisées par l'application."""

    def __init__(self, database_url: str, auth_token: str):
        self._client = _shared_client(database_url, auth_token)

    def _pipeline(self, statements: list[tuple[str, Sequence[Any]]]) -> list[dict]:
        requests = [
            {"type": "execute", "stmt": {"sql": sql, "args": [_encode(p) for p in params]}}
            for sql, params in statements
        ]
        try:
            response = self._client.post(
                "/v2/pipeline", json={"requests": [*requests, {"type": "close"}]}
            )
        except httpx.HTTPError as exc:
            raise TursoError(f"Turso injoignable : {exc}") from exc
        if response.status_code != 200:
            raise TursoError(f"Turso a répondu {response.status_code} : {response.text[:200]}")
        results = []
        for item in response.json()["results"][: len(requests)]:
            if item["type"] == "error":
                error = item["error"]
                if (error.get("code") or "").startswith("SQLITE_CONSTRAINT"):
                    raise sqlite3.IntegrityError(error["message"])
                raise TursoError(error["message"])
            results.append(item["response"]["result"])
        return results

    def execute(self, sql: str, params: Sequence[Any] = ()) -> TursoCursor:
        return TursoCursor(self._pipeline([(sql, params)])[0])

    def executescript(self, script: str) -> None:
        statements = [s.strip() for s in script.split(";") if s.strip()]
        self._pipeline([(s, ()) for s in statements])

    def commit(self) -> None:
        """Rien à faire : chaque requête est déjà validée par Turso."""

    def close(self) -> None:
        """Le client HTTP est partagé entre requêtes : il reste ouvert."""
