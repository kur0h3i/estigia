"""Estigia: genera el JSON {nodes, links} de la tailnet y lo sirve en /api/topology."""
import concurrent.futures, csv, hmac, http.client, io, ipaddress, ssl, json, mimetypes, os, socket, sqlite3, subprocess, threading, time, urllib.request
from urllib.parse import parse_qs, urlsplit
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

STATIC = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")
SOCK = os.environ.get("TS_SOCKET", "/var/run/tailscale/tailscaled.sock")


# "iface=red,iface=red", p. ej. eth0=192.168.1.0/24; vacío = este servidor no escanea
SCAN_NETS = [p.split("=", 1) for p in os.environ.get("SCAN_NETS", "").split(",") if "=" in p]
BIND_IP = os.environ.get("BIND", "127.0.0.1")  # IP tailnet de este servidor: identifica de quién es cada escaneo
SCAN_PEERS = [u for u in os.environ.get("SCAN_PEERS", "").split(",") if u]  # p. ej. http://100.64.0.2:8110
SITE_NAME = os.environ.get("SITE_NAME", "")  # nombre del sitio de este servidor, p. ej. "Internet · Casa"
HIDE_TAGS = {t for t in os.environ.get("HIDE_TAGS", "").split(",") if t}  # etiquetas de Tailscale a ocultar (p. ej. sidecars de nombre)
KNOWN_FILE = os.environ.get("KNOWN_FILE", os.path.join(os.path.dirname(os.path.abspath(__file__)), "known.json"))
SCAN_TTL = 120
_cache = {"v": []}
# Todo lo nuevo es opcional y apagado por defecto
DB_FILE = os.environ.get("DB_FILE", "/data/estigia.db")  # historial; si no se puede abrir, se desactiva con un aviso
ADMIN_TOKEN = os.environ.get("ADMIN_TOKEN", "")  # sin token no se pueden editar nombres
ALERT_URL = os.environ.get("ALERT_URL", "")  # webhook estilo ntfy
ALERT_GRACE = int(os.environ.get("ALERT_GRACE", "600"))  # s sin verse antes de dar un equipo por desaparecido
DOCKER_SOCK = os.environ.get("DOCKER_SOCK", "")  # vacío = sin contenedores
_db = {"con": None, "lock": threading.Lock()}
_ports_lock = threading.Lock()  # un escaneo de puertos a la vez
_warn = {}  # avisos propios (db, alerta) que salen en warnings
_last = {"g": None}  # último grafo construido
LABEL_TYPES = ("pc", "servidor", "movil", "lan", "router", "vm")
HUB = ("tailnet", "subred", "internet", "grupo")


def sid(host_id, net):
    """Id de subred por servidor: 192.168.1.0/24 en casa y en otro sitio son redes distintas."""
    return f"{host_id}>{net}"


def parse_arp(out):
    """Líneas `IP<tab>MAC<tab>fabricante` de arp-scan --plain."""
    devs = []
    for ln in out.splitlines():
        f = ln.split("\t")
        if len(f) >= 2 and f[0].count(".") == 3:
            devs.append({"ip": f[0], "mac": f[1].lower(), "vendor": f[2] if len(f) > 2 else ""})
    return devs


def lan_peers(net):
    """IP de LAN -> IP tailnet de los peers vistos en esta red: si un equipo está en la LAN y en Tailscale, es el mismo y es tuyo."""
    out, netw = {}, ipaddress.ip_network(net)
    try:
        for p in tailscale_status().get("Peer", {}).values():
            for a in [p.get("CurAddr", ""), *(p.get("Addrs") or [])]:
                try:
                    ip = ipaddress.ip_address(a.rsplit(":", 1)[0].strip("[]"))
                except ValueError:
                    continue
                if ip in netw:
                    out[str(ip)] = p["TailscaleIPs"][0]
    except Exception:
        pass
    return out


def scan_loop():
    """Escanea en segundo plano cada SCAN_TTL s; las peticiones leen la caché y no esperan al arp-scan."""
    while True:
        res = []
        for iface, net in SCAN_NETS:
            try:
                r = subprocess.run(["arp-scan", "--plain", "--retry=2", f"--interface={iface}", net],
                                   capture_output=True, text=True, timeout=60)
                # interfaz caída (puente sin VMs encendidas): vacío con nota, no un error
                res.append({"net": net, "hostip": BIND_IP, "site": SITE_NAME, "devices": parse_arp(r.stdout), "ts": lan_peers(net),
                            **({"note": r.stderr.strip()} if r.returncode else {})})
            except Exception as e:
                res.append({"net": net, "hostip": BIND_IP, "site": SITE_NAME, "devices": [], "note": str(e)})
        _cache["v"] = res
        time.sleep(SCAN_TTL)


def local_scan():
    return _cache["v"]


def peer_scans():
    out, warn = [], []
    for u in SCAN_PEERS:
        try:
            r = json.load(urllib.request.urlopen(u.rstrip("/") + "/api/scan", timeout=8))
            if not isinstance(r, list):
                raise ValueError("agente con versión antigua, actualízalo")
            out += r
        except Exception as e:  # un agente caído no tumba el mapa
            warn.append(f"{u}: {e}")
    return out, warn


PVE_URL = os.environ.get("PVE_URL", "")      # https://pve.example:8006
PVE_TOKEN = os.environ.get("PVE_TOKEN", "")  # usuario@reino!nombre=secreto (rol PVEAuditor)


def pve_get(path):
    ctx = ssl.create_default_context()
    ctx.check_hostname, ctx.verify_mode = False, ssl.CERT_NONE  # shortcut: Proxmox usa cert autofirmado, fijar CA si sale de la tailnet
    rq = urllib.request.Request(PVE_URL.rstrip("/") + "/api2/json" + path, headers={"Authorization": "PVEAPIToken=" + PVE_TOKEN})
    return json.load(urllib.request.urlopen(rq, timeout=8, context=ctx))["data"]


def pve_vms():
    out = []
    for r in pve_get("/cluster/resources?type=vm"):
        vm = {"vmid": r["vmid"], "name": r.get("name", str(r["vmid"])), "kind": r["type"], "node": r["node"],
              "running": r.get("status") == "running", "ip": None}
        if vm["running"]:  # IP solo con guest agent (qemu) o interfaz del contenedor (lxc)
            try:
                if vm["kind"] == "qemu":
                    ifs = pve_get(f"/nodes/{vm['node']}/qemu/{vm['vmid']}/agent/network-get-interfaces")["result"]
                    ips = [a["ip-address"] for i in ifs for a in i.get("ip-addresses", []) if a["ip-address-type"] == "ipv4" and not a["ip-address"].startswith("127.")]
                else:
                    ips = [i["inet"].split("/")[0] for i in pve_get(f"/nodes/{vm['node']}/lxc/{vm['vmid']}/interfaces") if i.get("inet") and i["name"] != "lo"]
                vm["ip"] = ips[0] if ips else None
            except Exception:
                pass
        vm["nics"] = pve_nics(vm)
        out.append(vm)
    return out


def pve_nics(vm):
    """[(mac, red CIDR)] de las tarjetas de red, leídas de la config (sirve aunque no haya guest agent)."""
    try:
        cfg = pve_get(f"/nodes/{vm['node']}/{vm['kind']}/{vm['vmid']}/config")
        br = {b["iface"]: str(ipaddress.ip_interface(b["cidr"]).network)
              for b in pve_get(f"/nodes/{vm['node']}/network") if b.get("cidr")}
    except Exception:
        return []
    nics = []
    for k, v in cfg.items():
        if k.startswith("net") and k[3:].isdigit():
            f = dict(p.split("=", 1) for p in v.split(",") if "=" in p)
            mac = (f.get("hwaddr") or next((x for x in f.values() if x.count(":") == 5), "")).lower()
            nics.append((mac, br.get(f.get("bridge"))))
    return nics


_pve = {"vms": [], "err": None}


def pve_loop():
    """Consulta Proxmox en segundo plano: el guest agent que no responde tarda ~3 s por VM y no debe frenar el mapa."""
    while True:
        try:
            _pve.update(vms=pve_vms(), err=None)
        except Exception as e:  # Proxmox caído: se conserva lo último y se avisa
            _pve["err"] = str(e)
        time.sleep(30)


def add_vms(g, vms, host_ip):
    byid = {n["id"]: n for n in g["nodes"]}
    host = next((n["id"] for n in g["nodes"] if n.get("ip") == host_ip), None)
    for v in vms:
        mac, net = next(iter(v.get("nics") or []), (None, None))
        state = "online" if v["running"] else "offline"
        n = byid.get(mac)  # ya vista por ARP: se reutiliza el nodo, no se duplica
        if n:
            n.update(type="vm", label=v["name"], os=v["kind"], status=state)
            continue
        nid = f"vm:{v['node']}:{v['vmid']}"
        g["nodes"].append({"id": nid, "type": "vm", "label": v["name"], "ip": v["ip"], "mac": mac or None, "os": v["kind"], "status": state})
        parent = sid(host, net) if host and net and sid(host, net) in byid else host  # en su red si la conocemos
        if parent:
            g["links"].append({"source": parent, "target": nid})
    return g


def static_version():
    """Cambia al editar la interfaz: las pestañas abiertas se recargan solas."""
    return max(int(os.path.getmtime(os.path.join(STATIC, f))) for f in os.listdir(STATIC))


def load_known():
    """known.json: {"mac": "Nombre"} o {"mac": {"name": "...", "type": "pc"}}; vacío si no existe."""
    try:
        raw = json.load(open(KNOWN_FILE))
    except FileNotFoundError:
        return {}
    return {m.lower(): v if isinstance(v, dict) else {"name": v} for m, v in raw.items()}


def add_scans(g, scans):
    known = load_known()
    ids = {n["id"] for n in g["nodes"]}
    for sc in scans:
        host = next((n["id"] for n in g["nodes"] if n.get("ip") == sc["hostip"]), None)
        net = sid(host, sc["net"]) if host else sc["net"]
        if net not in ids:
            g["nodes"].append({"id": net, "type": "subred", "label": sc["net"], "status": "online"})
            ids.add(net)
        if host and {"source": host, "target": net} not in g["links"]:
            g["links"].append({"source": host, "target": net})
        gw = str(ipaddress.ip_network(sc["net"]).network_address + 1)  # shortcut: el router es la .1, cambiar si no lo es
        for d in sc["devices"]:
            nid = d["mac"]
            if nid in ids:
                continue
            tsip = sc.get("ts", {}).get(d["ip"])
            peer = next((n["id"] for n in g["nodes"] if tsip and n.get("ip") == tsip), None)
            if peer:  # ya está en Tailscale: se une a esta red en vez de salir como desconocido
                if {"source": net, "target": peer} not in g["links"]:
                    g["links"].append({"source": net, "target": peer})
                continue
            is_gw = d["ip"] == gw and sc.get("site")
            k = known.get(d["mac"])
            mine = bool(k or is_gw)  # el router de cada casa cuenta como reconocido
            g["nodes"].append({"id": nid, "type": k.get("type", "lan") if k else "router" if is_gw else "lan",
                               "label": k["name"] if k else ("Router · " if is_gw else "") + (d["vendor"] or d["ip"]),
                               "ip": d["ip"], "mac": d["mac"], "vendor": d["vendor"], "site": sc.get("site", ""), "status": "online" if mine else "unknown"})
            g["links"].append({"source": net, "target": nid})
            ids.add(nid)
            if is_gw:  # el router de la casa tiene la pata a Internet
                site = "site:" + sc["site"]
                if site not in ids:
                    g["nodes"].append({"id": site, "type": "internet", "label": sc["site"], "status": "online"})
                    ids.add(site)
                g["links"].append({"source": nid, "target": site})
    return g


class _Unix(http.client.HTTPConnection):
    def __init__(self, path):
        super().__init__("localhost", timeout=8)
        self.path = path

    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX)
        self.sock.settimeout(8)
        self.sock.connect(self.path)


def tailscale_status():
    if not os.path.exists(SOCK):  # sin Tailscale: el mapa sigue con ARP/Proxmox
        return {}
    c = _Unix(SOCK)  # el host se ignora, hace falta para la API local
    c.request("GET", "/localapi/v0/status", headers={"Host": "local-tailscaled.sock"})
    return json.loads(c.getresponse().read())


def kind(os_name):
    return {"iOS": "movil", "android": "movil", "windows": "pc", "macOS": "pc"}.get(os_name, "servidor")


def wan_ip(addr):
    """IP pública del extremo directo de un peer ('' si es relay o privada)."""
    try:
        ip = ipaddress.ip_address(addr.rsplit(":", 1)[0].strip("[]"))
    except ValueError:
        return ""
    return "" if ip.is_private else str(ip)


def infer_by_wan(g):
    """Peers con la misma IP pública están tras el mismo router: si uno está en una red, los demás también."""
    nets, lan_of = {n["id"]: n for n in g["nodes"] if n.get("type") == "subred"}, {}
    for l in g["links"]:
        if l["source"] in nets:
            lan_of[l["target"]] = l["source"]
    by_wan = {}
    for n in g["nodes"]:
        if n.get("wan") and n["id"] in lan_of:
            by_wan.setdefault(n["wan"], lan_of[n["id"]])
    for n in g["nodes"]:
        if n.get("wan") and n["id"] not in lan_of and n["wan"] in by_wan:
            g["links"].append({"source": by_wan[n["wan"]], "target": n["id"], "inferred": True})
    return g


def build(st):
    if not st.get("Self"):
        return {"nodes": [], "links": []}
    nodes = [{"id": "tailnet", "type": "tailnet", "label": st.get("MagicDNSSuffix", "tailnet"), "status": "online"}]
    links = []
    peers = [st["Self"], *(q for q in st.get("Peer", {}).values() if not HIDE_TAGS.intersection(q.get("Tags") or []))]
    for p in peers:
        name = p.get("DNSName", "").split(".")[0] or p["HostName"]  # el renombrado de la consola cambia DNSName, no HostName
        pid = name + ":" + p["TailscaleIPs"][0]
        routes = p.get("PrimaryRoutes") or []
        nodes.append({"id": pid, "type": "router" if routes else kind(p.get("OS", "")),
                      "label": name, "ip": p["TailscaleIPs"][0], "os": p.get("OS"),
                      "status": "online" if p.get("Online") else "offline", "wan": wan_ip(p.get("CurAddr", ""))})
        links.append({"source": "tailnet", "target": pid})
        for r in routes:  # subnet router -> su subred
            nodes.append({"id": sid(pid, r), "type": "subred", "label": r, "status": "online"})
            links.append({"source": pid, "target": sid(pid, r)})
    return {"nodes": nodes, "links": links}


SCHEMA = """
CREATE TABLE IF NOT EXISTS devices(key TEXT PRIMARY KEY, mac TEXT, site TEXT, label TEXT, ip TEXT, hostname TEXT, vendor TEXT,
  kind TEXT, first_seen INT, last_seen INT, online INT, seen_count INT, host_try INT);
CREATE TABLE IF NOT EXISTS events(id INTEGER PRIMARY KEY, ts INT, kind TEXT, key TEXT, label TEXT, detail TEXT);
CREATE TABLE IF NOT EXISTS labels(id TEXT PRIMARY KEY, name TEXT, type TEXT);
"""


def init_db(path=None):
    """Abre el historial (WAL) y borra eventos de más de 90 días. Si no se puede, queda desactivado con un aviso."""
    try:
        con = sqlite3.connect(path or DB_FILE, check_same_thread=False)  # el Lock de _db serializa el uso entre hilos
        con.row_factory = sqlite3.Row
        con.execute("PRAGMA journal_mode=WAL")
        con.executescript(SCHEMA)
        con.execute("DELETE FROM events WHERE ts < ?", (int(time.time()) - 90 * 86400,))
        con.commit()
        _db["con"] = con
        _warn.pop("db", None)
    except (sqlite3.Error, OSError) as e:
        _db["con"] = None
        _warn["db"] = f"historial desactivado: {e}"


def q(sql, args=()):
    """Una sentencia con commit; lista vacía si no hay base de datos."""
    if not _db["con"]:
        return []
    with _db["lock"]:
        rows = _db["con"].execute(sql, args).fetchall()
        _db["con"].commit()
        return rows


def dkey(n):
    """Clave estable del equipo: mac|sitio en LAN; el id del nodo en Tailscale/VM/Docker."""
    return f"{n['id']}|{n['site']}" if "site" in n else n["id"]


def apply_db(g):
    """Fechas, nombre de red (DNS/mDNS) y etiquetas de la interfaz sobre los nodos del grafo."""
    devs = {r["key"]: r for r in q("SELECT key, first_seen, last_seen, hostname FROM devices")}
    labels = {r["id"]: r for r in q("SELECT id, name, type FROM labels")}
    for n in g["nodes"]:
        if n["type"] in HUB:
            continue
        d = devs.get(dkey(n))
        if d:
            n["first_seen"], n["last_seen"] = d["first_seen"], d["last_seen"]
            if d["hostname"]:
                n["hostname"] = d["hostname"]
                if n["status"] == "unknown":
                    n["label"] = d["hostname"]
        lb = labels.get(n["id"])
        if lb:  # la etiqueta de la interfaz gana sobre known.json
            n["label"] = lb["name"]
            n["type"] = lb["type"] or n["type"]
            if n["status"] == "unknown":
                n["status"] = "online"
    return g


def history_step(g, now=None, grace=None, seed_ok=True, failed=()):
    """Anota lo visto y devuelve los eventos [(kind, key, label, detail)]. Con la BD vacía siembra en silencio.
    failed: sitios cuyo escaneo falló ("*" = todos los remotos); sus equipos de LAN no se dan por desaparecidos."""
    now = int(now or time.time())
    grace = ALERT_GRACE if grace is None else grace
    if not _db["con"]:
        return []
    nodes = {dkey(n): n for n in g["nodes"] if n["type"] not in HUB}
    ev, seen = [], set()
    with _db["lock"]:
        con = _db["con"]
        rows = {r["key"]: r for r in con.execute("SELECT * FROM devices")}
        seed = not rows
        if seed and not seed_ok:
            return []
        for k, n in nodes.items():
            up = n["status"] != "offline"  # "unknown" viene del escaneo ARP: está en la red
            r = rows.get(k)
            info = (n.get("mac"), n.get("site"), n["label"], n.get("ip"), n.get("vendor"), n["type"])
            if not r:
                con.execute("INSERT INTO devices(key,mac,site,label,ip,vendor,kind,first_seen,last_seen,online,seen_count) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                            (k, info[0], info[1], info[2], info[3], info[4], info[5], now, now if up else None, int(up), int(up)))
                if up and not seed:
                    ev.append(("new", k, n["label"], n.get("ip") or ""))
            else:
                con.execute("UPDATE devices SET mac=?,site=?,label=?,ip=?,vendor=?,kind=? WHERE key=?", (*info, k))
                if up:
                    con.execute("UPDATE devices SET last_seen=?, online=1, seen_count=seen_count+1 WHERE key=?", (now, k))
                    if not r["online"]:
                        ev.append(("back" if r["last_seen"] else "new", k, n["label"], n.get("ip") or ""))
            if up:
                seen.add(k)
        for k, r in rows.items():  # no visto en este ciclo: desaparece al pasar la gracia
            site = k.split("|", 1)[1] if "|" in k else None
            if site is not None and (site in failed or ("*" in failed and site != SITE_NAME)):
                continue  # sin escaneo fiable de su sitio no se sabe si siguen ahí
            if k not in seen and r["online"] and now - (r["last_seen"] or now) > grace:
                con.execute("UPDATE devices SET online=0 WHERE key=?", (k,))
                ev.append(("gone", k, r["label"], r["ip"] or ""))
        con.executemany("INSERT INTO events(ts,kind,key,label,detail) VALUES(?,?,?,?,?)", [(now, *e) for e in ev])
        con.commit()
    return ev


def notify(ev):
    """Un POST de texto plano estilo ntfy por ciclo (máx. 10 líneas); un fallo se anota en warnings y no rompe el bucle."""
    if not ALERT_URL or not ev:
        return
    txt = {"new": "Nuevo equipo", "gone": "Desapareció", "back": "Volvió"}
    lines = [f"{txt[k]}: {label}" + (f" ({d})" if d else "") for k, _, label, d in ev]
    if len(lines) > 10:
        lines[10:] = [f"y {len(lines) - 10} más"]
    try:
        if urlsplit(ALERT_URL).scheme not in ("http", "https"):
            raise ValueError("ALERT_URL debe ser http(s)")
        rq = urllib.request.Request(ALERT_URL, data="\n".join(lines).encode(), method="POST",
                                    headers={"Title": "Estigia", "Tags": "satellite", "Content-Type": "text/plain; charset=utf-8"})
        urllib.request.urlopen(rq, timeout=8).close()
        _warn.pop("alert", None)
    except Exception as e:
        _warn["alert"] = f"alerta: {e}"


def history_loop():
    """Cada 60 s: construye el grafo, lo anota y avisa de los cambios."""
    while True:
        try:
            if not SCAN_NETS or _cache["v"]:  # sin primer escaneo todo saldría como nuevo
                failed = set()
                g, _ = make_graph(failed)
                notify(history_step(g, seed_ok=not failed, failed=failed))  # con un sitio caído no se siembra: faltarían equipos
        except Exception as e:  # tailscaled caído: se reintenta en el siguiente ciclo
            _warn["history"] = f"historial: {e}"
        else:
            _warn.pop("history", None)
        time.sleep(60)


def _dns_name(b, o):
    """Nombre DNS en b desde o (con punteros de compresión): (nombre, offset siguiente)."""
    parts, end, hops = [], None, 0
    while True:
        n = b[o]
        if n & 0xC0 == 0xC0:
            end = o + 2 if end is None else end
            o, hops = ((n & 0x3F) << 8) | b[o + 1], hops + 1
            if hops > 10:
                raise ValueError("bucle de punteros")
        elif n == 0:
            return ".".join(parts), end if end is not None else o + 1
        else:
            parts.append(b[o + 1:o + 1 + n].decode())
            o += 1 + n


def parse_ptr(b):
    """Primer registro PTR de una respuesta DNS/mDNS ('' si no hay o está mal formada)."""
    try:
        o = 12
        for _ in range(int.from_bytes(b[4:6], "big")):  # preguntas
            o = _dns_name(b, o)[1] + 4
        for _ in range(int.from_bytes(b[6:8], "big")):  # respuestas
            o = _dns_name(b, o)[1]
            typ, n = int.from_bytes(b[o:o + 2], "big"), int.from_bytes(b[o + 8:o + 10], "big")
            o += 10
            if typ == 12:
                return _dns_name(b, o)[0].removesuffix(".local")
            o += n
    except (IndexError, ValueError, UnicodeDecodeError):
        pass
    return ""


def mdns_ptr(ip, port=5353, timeout=1):
    """Pregunta PTR por unicast (bit QU) directo al equipo."""
    name = ".".join(reversed(ip.split("."))) + ".in-addr.arpa"
    qry = b"\0\0\0\0\0\1\0\0\0\0\0\0" + b"".join(bytes([len(p)]) + p.encode() for p in name.split(".")) + b"\0\0\x0c\x80\x01"
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sk:
        sk.settimeout(timeout)
        sk.sendto(qry, (ip, port))
        pkt, addr = sk.recvfrom(2048)
    return parse_ptr(pkt) if addr[0] == ip else ""


def resolve_name(ip, mdns_port=5353):
    """DNS inverso (2 s, en hilo propio: gethostbyaddr no tiene timeout) y, si falla, mDNS. '' si nada."""
    try:
        ip = str(ipaddress.IPv4Address(ip))
    except ValueError:
        return ""
    out = []

    def rdns():
        try:
            out.append(socket.gethostbyaddr(ip)[0])
        except OSError:
            pass
    t = threading.Thread(target=rdns, daemon=True)
    t.start()
    t.join(2)
    if out:
        return out[0].rstrip(".")
    try:
        return mdns_ptr(ip, mdns_port)
    except OSError:
        return ""


def enrich_step(now=None):
    """Resuelve el nombre de hasta 20 equipos de LAN de este sitio sin nombre; los fallidos se reintentan cada 6 h."""
    now = int(now or time.time())
    for r in q("SELECT key, ip FROM devices WHERE online=1 AND ip IS NOT NULL AND key LIKE '%|%' AND site=? AND (hostname IS NULL OR (hostname='' AND host_try<?)) LIMIT 20", (SITE_NAME, now - 6 * 3600)):
        q("UPDATE devices SET hostname=?, host_try=? WHERE key=?", (resolve_name(r["ip"]), now, r["key"]))


def enrich_loop():
    while True:
        try:
            enrich_step()
        except Exception as e:
            _warn["enrich"] = f"nombres: {e}"
        else:
            _warn.pop("enrich", None)
        time.sleep(60)


def docker_containers():
    c = _Unix(DOCKER_SOCK)
    c.request("GET", "/containers/json?all=1", headers={"Host": "docker"})
    r = c.getresponse()
    if r.status != 200:
        raise RuntimeError(f"HTTP {r.status}")
    return json.loads(r.read())


def add_docker(g, cs, host_ip):
    """Cada contenedor es un nodo vm bajo la subred del host (o el host si no tiene)."""
    host = next((n["id"] for n in g["nodes"] if n.get("ip") == host_ip), None)
    parent = next((n["id"] for n in g["nodes"] if host and n["type"] == "subred" and n["id"].startswith(host + ">")), host)
    for c in cs:
        name = (c.get("Names") or [c["Id"][:12]])[0].lstrip("/")
        g["nodes"].append({"id": "docker:" + name, "type": "vm", "label": name, "os": "docker", "status": "online" if c.get("State") == "running" else "offline"})
        if parent:
            g["links"].append({"source": parent, "target": "docker:" + name})
    return g


PORTS = {21: "ftp", 22: "ssh", 23: "telnet", 25: "smtp", 53: "dns", 80: "http", 81: "http-alt", 110: "pop3", 139: "netbios", 143: "imap",
         443: "https", 445: "smb", 631: "ipp", 1883: "mqtt", 3000: "http-dev", 3306: "mysql", 5000: "http-alt", 5432: "postgres",
         5900: "vnc", 8000: "http-alt", 8006: "proxmox", 8080: "http-proxy", 8123: "home-assistant", 8443: "https-alt", 9000: "http-alt"}
_ports_last = {}


def scan_ports(ip, ports=PORTS):
    def probe(p):
        try:
            socket.create_connection((ip, p), 0.4).close()
            return True
        except OSError:
            return False
    with concurrent.futures.ThreadPoolExecutor(25) as ex:
        res = list(ex.map(probe, ports))
    return [{"port": p, "name": ports[p]} for p, ok in zip(ports, res) if ok]


def csv_cell(v):
    """Neutraliza fórmulas de hoja de cálculo (=, +, -, @, tab, retorno)."""
    s = "" if v is None else str(v)
    return "'" + s if s[:1] in ("=", "+", "-", "@", "\t", "\r") else s


def export_csv(g):
    byid = {n["id"]: n for n in g["nodes"]}
    nets = {}
    for l in g["links"]:
        for a, b in ((l["source"], l["target"]), (l["target"], l["source"])):
            if byid.get(a, {}).get("type") == "subred":
                nets.setdefault(b, []).append(byid[a]["label"])
    day = lambda t: time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t)) if t else ""
    out = io.StringIO()
    w = csv.writer(out, lineterminator="\n")
    w.writerow(["id", "nombre", "tipo", "ip", "mac", "fabricante", "estado", "red", "primera vez", "última vez"])
    for n in g["nodes"]:
        if n["type"] not in HUB:
            w.writerow([csv_cell(v) for v in (n["id"], n["label"], n["type"], n.get("ip"), n.get("mac"), n.get("vendor"), n["status"],
                                              "; ".join(nets.get(n["id"], [])), day(n.get("first_seen")), day(n.get("last_seen")))])
    return out.getvalue()


def make_graph(failed=None):
    """Construye el grafo completo: (grafo, avisos). Si se pasa un set, recibe los sitios cuyo escaneo falló ("*" = agentes remotos)."""
    g = build(tailscale_status())
    ps, warn = peer_scans()
    scans = local_scan() + ps
    warn += [f"escaneo {sc['net']}: {sc['note']}" for sc in local_scan() if sc.get("note")]  # interfaz mal puesta en SCAN_NETS, sin arp-scan...
    if failed is not None:
        failed.update(sc.get("site", "") for sc in scans if sc.get("note") and not sc["devices"])
        if warn:
            failed.add("*")
    g = infer_by_wan(add_scans(g, scans))
    if PVE_URL and PVE_TOKEN:
        if _pve["err"]:
            warn.append(f"proxmox: {_pve['err']}")
        g = add_vms(g, _pve["vms"], urlsplit(PVE_URL).hostname)
    if DOCKER_SOCK:
        try:
            add_docker(g, docker_containers(), BIND_IP)
        except Exception as e:  # el socket de Docker es opcional: sin él se avisa y el mapa sigue
            warn.append(f"docker: {e}")
    apply_db(g)
    _last["g"] = g
    return g, warn


class H(BaseHTTPRequestHandler):
    timeout = 10  # un cliente que no termina no retiene el hilo

    def reply(self, code, body, ctype="application/json", headers=()):
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("X-Content-Type-Options", "nosniff")
        for k, v in headers:
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        u = urlsplit(self.path)
        path = u.path
        if path not in ("/api/topology", "/api/scan", "/api/events", "/api/ports", "/api/export"):
            return self.static(path)
        try:
            if path == "/api/scan":
                if not SCAN_NETS:
                    return self.send_error(404)
                body = local_scan()
            elif path == "/api/ports":
                return self.reply(*self.ports(parse_qs(u.query).get("ip", [""])[0]))
            elif path == "/api/export":
                fmt = parse_qs(u.query).get("format", ["json"])[0]
                if fmt not in ("json", "csv"):
                    return self.reply(400, {"error": "format=json|csv"})
                g = make_graph()[0]
                body = {"nodes": g["nodes"], "links": g["links"]} if fmt == "json" else export_csv(g).encode()
                return self.reply(200, body, "application/json" if fmt == "json" else "text/csv; charset=utf-8",
                                  [("Content-Disposition", f'attachment; filename="estigia.{fmt}"')])
            elif path == "/api/events":
                lim = parse_qs(u.query).get("limit", ["50"])[0]
                lim = min(int(lim), 500) if lim.isdigit() else 50
                body = [dict(r) for r in q("SELECT ts, kind, key, label, detail FROM events ORDER BY id DESC LIMIT ?", (lim,))]
            else:
                g, warn = make_graph()
                body = {**g, "warnings": warn + list(_warn.values()), "version": static_version(), "editable": bool(ADMIN_TOKEN and _db["con"])}
            self.reply(200, body)
        except Exception as e:  # sin socket, tailscaled caído o arp-scan sin permisos
            self.reply(502, {"error": str(e)})

    def ports(self, ip):
        """Solo IPs del mapa actual y una consulta cada 5 s por IP: Estigia no es un escáner de uso general."""
        try:
            ip = str(ipaddress.ip_address(ip))
        except ValueError:
            return 400, {"error": "ip no válida"}
        # solo la LAN de este servidor o la tailnet: el mismo rango puede existir en otra casa
        if not any(n.get("ip") == ip and n.get("site", SITE_NAME) == SITE_NAME for n in (_last["g"] or make_graph()[0])["nodes"]):
            return 404, {"error": "esa IP no está en el mapa"}
        if not _ports_lock.acquire(blocking=False):
            return 429, {"error": "ya hay un escaneo en marcha"}
        try:
            if time.monotonic() - _ports_last.get(ip, -99) < 5:
                return 429, {"error": "espera unos segundos"}
            _ports_last[ip] = time.monotonic()
            return 200, scan_ports(ip)
        finally:
            _ports_lock.release()

    def do_POST(self):
        if urlsplit(self.path).path != "/api/label":
            return self.reply(404, {"error": "no existe"})
        try:
            self.reply(*self.label())
        except Exception as e:
            self.reply(500, {"error": str(e)})

    def label(self):
        """POST /api/label {"id", "name", "type"?}: (código, cuerpo). Nombre vacío = quitar la etiqueta."""
        if not ADMIN_TOKEN:
            return 403, {"error": "edición desactivada"}
        origin = self.headers.get("Origin")
        if origin and urlsplit(origin).netloc != self.headers.get("Host"):  # CSRF
            return 403, {"error": "origen no permitido"}
        if (self.headers.get("Content-Type") or "").split(";")[0].strip().lower() != "application/json":
            return 415, {"error": "se esperaba application/json"}
        if not hmac.compare_digest((self.headers.get("X-Estigia-Token") or "").encode(), ADMIN_TOKEN.encode()):
            return 403, {"error": "token incorrecto"}
        n = self.headers.get("Content-Length", "")
        if not n.isdigit() or not 0 < int(n) <= 2048:
            return 413, {"error": "cuerpo de 1 a 2048 bytes"}
        try:
            d = json.loads(self.rfile.read(int(n)))
            lid, name, typ = d["id"], d.get("name", ""), d.get("type") or None
            assert isinstance(lid, str) and 0 < len(lid) <= 200 and isinstance(name, str) and (typ is None or typ in LABEL_TYPES)
        except (ValueError, KeyError, AssertionError, AttributeError, TypeError):
            return 400, {"error": "JSON no válido (id, name, type opcional)"}
        name = name.strip()
        if len(name) > 40 or not name.isprintable():
            return 400, {"error": "nombre de hasta 40 caracteres, sin control"}
        if not _db["con"]:
            return 503, {"error": "sin base de datos"}
        if not name:
            q("DELETE FROM labels WHERE id=?", (lid,))
        else:
            if not any(x["id"] == lid for x in (_last["g"] or make_graph()[0])["nodes"]):
                return 404, {"error": "equipo desconocido"}
            q("INSERT OR REPLACE INTO labels(id, name, type) VALUES(?,?,?)", (lid, name, typ))
        return 200, {"ok": True}

    def static(self, path):
        rel = "index.html" if path == "/" else path[len("/static/"):] if path.startswith("/static/") else None
        full = os.path.realpath(os.path.join(STATIC, rel)) if rel else None
        if not full or not full.startswith(STATIC + os.sep) or not os.path.isfile(full):  # evita ../
            return self.send_error(404)
        with open(full, "rb") as f:
            body = f.read()
        self.send_response(200)
        self.send_header("Content-Type", (mimetypes.guess_type(full)[0] or "application/octet-stream") + "; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(body)


if __name__ == "__main__":
    if SCAN_NETS:
        threading.Thread(target=scan_loop, daemon=True).start()
    if PVE_URL and PVE_TOKEN:
        threading.Thread(target=pve_loop, daemon=True).start()
    init_db()
    if _db["con"]:
        threading.Thread(target=history_loop, daemon=True).start()
        threading.Thread(target=enrich_loop, daemon=True).start()
    ThreadingHTTPServer((os.environ.get("BIND", "127.0.0.1"), int(os.environ.get("PORT", "8110"))), H).serve_forever()
