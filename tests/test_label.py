import http.client, json, threading
from http.server import ThreadingHTTPServer
import estigia

G = {"nodes": [{"id": "aa:01", "type": "lan", "label": "Acme", "status": "unknown", "site": "casa"}], "links": []}


def setup(monkeypatch, tmp_path, token="s3cret"):
    monkeypatch.setattr(estigia, "_db", {"con": None, "lock": threading.Lock()})
    estigia.init_db(str(tmp_path / "l.db"))
    monkeypatch.setattr(estigia, "ADMIN_TOKEN", token)
    monkeypatch.setitem(estigia._last, "g", G)
    srv = ThreadingHTTPServer(("127.0.0.1", 0), estigia.H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


def post(srv, body, **h):
    c = http.client.HTTPConnection("127.0.0.1", srv.server_port)
    hd = {"Content-Type": "application/json", "X-Estigia-Token": "s3cret", **h}
    c.request("POST", "/api/label", json.dumps(body) if not isinstance(body, str) else body, hd)
    r = c.getresponse()
    return r.status


def test_label(monkeypatch, tmp_path):
    srv = setup(monkeypatch, tmp_path)
    ok = {"id": "aa:01", "name": "Impresora", "type": "lan"}
    assert post(srv, ok, **{"X-Estigia-Token": "malo"}) == 403
    assert post(srv, ok, Origin="http://evil.example") == 403
    assert post(srv, ok, **{"Content-Type": "text/plain"}) == 415
    assert post(srv, {**ok, "name": "x" * 41}) == 400 and post(srv, {**ok, "type": "root"}) == 400
    assert post(srv, {**ok, "id": "zz"}) == 404 and post(srv, "x" * 3000) == 413
    assert estigia.q("SELECT * FROM labels") == []
    assert post(srv, ok, Origin=f"http://127.0.0.1:{srv.server_port}") == 200
    g = estigia.apply_db({"nodes": [dict(G["nodes"][0])], "links": []})
    n = g["nodes"][0]
    assert (n["label"], n["type"], n["status"]) == ("Impresora", "lan", "online")  # la etiqueta reconoce el equipo
    assert post(srv, {"id": "aa:01", "name": ""}) == 200 and estigia.q("SELECT * FROM labels") == []
    srv.shutdown()


def test_label_off(monkeypatch, tmp_path):
    srv = setup(monkeypatch, tmp_path, token="")
    assert post(srv, {"id": "aa:01", "name": "x"}, **{"X-Estigia-Token": ""}) == 403
    srv.shutdown()
