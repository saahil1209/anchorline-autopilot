"""Alpaca's HTTP sessions: no pooled connections to go stale, and reads are retried when the server drops a connection.
(14 Dec 2026: the smoke test crashed twice with RemoteDisconnected after a long wait on the model.)"""
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from autopilot.clients import harden_session, make_trading_client
from autopilot.market_data import make_data_client

ENV = {"ALPACA_API_KEY": "k", "ALPACA_SECRET_KEY": "s"}


@pytest.mark.parametrize("make", [make_trading_client, make_data_client])
def test_alpaca_clients_close_connections_and_retry_only_reads(make):
    session = make(ENV)._session
    retry = session.get_adapter("https://paper-api.alpaca.markets").max_retries
    assert session.headers["Connection"] == "close"
    assert retry.total == 3 and "GET" in retry.allowed_methods and "POST" not in retry.allowed_methods


def test_a_read_survives_one_dropped_connection():
    hits = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            hits.append(1)
            if len(hits) == 1:
                self.connection.close()          # the server hangs up without answering
                return
            body = b'{"ok": true}'
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        import requests
        session = harden_session(requests.Session())
        assert session.get(f"http://127.0.0.1:{server.server_port}/account", timeout=5).json() == {"ok": True}
        assert len(hits) == 2
    finally:
        server.shutdown()
