import estigia

ST = {"MagicDNSSuffix": "x.ts.net",
      "Self": {"HostName": "uno", "DNSName": "srv-uno.x.ts.net.", "TailscaleIPs": ["100.1.1.1"], "OS": "linux", "Online": True, "PrimaryRoutes": ["192.168.1.0/24"]},
      "Peer": {"a": {"HostName": "tel", "DNSName": "movil.x.ts.net.", "TailscaleIPs": ["100.1.1.2"], "OS": "iOS", "Online": False}}}

def test_build():
    g = estigia.build(ST)
    t = {n["label"]: n for n in g["nodes"]}
    assert t["srv-uno"]["type"] == "router" and t["movil"]["type"] == "movil" and t["movil"]["status"] == "offline"
    assert {"source": "srv-uno:100.1.1.1", "target": "srv-uno:100.1.1.1>192.168.1.0/24"} in g["links"]
    assert len(g["links"]) == 3


def test_scan():
    devs = estigia.parse_arp("192.168.1.5\taa:BB:cc:00:00:01\tAcme\nbasura\n192.168.1.6\taa:bb:cc:00:00:02\t\n")
    assert [d["mac"] for d in devs] == ["aa:bb:cc:00:00:01", "aa:bb:cc:00:00:02"]
    g = estigia.add_scans({"nodes": [], "links": []}, [{"net": "10.0.0.0/24", "hostip": "none", "devices": devs}])
    assert len(g["nodes"]) == 3 and {"source": "10.0.0.0/24", "target": "aa:bb:cc:00:00:01"} in g["links"]


def test_vms():
    g = {"nodes": [{"id": "srv-lab:100.1.1.9", "ip": "100.1.1.9"}], "links": []}
    estigia.add_vms(g, [{"vmid": 100, "name": "kali", "kind": "qemu", "node": "lab", "running": False, "ip": None}], "100.1.1.9")
    assert g["nodes"][1]["status"] == "offline" and g["links"] == [{"source": "srv-lab:100.1.1.9", "target": "vm:lab:100"}]


def test_same_net_two_sites():
    """192.168.1.0/24 de dos servidores = dos nodos distintos."""
    g = {"nodes": [{"id": "a:1", "type": "router", "ip": "100.1.1.1"}, {"id": "b:2", "type": "router", "ip": "100.1.1.2"}], "links": []}
    sc = lambda ip, mac: {"net": "192.168.1.0/24", "hostip": ip, "devices": [{"ip": "192.168.1.1", "mac": mac, "vendor": ""}]}
    estigia.add_scans(g, [sc("100.1.1.1", "aa:00"), sc("100.1.1.2", "bb:00")])
    assert len([n for n in g["nodes"] if n["type"] == "subred"]) == 2 and len(g["links"]) == 4


def test_internet_leg():
    g = {"nodes": [{"id": "a:1", "type": "router", "ip": "100.1.1.1"}], "links": []}
    sc = {"net": "192.168.1.0/24", "hostip": "100.1.1.1", "site": "Internet · Site 1",
          "devices": [{"ip": "192.168.1.1", "mac": "aa:00", "vendor": "Huawei"}, {"ip": "192.168.1.5", "mac": "bb:00", "vendor": ""}]}
    estigia.add_scans(g, [sc])
    assert {"source": "aa:00", "target": "site:Internet · Site 1"} in g["links"]
    assert len([n for n in g["nodes"] if n["type"] == "internet"]) == 1
    gw = next(n for n in g["nodes"] if n.get("mac") == "aa:00")
    assert (gw["type"], gw["status"]) == ("router", "online")  # el router es tuyo, no gris


def test_known(tmp_path, monkeypatch):
    f = tmp_path / "k.json"
    f.write_text('{"AA:00": {"name": "Mi PC", "type": "pc"}}')
    monkeypatch.setattr(estigia, "KNOWN_FILE", str(f))
    g = estigia.add_scans({"nodes": [], "links": []}, [{"net": "10.0.0.0/24", "hostip": "x", "devices": [
        {"ip": "10.0.0.5", "mac": "aa:00", "vendor": ""}, {"ip": "10.0.0.6", "mac": "bb:00", "vendor": "TP-Link"}]}])
    n = {x["mac"]: x for x in g["nodes"] if x.get("mac")}
    assert (n["aa:00"]["label"], n["aa:00"]["type"], n["aa:00"]["status"]) == ("Mi PC", "pc", "online")
    assert n["bb:00"]["status"] == "unknown"


def test_vm_in_its_bridge_net():
    h = "srv-lab:100.1.1.9"
    g = {"nodes": [{"id": h, "ip": "100.1.1.9"}, {"id": h + ">10.10.10.0/24", "type": "subred"},
                   {"id": "bc:24:11:00:00:01", "type": "lan", "status": "unknown", "mac": "bc:24:11:00:00:01"}], "links": []}
    vm = lambda mac: {"vmid": 100, "name": "ad", "kind": "qemu", "node": "lab", "running": True, "ip": None, "nics": [(mac, "10.10.10.0/24")]}
    estigia.add_vms(g, [vm("bc:24:11:00:00:01")], "100.1.1.9")  # ya visto por ARP: mismo nodo, ahora vm
    assert g["nodes"][2]["type"] == "vm" and len(g["nodes"]) == 3
    estigia.add_vms(g, [vm("bc:24:11:00:00:02")], "100.1.1.9")  # no visto: nodo nuevo dentro de su red
    assert {"source": h + ">10.10.10.0/24", "target": "vm:lab:100"} in g["links"]


def test_lan_and_tailnet_same_device():
    g = {"nodes": [{"id": "pc:1", "ip": "100.1.1.7", "type": "pc"}], "links": []}
    sc = {"net": "10.0.0.0/24", "hostip": "none", "ts": {"10.0.0.7": "100.1.1.7"},
          "devices": [{"ip": "10.0.0.7", "mac": "aa:07", "vendor": "Dell"}, {"ip": "10.0.0.8", "mac": "aa:08", "vendor": ""}]}
    estigia.add_scans(g, [sc])
    assert {"source": "10.0.0.0/24", "target": "pc:1"} in g["links"]
    assert not any(n.get("mac") == "aa:07" for n in g["nodes"]) and any(n.get("mac") == "aa:08" for n in g["nodes"])


def test_infer_by_wan():
    g = {"nodes": [{"id": "net", "type": "subred"}, {"id": "a", "wan": "1.2.3.4"}, {"id": "b", "wan": "1.2.3.4"}, {"id": "c", "wan": "9.9.9.9"}],
         "links": [{"source": "net", "target": "a"}]}
    estigia.infer_by_wan(g)
    assert {"source": "net", "target": "b", "inferred": True} in g["links"] and len(g["links"]) == 2


def test_without_tailscale():
    assert estigia.build({}) == {"nodes": [], "links": []}


def test_hide_tags(monkeypatch):
    monkeypatch.setattr(estigia, "HIDE_TAGS", {"tag:x"})
    st = {"Self": {"HostName": "a", "DNSName": "a.x.ts.net.", "TailscaleIPs": ["100.1.1.1"], "OS": "linux", "Online": True},
          "Peer": {"p": {"HostName": "s", "DNSName": "s.x.ts.net.", "TailscaleIPs": ["100.1.1.2"], "OS": "linux", "Tags": ["tag:x"]}}}
    assert [n["label"] for n in estigia.build(st)["nodes"] if n["type"] != "tailnet"] == ["a"]
