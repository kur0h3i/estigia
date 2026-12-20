import estigia


def node(i, status="online", **kw):
    return {"id": i, "type": "lan", "label": i, "status": status, "site": "casa", "ip": "10.0.0." + i[-1], **kw}


def test_history(tmp_path, monkeypatch):
    monkeypatch.setattr(estigia, "_db", {"con": None, "lock": estigia.threading.Lock()})
    estigia.init_db(str(tmp_path / "h.db"))
    g = {"nodes": [{"id": "net", "type": "subred", "label": "n", "status": "online"}, node("aa:01"), node("aa:02", "unknown")], "links": []}
    assert estigia.history_step(g, now=1000, grace=100) == []  # siembra en silencio
    assert estigia.q("SELECT count(*) c FROM devices")[0]["c"] == 2 and estigia.q("SELECT * FROM events") == []
    g["nodes"].append(node("aa:03"))
    assert [e[:2] for e in estigia.history_step(g, now=1060, grace=100)] == [("new", "aa:03|casa")]
    g["nodes"].pop(1)  # aa:01 deja de verse
    assert estigia.history_step(g, now=1100, grace=100) == []  # dentro de la gracia
    assert [e[:2] for e in estigia.history_step(g, now=1200, grace=100)] == [("gone", "aa:01|casa")]
    assert estigia.history_step(g, now=1300, grace=100) == []  # no repite
    g["nodes"].append(node("aa:01"))
    assert [e[:2] for e in estigia.history_step(g, now=1400, grace=100)] == [("back", "aa:01|casa")]
    g["nodes"].append({"id": "ts:1", "type": "pc", "label": "ts", "status": "offline"})  # offline desde el principio: sin alerta
    assert estigia.history_step(g, now=1500, grace=100) == []
    ev = estigia.q("SELECT kind FROM events ORDER BY id")
    assert [r["kind"] for r in ev] == ["new", "gone", "back"]
    apply = estigia.apply_db({"nodes": [node("aa:01")], "links": []})["nodes"][0]
    assert apply["first_seen"] == 1000 and apply["last_seen"] == 1500


def test_db_off(tmp_path, monkeypatch):
    monkeypatch.setattr(estigia, "_db", {"con": None, "lock": estigia.threading.Lock()})
    monkeypatch.setattr(estigia, "_warn", {})
    estigia.init_db(str(tmp_path / "no" / "h.db"))  # directorio inexistente
    assert "db" in estigia._warn and estigia.history_step({"nodes": [], "links": []}) == []


def _db_fresh(tmp_path, monkeypatch):
    monkeypatch.setattr(estigia, "_db", {"con": None, "lock": estigia.threading.Lock()})
    estigia.init_db(str(tmp_path / "h.db"))


def test_failed_site_no_gone_no_back(tmp_path, monkeypatch):
    _db_fresh(tmp_path, monkeypatch)
    monkeypatch.setattr(estigia, "SITE_NAME", "aqui")
    g = {"nodes": [node("aa:01"), {"id": "ts:1", "type": "pc", "label": "ts", "status": "online"}], "links": []}
    estigia.history_step(g, now=1000, grace=100)
    g["nodes"] = [g["nodes"][1]]  # agente caído: no hay equipos de casa
    for failed in ({"casa"}, {"*"}):
        assert estigia.history_step(g, now=5000, grace=100, failed=failed) == []
    assert [e[:2] for e in estigia.history_step(g, now=5100, grace=100)] == [("gone", "aa:01|casa")]  # sin fallo sí


def test_failed_site_then_visible_no_back(tmp_path, monkeypatch):
    _db_fresh(tmp_path, monkeypatch)
    g = {"nodes": [node("aa:01")], "links": []}
    estigia.history_step(g, now=1000, grace=100)
    estigia.history_step({"nodes": [], "links": []}, now=9000, grace=100, failed={"casa"})
    assert estigia.history_step(g, now=9060, grace=100) == []
    assert estigia.q("SELECT count(*) c FROM events")[0]["c"] == 0


def test_hostname_replaces_vendor_label(tmp_path, monkeypatch):
    _db_fresh(tmp_path, monkeypatch)
    estigia.history_step({"nodes": [node("aa:01", "unknown")], "links": []}, now=1000)
    estigia.q("UPDATE devices SET hostname='portatil' WHERE key='aa:01|casa'")
    n = estigia.apply_db({"nodes": [node("aa:01", "unknown")], "links": []})["nodes"][0]
    assert n["label"] == "portatil" and n["hostname"] == "portatil"
    n = estigia.apply_db({"nodes": [node("aa:01", "online")], "links": []})["nodes"][0]
    assert n["label"] == "aa:01"  # un equipo reconocido conserva su nombre


def test_enrich_site_and_retry(tmp_path, monkeypatch):
    _db_fresh(tmp_path, monkeypatch)
    monkeypatch.setattr(estigia, "SITE_NAME", "casa")
    g = {"nodes": [node("aa:01"), {**node("aa:02"), "site": "lab"}], "links": []}
    estigia.history_step(g, now=1000)
    calls = []
    monkeypatch.setattr(estigia, "resolve_name", lambda ip: calls.append(ip) or "")
    estigia.enrich_step(now=2000)
    assert calls == ["10.0.0.1"]  # solo el de este sitio, aunque lab tenga el mismo rango
    estigia.enrich_step(now=2000 + 3600)
    assert len(calls) == 1  # fallido: aún no
    estigia.enrich_step(now=2000 + 6 * 3600 + 1)
    assert len(calls) == 2
