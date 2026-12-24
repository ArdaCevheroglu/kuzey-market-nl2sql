from __future__ import annotations

import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / "eval")]

import make_shadow_db  # noqa: E402
from nl2sql.database import Database  # noqa: E402
from nl2sql.llm import PROVIDERS, Completion  # noqa: E402

DEV_DB = ROOT / "data/ecommerce_dev.db"


@pytest.fixture(scope="session")
def shadow_db(tmp_path_factory) -> Path:
    path = tmp_path_factory.mktemp("db") / "shadow.db"
    make_shadow_db.build(DEV_DB, path)
    return path


@pytest.fixture
def db():
    database = Database(DEV_DB)
    yield database
    database.close()


def plan(sql: str = "", action: str = "query", answer: str = "", columns=(), assumptions=()) -> str:
    """Modelin döndüreceği JSON."""
    listed = [{"name": name, "label": name, "format": fmt} for name, fmt in columns]
    return json.dumps(
        {"analysis": "", "action": action, "sql": sql, "columns": listed, "answer": answer, "assumptions": list(assumptions)}
    )


class FakeLLM:
    """Hazır yanıtları sırayla verir ve kendisine gönderilen metinleri saklar."""

    provider = PROVIDERS["anthropic"]
    model = "sahte"

    def __init__(self, *replies: str | Exception):
        self.replies = list(replies)
        self.prompts: list[str] = []

    def complete(self, system: str, user: str) -> Completion:
        self.prompts.append(system + user)
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return Completion(reply, 1000, 100)


@pytest.fixture
def http_server():
    """Yerel sahte model sunucusu: `replies` listesindeki (durum, gövde) çiftlerini sırayla döner."""

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            self.server.requests.append((self.path, dict(self.headers), body))
            status, reply = self.server.replies.pop(0)
            payload = json.dumps(reply).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, *_):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    server.requests, server.replies = [], []
    server.url = f"http://127.0.0.1:{server.server_port}"
    threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True).start()
    yield server
    server.shutdown()
    server.server_close()
