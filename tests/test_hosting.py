"""Staying awake on free hosting."""

import threading
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest
from fastapi.testclient import TestClient

from documind.api import create_app
from documind.awake import KeepAwake
from documind.pipeline import DocuMind
from tests.conftest import make_settings


def at(hour, minute=0):
    return datetime(2026, 1, 1, hour, minute, tzinfo=timezone.utc)


def test_awake_hours():
    day = KeepAwake("https://site.example/", "00:30-20:30")
    assert day.url == "https://site.example/api/health"
    assert [day.is_time(at(*t)) for t in ((0, 29), (0, 30), (12,), (20, 29), (20, 30))] == [False, True, True, True, False]
    night = KeepAwake("https://site.example", "22:00-06:00")
    assert [night.is_time(at(h)) for h in (21, 22, 3, 6)] == [False, True, True, False]


@pytest.mark.parametrize("hours", ["always", "1-2-3", "25:00-26:00"])
def test_unclear_hours_are_refused(hours):
    with pytest.raises(ValueError, match="00:30-20:30"):
        KeepAwake("https://site.example", hours)


def test_visits_the_site_and_survives_errors():
    paths, enough = [], threading.Event()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            paths.append(self.path)
            self.send_response(502 if len(paths) == 1 else 200)
            self.end_headers()
            if len(paths) >= 3:
                enough.set()

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    awake = KeepAwake(f"http://127.0.0.1:{server.server_port}", "00:00-23:59", interval=0.01)
    awake.is_time = lambda: True
    awake.start()
    try:
        assert enough.wait(5), "the first answer was an error, and the visits stopped"
    finally:
        awake.stop()
        server.shutdown()
    assert set(paths) == {"/api/health"}


def test_only_runs_with_hours_and_an_address(tmp_path, monkeypatch):
    monkeypatch.delenv("RENDER_EXTERNAL_URL", raising=False)

    def awake(name, **settings):
        app = create_app(DocuMind(make_settings(tmp_path / name, **settings)))
        with TestClient(app):
            return app.state.site.keep_awake

    assert awake("a") is None
    assert awake("b", awake_hours="00:30-20:30") is None
    monkeypatch.setenv("RENDER_EXTERNAL_URL", "https://site.example")
    assert awake("c") is None
    assert awake("d", awake_hours="00:30-20:30").url == "https://site.example/api/health"
