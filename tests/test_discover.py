import csv, io, json, socket, socketserver, threading
from http.server import BaseHTTPRequestHandler
import estigia

HEAD = b"\0\0\x84\0\0\1\0\1\0\0\0\0"
QNAME = b"\x017\x010\x0210\x07in-addr\x04arpa\0"


def reply(rdata):
    """Respuesta mDNS falsa: la pregunta y un PTR con ese rdata."""
    return HEAD + QNAME + b"\0\x0c\0\1" + b"\xc0\x0c\0\x0c\0\1\0\0\0\x78" + len(rdata).to_bytes(2, "big") + rdata


def test_parse_ptr():
    assert estigia.parse_ptr(reply(b"\x08portatil\x05local\0")) == "portatil"
    off = 12 + len(b"\x017\x010\x0210")  # puntero de compresión a "in-addr.arpa" de la pregunta
    assert estigia.parse_ptr(reply(b"\x03pc1\xc0" + bytes([off]))) == "pc1.in-addr.arpa"
    assert estigia.parse_ptr(b"\0" * 5) == ""
    assert estigia.parse_ptr(reply(b"\xc0" + bytes([len(reply(b""))]))) == ""  # puntero a sí mismo: no se cuelga


def test_resolve_name_mdns(monkeypatch):
    def no_dns(ip):
        raise socket.herror
    monkeypatch.setattr(estigia.socket, "gethostbyaddr", no_dns)
    srv = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    srv.bind(("127.0.0.1", 0))

    def serve():
        qry, addr = srv.recvfrom(512)
        assert qry.endswith(b"\x00\x0c\x80\x01") and b"\x011\x010\x010\x03127\x07in-addr" in qry[12:]  # PTR con bit QU
        srv.sendto(reply(b"\x06camara\x05local\0"), addr)
    threading.Thread(target=serve, daemon=True).start()
    assert estigia.resolve_name("127.0.0.1", srv.getsockname()[1]) == "camara"
    assert estigia.resolve_name("no-es-ip") == ""
    srv.close()


def test_ports(monkeypatch):
    ls = socket.socket()
    ls.bind(("127.0.0.1", 0)); ls.listen()
    p = ls.getsockname()[1]
    assert estigia.scan_ports("127.0.0.1", {p: "prueba", 1: "x"}) == [{"port": p, "name": "prueba"}]
    monkeypatch.setitem(estigia._last, "g", {"nodes": [{"id": "a", "ip": "127.0.0.1"}], "links": []})
    monkeypatch.setattr(estigia, "_ports_last", {})
    assert estigia.H.ports(None, "8.8.8.8")[0] == 404  # fuera del mapa
    assert estigia.H.ports(None, "x; rm")[0] == 400
    assert estigia.H.ports(None, "127.0.0.1")[0] == 200
    assert estigia.H.ports(None, "127.0.0.1")[0] == 429  # una consulta cada 5 s
    ls.close()


def test_csv_formulas():
    g = {"nodes": [{"id": "a", "type": "lan", "label": "=HYPERLINK(\"http://x\")", "status": "online", "ip": "10.0.0.1", "vendor": "+cmd", "first_seen": 0},
                   {"id": "n", "type": "subred", "label": "10.0.0.0/24", "status": "online"}],
         "links": [{"source": "n", "target": "a"}]}
    rows = list(csv.reader(io.StringIO(estigia.export_csv(g))))
    assert len(rows) == 2 and rows[1][1].startswith("'=") and rows[1][5] == "'+cmd" and rows[1][7] == "10.0.0.0/24"


def test_docker_fake_socket(monkeypatch, tmp_path):
    class R(BaseHTTPRequestHandler):
        def do_GET(self):
            body = json.dumps([{"Id": "abc", "Names": ["/web"], "State": "running"}, {"Id": "def", "Names": ["/db"], "State": "exited"}]).encode()
            self.send_response(200); self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body)
        def log_message(self, *a): pass
    path = str(tmp_path / "d.sock")
    srv = socketserver.ThreadingUnixStreamServer(path, R)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    monkeypatch.setattr(estigia, "DOCKER_SOCK", path)
    g = {"nodes": [{"id": "h:1", "type": "servidor", "ip": "100.1.1.1"}, {"id": "h:1>192.168.1.0/24", "type": "subred"}], "links": []}
    estigia.add_docker(g, estigia.docker_containers(), "100.1.1.1")
    srv.shutdown()
    n = {x["label"]: x for x in g["nodes"] if x["type"] == "vm"}
    assert n["web"]["status"] == "online" and n["db"]["status"] == "offline" and n["web"]["id"] == "docker:web"
    assert {"source": "h:1>192.168.1.0/24", "target": "docker:db"} in g["links"]


def test_ports_site_and_lock(monkeypatch):
    monkeypatch.setattr(estigia, "SITE_NAME", "casa")
    monkeypatch.setitem(estigia._last, "g", {"nodes": [{"id": "a", "ip": "10.0.0.1", "site": "casa"}, {"id": "b", "ip": "10.0.0.2", "site": "lab"},
                                                         {"id": "c", "ip": "100.64.0.3"}], "links": []})
    monkeypatch.setattr(estigia, "_ports_last", {})
    monkeypatch.setattr(estigia, "scan_ports", lambda ip: [])
    assert estigia.H.ports(None, "10.0.0.2")[0] == 404  # misma subred en otra casa
    assert estigia.H.ports(None, "100.64.0.3")[0] == 200
    assert estigia.H.ports(None, "10.0.0.1")[0] == 200
    estigia._ports_lock.acquire()
    try:
        assert estigia.H.ports(None, "10.0.0.1")[0] == 429  # escaneo en marcha
    finally:
        estigia._ports_lock.release()
