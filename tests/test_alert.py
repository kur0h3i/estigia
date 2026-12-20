import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
import estigia


def fake_server():
    got = []

    class R(BaseHTTPRequestHandler):
        def do_POST(self):
            got.append((self.headers["Title"], self.headers["Tags"], self.rfile.read(int(self.headers["Content-Length"])).decode()))
            self.send_response(200); self.end_headers()
        def log_message(self, *a): pass
    srv = HTTPServer(("127.0.0.1", 0), R)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, got


def test_alert_post_grouped(monkeypatch):
    srv, got = fake_server()
    monkeypatch.setattr(estigia, "ALERT_URL", f"http://127.0.0.1:{srv.server_port}/t")
    estigia.notify([("new", f"k{i}", f"eq{i}", "10.0.0.1") for i in range(12)] + [("gone", "z", "Ñandú", "")])
    srv.shutdown()
    title, tags, body = got[0]
    lines = body.split("\n")
    assert len(got) == 1 and title == "Estigia" and tags and len(lines) == 11
    assert lines[0] == "Nuevo equipo: eq0 (10.0.0.1)" and lines[-1] == "y 3 más"


def test_alert_failure_is_warning(monkeypatch):
    monkeypatch.setattr(estigia, "_warn", {})
    monkeypatch.setattr(estigia, "ALERT_URL", "http://127.0.0.1:1/x")  # nadie escucha
    estigia.notify([("new", "k", "eq", "")])
    assert "alert" in estigia._warn
    monkeypatch.setattr(estigia, "ALERT_URL", "file:///etc/passwd")
    estigia.notify([("new", "k", "eq", "")])
    assert "http" in estigia._warn["alert"]
