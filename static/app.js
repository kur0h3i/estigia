// Estigia: mapa de topología en SVG vanilla (sin librerías ni build).
"use strict";

const NS = "http://www.w3.org/2000/svg";
const REFRESH_MS = 30000;
const TYPES = { // etiqueta en la interfaz, por tipo
  tailnet: "Tailnet", router: "Subnet router", servidor: "Servidor", pc: "Equipo",
  movil: "Móvil", internet: "Internet", grupo: "Sin reconocer", subred: "Subred", vm: "Máquina virtual", lan: "Red local",
};
const CARD = 84;

const $ = (id) => document.getElementById(id);
const svg = $("map"), world = $("world"), gZones = $("zones"), gLinks = $("links"), gNodes = $("nodes");
const reduced = matchMedia("(prefers-reduced-motion: reduce)").matches;

let ver = null, body0 = null, unkTotal = 0, data = null, raw = "", lastOk = null, loading = false;
const pos = {};           // id -> {x, y} (posiciones actuales)
const moved = new Set();  // ids arrastrados a mano: el reordenado automático no los toca
let view = { x: 0, y: 0, k: 1 }, touched = false;
let selected = null, query = "";
const els = {};           // id -> <g> del nodo
const linkEls = [];

function el(tag, attrs = {}, parent) {
  const e = document.createElementNS(NS, tag);
  for (const k in attrs) e.setAttribute(k, attrs[k]);
  if (parent) parent.appendChild(e);
  return e;
}
const realId = (n) => (n.alias ? n.id.slice(0, n.id.lastIndexOf("@")) : n.id); // las copias de Zonas llevan @zona
const ago = (ts) => { const m = Math.max(0, Date.now() / 1000 - ts) / 60; return m < 1 ? "hace unos segundos" : m < 60 ? `hace ${Math.floor(m)} min` : m < 1440 ? `hace ${Math.floor(m / 60)} h` : `hace ${Math.floor(m / 1440)} d`; };
const typeName = (t) => TYPES[t] || t;
const stateName = (s) => ({ online: "En línea", unknown: "Sin reconocer" }[s] || "Sin conexión");

/* ---------- Tema ---------- */
const root = document.documentElement;
function setTheme(t) {
  root.dataset.theme = t;
  $("theme").setAttribute("aria-pressed", String(t === "light"));
  $("theme").setAttribute("aria-label", t === "light" ? "Cambiar a tema oscuro" : "Cambiar a tema claro");
  try { localStorage.setItem("estigia-theme", t); } catch (_) { /* modo privado */ }
}
let saved = null;
try { saved = localStorage.getItem("estigia-theme"); } catch (_) { /* nada */ }
setTheme(saved || (matchMedia("(prefers-color-scheme: light)").matches ? "light" : "dark"));
$("theme").onclick = () => setTheme(root.dataset.theme === "light" ? "dark" : "light");

/* ---------- Desplegable de lo gris: los "sin reconocer" sueltos de cada red van en un grupo ---------- */
let zonesData = [];
let mode = localStorage.getItem("estigia-layout") === "red" ? "red" : "zonas"; // organización del mapa
let fresh = false; // true = recolocar todo; false = respetar donde ya están los nodos
const expanded = new Set();
function group(body) {
  const nodes = [...body.nodes], links = [...body.links];
  const byId = Object.fromEntries(nodes.map((n) => [n.id, n]));
  const deg = {};
  for (const l of links) { deg[l.source] = (deg[l.source] || 0) + 1; deg[l.target] = (deg[l.target] || 0) + 1; }
  const bySub = {};
  for (const l of links) { // hoja gris unida solo a una subred; routers con pata a Internet (grado 2) quedan fuera
    const [s, m] = [byId[l.source], byId[l.target]];
    if (s && m && s.type === "subred" && m.status === "unknown" && deg[m.id] === 1) (bySub[s.id] ||= []).push(m.id);
  }
  unkTotal = nodes.filter((n) => n.status === "unknown").length;
  const hide = new Set(), out = { nodes: [], links: [] };
  for (const [sid, ids] of Object.entries(bySub)) {
    const gid = "grp:" + sid, open = expanded.has(gid);
    nodes.push({ id: gid, type: "grupo", grp: true, label: `${open ? "▾" : "▸"} ${ids.length} sin reconocer`, status: "unknown" });
    links.push({ source: sid, target: gid });
    for (const id of ids) {
      if (open) { const i = links.findIndex((l) => l.target === id); links[i] = { source: gid, target: id }; }
      else hide.add(id);
    }
  }
  out.nodes = nodes.filter((n) => !hide.has(n.id));
  out.links = links.filter((l) => !hide.has(l.source) && !hide.has(l.target));
  return { ...body, ...out };
}
function toggleGroup(id) {
  expanded.has(id) ? expanded.delete(id) : expanded.add(id);
  data = group(body0); moved.clear(); layout(); renderMeta(); render(); fit(false);
}

function layout() {
  if (!data.nodes.length) return;
  const auto = {};
  zonesData = [];
  data.orig ||= { nodes: data.nodes, links: data.links }; // Zonas duplica equipos multi-red; Red usa el original
  data.nodes = data.orig.nodes; data.links = data.orig.links;
  if (mode === "zonas") layoutZones(auto);
  else layoutForce(auto);
  for (const n of data.nodes) if (!moved.has(n.id) || !pos[n.id]) pos[n.id] = { ...auto[n.id] };
}

/* Zonas: cada red (subred) es un recuadro con su router, su Internet y sus equipos dentro. Un equipo que está en
   varias redes vive en una y se une a las otras con líneas que cruzan de recuadro a recuadro. La tailnet es otra zona. */
function layoutZones(auto) {
  const byId = Object.fromEntries(data.nodes.map((n) => [n.id, n]));
  const home = {};
  const tail = data.nodes.find((n) => n.type === "tailnet");
  const adj = {};
  for (const l of data.links) { // la tailnet no asigna casa: solo es una zona más
    if ((tail && (l.source === tail.id || l.target === tail.id)) || !byId[l.source] || !byId[l.target]) continue;
    (adj[l.source] ||= []).push(l.target); (adj[l.target] ||= []).push(l.source);
  }
  const subs = data.nodes.filter((n) => n.type === "subred");
  subs.forEach((s) => (home[s.id] = s.id));
  const q = subs.map((s) => s.id);
  while (q.length) { const id = q.shift(); for (const nb of adj[id] || []) if (!(nb in home)) { home[nb] = home[id]; q.push(nb); } }
  // Un equipo en varias redes se dibuja una vez en cada recuadro (copia "alias"), no una sola con líneas entre zonas.
  const zoneEnd = (id) => (byId[id].type === "subred" ? id : tail && id === tail.id ? "tailnet" : null);
  const extraN = [], extraL = [];
  data.links = data.links.map((l) => {
    for (const [a, b] of [[l.source, l.target], [l.target, l.source]]) {
      const z = zoneEnd(a);
      if (!z || !byId[b] || byId[b].type === "subred" || byId[b].type === "tailnet" || (home[b] || "tailnet") === z) continue;
      const cid = `${b}@${z}`;
      if (!byId[cid]) { const c = { ...byId[b], id: cid, alias: true }; byId[cid] = c; home[cid] = z; extraN.push(c); }
      return { ...l, source: a === l.source ? a : cid, target: a === l.source ? cid : a };
    }
    return l;
  });
  data.nodes = [...data.nodes, ...extraN];
  const zone = {}; // id de zona -> nodos
  for (const n of data.nodes) (zone[home[n.id] || "tailnet"] ||= []).push(n);
  const rank = (n) => (n.type === "subred" || n.type === "tailnet" ? 0 : n.type === "router" ? 1 : n.type === "internet" ? 2 : 3);
  const GX = 170, GY = 150, PAD = 44, HEAD = 56;
  const boxes = Object.entries(zone).map(([zid, ns]) => {
    ns.sort((a, b) => rank(a) - rank(b) || (a.label || "").localeCompare(b.label || ""));
    const head = ns[0], rest = ns.slice(1);
    const cols = rest.length <= 3 ? Math.max(1, rest.length) : rest.length <= 8 ? 4 : 5;
    const w = Math.max(cols, 1) * GX + PAD, rows = Math.ceil(rest.length / cols);
    const h = HEAD + GY * 0.95 + (rows - 1) * GY + 100;
    const host = zid.split(">")[0].split(":")[0];
    return { zid, head, rest, cols, w, h, title: zid === "tailnet" ? "Tailscale" : `${byId[zid].label} · ${host}` };
  }).sort((a, b) => b.w * b.h - a.w * a.h);
  const MAXW = Math.max(1500, svg.getBoundingClientRect().width * 1.4);
  const idx = Object.fromEntries(data.nodes.map((n, i) => [n.id, i]));
  const E = data.links.filter((l) => l.source in idx && l.target in idx).map((l) => [idx[l.source], idx[l.target]]);
  const placeAll = (order) => { // coloca los recuadros en filas según el orden dado
    const A = {}, Z = []; let x = 0, y = 0, rowH = 0;
    for (const b of order) {
      if (x > 0 && x + b.w > MAXW) { x = 0; y += rowH + 70; rowH = 0; }
      const cx = x + b.w / 2; b.cx = cx; b.y0 = y;
      A[b.head.id] = { x: cx, y: y + HEAD };
      b.rest.forEach((n, i) => {
        const line = Math.floor(i / b.cols), cnt = Math.min(b.cols, b.rest.length - line * b.cols);
        A[n.id] = { x: cx + ((i % b.cols) - (cnt - 1) / 2) * GX, y: y + HEAD + GY * 0.95 + line * GY };
      });
      Z.push({ x, y: y - 20, w: b.w, h: b.h, title: b.title });
      x += b.w + 70; rowH = Math.max(rowH, b.h);
    }
    return { A, Z };
  };
  const perms = (arr) => (arr.length <= 1 ? [arr] : arr.flatMap((v, i) => perms([...arr.slice(0, i), ...arr.slice(i + 1)]).map((p) => [v, ...p])));
  const orders = boxes.length <= 6 ? perms(boxes) : [boxes]; // hasta 720 ordenes; con más zonas, el orden por tamaño
  let best = null, bs = Infinity, bestOrder = boxes;
  for (const o of orders) {
    const r = placeAll(o), P = data.nodes.map((n) => r.A[n.id]);
    const s = cross(P, E) * 1e6 + through(P, E) * 4e5 + E.reduce((t, [i, j]) => t + Math.hypot(P[i].x - P[j].x, P[i].y - P[j].y), 0);
    if (s < bs) { bs = s; best = r; bestOrder = o; }
  }
  // Dentro de cada recuadro: recocido simulado sobre los huecos de la cuadrícula (intercambia equipos o los mueve a un hueco
  // libre). Acepta a veces pasos peores al principio para no quedarse en un mínimo malo; es determinista.
  placeAll(bestOrder); // refresca el centro de cada recuadro para el orden elegido
  const ids = data.nodes.map((n) => n.id), zoneOf = {}, slots = {}, occ = {}, slotOf = {};
  for (const b of boxes) {
    const n = b.rest.length, total = b.cols * Math.ceil(n / b.cols);
    slots[b.zid] = Array.from({ length: total }, (_, k) => ({ x: b.cx + ((k % b.cols) - (b.cols - 1) / 2) * GX, y: b.y0 + HEAD + GY * 0.95 + Math.floor(k / b.cols) * GY }));
    occ[b.zid] = Array.from({ length: total }, (_, k) => (k < n ? b.rest[k].id : null));
    b.rest.forEach((nd, k) => { zoneOf[nd.id] = b.zid; slotOf[nd.id] = k; best.A[nd.id] = slots[b.zid][k]; });
  }
  const cand = ids.filter((id) => zoneOf[id]);
  const sc = () => { const P = ids.map((id) => best.A[id]); return cross(P, E) * 1e6 + through(P, E) * 4e5 + E.reduce((t, [i, j]) => t + Math.hypot(P[i].x - P[j].x, P[i].y - P[j].y), 0); };
  let cur = sc(), r = 12345, top = cur, topA = { ...best.A };
  const R = () => (r = (Math.imul(r, 1664525) + 1013904223) >>> 0) / 4294967296; // determinista: no baila entre refrescos
  const STEPS = 5000;
  for (let t = 0; t < STEPS && top >= 4e5; t++) {
    const u = cand[Math.floor(R() * cand.length)], z = zoneOf[u], sl = slots[z], k = Math.floor(R() * sl.length), ku = slotOf[u];
    if (k === ku) continue;
    const v = occ[z][k]; // ocupante del hueco destino (o libre)
    const apply = () => { occ[z][ku] = v; occ[z][k] = u; slotOf[u] = k; best.A[u] = sl[k]; if (v) { slotOf[v] = ku; best.A[v] = sl[ku]; } };
    const undo = () => { occ[z][k] = v; occ[z][ku] = u; slotOf[u] = ku; best.A[u] = sl[ku]; if (v) { slotOf[v] = k; best.A[v] = sl[k]; } };
    apply();
    const s = sc(), T = 3e5 * Math.pow(0.0005, t / STEPS); // temperatura de 3e5 a 150
    if (s < cur || R() < Math.exp((cur - s) / T)) { cur = s; if (s < top) { top = s; topA = { ...best.A }; } } else undo();
  }
  best.A = topA;
  Object.assign(auto, best.A);
  zonesData.push(...best.Z);
}

/* Red: las redes (tailnet, subredes, Internet) son nodos como cualquier otro y los equipos se sitúan entre
   las redes a las que pertenecen. Sin arriba ni abajo: simulación de muelles y repulsión, determinista. */
function cross(pts, links) { // cuántas líneas se cruzan entre sí (sin contar las que comparten nodo)
  const ccw = (p, q, r) => (q.x - p.x) * (r.y - p.y) - (q.y - p.y) * (r.x - p.x);
  let c = 0;
  for (let i = 0; i < links.length; i++) for (let j = i + 1; j < links.length; j++) {
    const [a, b] = links[i], [d, e] = links[j];
    if (a === d || a === e || b === d || b === e) continue;
    if (ccw(pts[a], pts[b], pts[d]) * ccw(pts[a], pts[b], pts[e]) < 0 && ccw(pts[d], pts[e], pts[a]) * ccw(pts[d], pts[e], pts[b]) < 0) c++;
  }
  return c;
}

function through(pts, links) { // líneas que atraviesan la tarjeta de un nodo que no es ninguno de sus extremos
  let c = 0;
  for (const [i, j] of links) {
    const p = pts[i], q = pts[j], dx = q.x - p.x, dy = q.y - p.y, L2 = dx * dx + dy * dy || 1;
    pts.forEach((r, k) => {
      if (k === i || k === j) return;
      const t = Math.max(0, Math.min(1, ((r.x - p.x) * dx + (r.y - p.y) * dy) / L2));
      if (Math.hypot(p.x + t * dx - r.x, p.y + t * dy - r.y) < 52) c++;
    });
  }
  return c;
}

function layoutForce(auto) {
  const ns = data.nodes, idx = Object.fromEntries(ns.map((n, i) => [n.id, i]));
  const rnd = (i) => { let t = (i + 1) * 0x6D2B79F5; t = Math.imul(t ^ (t >>> 15), t | 1); t ^= t + Math.imul(t ^ (t >>> 7), t | 61); return ((t ^ (t >>> 14)) >>> 0) / 4294967296; };
  const E = data.links.filter((l) => l.source in idx && l.target in idx).map((l) => [idx[l.source], idx[l.target]]);
  const hub = (i) => ["tailnet", "subred", "internet", "grupo"].includes(ns[i].type);
  const pinned = ns.map((n) => !fresh && pos[n.id]);
  const run = (seed) => {
    const P = ns.map((n, i) => {
      const q = pinned[i];
      if (q) return { x: q.x, y: q.y, pin: true }; // lo ya colocado no se mueve al llegar datos nuevos
      const a = rnd(i + seed * 1009) * 6.2832, r = 120 + rnd(i + 77 + seed * 1009) * 260;
      return { x: Math.cos(a) * r, y: Math.sin(a) * r, pin: false };
    });
    const STEPS = 400;
    for (let it = 0; it < STEPS; it++) {
      const temp = 1 - it / STEPS, F = P.map(() => [0, 0]);
      for (let i = 0; i < P.length; i++) for (let j = i + 1; j < P.length; j++) {
        let dx = P[i].x - P[j].x, dy = P[i].y - P[j].y, d = Math.hypot(dx, dy);
        if (d < 1) { dx = rnd(i * 31 + j) - .5; dy = rnd(j * 17 + i) - .5; d = 1; }
        const f = 1500 / d; // repulsión
        F[i][0] += (dx / d) * f; F[i][1] += (dy / d) * f; F[j][0] -= (dx / d) * f; F[j][1] -= (dy / d) * f;
      }
      for (const [i, j] of E) {
        const dx = P[j].x - P[i].x, dy = P[j].y - P[i].y, d = Math.max(Math.hypot(dx, dy), 1);
        // la tailnet es solo otra red y no el centro: sus enlaces son flojos para que cada red forme su grupo
        const ts = ns[i].type === "tailnet" || ns[j].type === "tailnet";
        const rest = ts ? 330 : hub(i) || hub(j) ? 170 : 140, f = (ts ? 0.015 : 0.1) * (d - rest); // muelle
        F[i][0] += (dx / d) * f; F[i][1] += (dy / d) * f; F[j][0] -= (dx / d) * f; F[j][1] -= (dy / d) * f;
      }
      P.forEach((p, i) => {
        if (p.pin) return;
        F[i][0] -= p.x * 0.02; F[i][1] -= p.y * 0.02; // gravedad suave al centro
        const m = Math.hypot(F[i][0], F[i][1]) || 1, s = Math.min(m, 40) * (0.15 + 0.85 * temp) / m;
        p.x += F[i][0] * s; p.y += F[i][1] * s;
      });
    }
    for (let pass = 0; pass < 40; pass++) { // que no se pisen las tarjetas ni los nombres
      let any = false;
      for (let i = 0; i < P.length; i++) for (let j = i + 1; j < P.length; j++) {
        const dx = P[j].x - P[i].x, dy = P[j].y - P[i].y, ox = 160 - Math.abs(dx), oy = 112 - Math.abs(dy);
        if (ox <= 0 || oy <= 0) continue;
        any = true;
        const ai = P[i].pin ? 0 : P[j].pin ? 1 : .5, aj = 1 - ai - (P[i].pin && P[j].pin ? 1 : 0);
        if (ox < oy) { const s = Math.sign(dx || 1) * ox; P[i].x -= s * ai; P[j].x += s * aj; }
        else { const s = Math.sign(dy || 1) * oy; P[i].y -= s * ai; P[j].y += s * aj; }
      }
      if (!any) break;
    }
    return P;
  };
  // varias salidas distintas y nos quedamos con la que menos líneas cruza (a igualdad, la de enlaces más cortos)
  const score = (P) => cross(P, E) * 1e6 + through(P, E) * 4e5 + E.reduce((s, [i, j]) => s + Math.hypot(P[i].x - P[j].x, P[i].y - P[j].y), 0);
  let best = null, bs = Infinity;
  for (let seed = 0; seed < (pinned.some(Boolean) ? 1 : 80); seed++) {
    const P = run(seed), s = score(P);
    if (s < bs) { bs = s; best = P; }
    if (bs < 4e5) break; // ya sin cruces ni líneas por encima de nodos
  }
  ns.forEach((n, i) => (auto[n.id] = { x: best[i].x, y: best[i].y }));
}

/* ---------- Dibujo ---------- */
function render() {
  const focusId = document.activeElement && document.activeElement.dataset ? document.activeElement.dataset.id : null;
  gLinks.replaceChildren(); gNodes.replaceChildren(); gZones.replaceChildren();
  for (const z of zonesData) {
    el("rect", { class: "zone", x: z.x, y: z.y, width: z.w, height: z.h, rx: 18 }, gZones);
    el("text", { class: "zone-title", x: z.x + 16, y: z.y + 24 }, gZones).textContent = z.title;
  }
  for (const k in els) delete els[k];
  linkEls.length = 0;
  const byId = Object.fromEntries(data.nodes.map((n) => [n.id, n]));
  for (const l of data.links) {
    if (!byId[l.source] || !byId[l.target]) continue;
    const off = byId[l.target].status === "offline";
    const line = el("line", { class: "link" + (off ? " off" : "") }, gLinks);
    linkEls.push({ line, l });
  }
  for (const n of data.nodes) {
    const g = el("g", { class: `node ${n.status}`, tabindex: 0, role: "button", "data-id": n.id,
      "aria-label": [n.label, typeName(n.type), stateName(n.status), n.ip].filter(Boolean).join(", ") }, gNodes);
    el("rect", { class: "ring", x: -CARD / 2 - 5, y: -CARD / 2 - 5, width: CARD + 10, height: CARD + 10, rx: 16 }, g);
    el("rect", { class: "card", x: -CARD / 2, y: -CARD / 2, width: CARD, height: CARD, rx: 12 }, g);
    const ico = el("svg", { class: "ico", x: -22, y: -22, width: 44, height: 44, viewBox: "0 0 48 48", "aria-hidden": "true" }, g);
    el("use", { href: "#i-" + (TYPES[n.type] ? n.type : "servidor") }, ico);
    el("circle", { class: "badge", cx: CARD / 2 - 6, cy: -CARD / 2 + 6, r: 7 }, g);
    const t = el("text", { class: "name", y: CARD / 2 + 18 }, g); const lim = n.type === "lan" ? 16 : n.type === "router" ? 20 : 26; // los nombres de fabricante son los largos
    t.textContent = n.label.length > lim ? n.label.slice(0, lim - 1) + "…" : n.label; // el nombre completo va en el panel y el aria-label
    el("title", {}, g).textContent = n.label;
    const sub = n.ip || (n.type === "subred" ? "" : typeName(n.type));
    if (sub) { const m = el("text", { class: "meta", y: CARD / 2 + 34 }, g); m.textContent = sub; }
    bindNode(g, n);
    els[n.id] = g;
  }
  place(); applyFilter(); markSelected();
  if (focusId && els[focusId]) els[focusId].focus({ preventScroll: true });
}

function place() {
  for (const id in els) els[id].setAttribute("transform", `translate(${pos[id].x} ${pos[id].y})`);
  for (const { line, l } of linkEls) {
    line.setAttribute("x1", pos[l.source].x); line.setAttribute("y1", pos[l.source].y);
    line.setAttribute("x2", pos[l.target].x); line.setAttribute("y2", pos[l.target].y);
  }
}

function applyTransform(animate) {
  world.style.transition = animate && !reduced ? "transform .28s cubic-bezier(.23,1,.32,1)" : "none";
  world.style.transform = `translate(${view.x}px, ${view.y}px) scale(${view.k})`;
}

function bounds() {
  const xs = data.nodes.map((n) => pos[n.id].x), ys = data.nodes.map((n) => pos[n.id].y);
  let x0 = Math.min(...xs) - 70, x1 = Math.max(...xs) + 70, y0 = Math.min(...ys) - 60, y1 = Math.max(...ys) + 90;
  for (const z of zonesData) { x0 = Math.min(x0, z.x - 10); x1 = Math.max(x1, z.x + z.w + 10); y0 = Math.min(y0, z.y - 10); y1 = Math.max(y1, z.y + z.h + 10); }
  return [x0, x1, y0, y1];
}

function fit(animate = true) {
  if (!data || !data.nodes.length) return;
  const [x0, x1, y0, y1] = bounds();
  const r = svg.getBoundingClientRect(), mob = r.width < 700; // márgenes para zoom, leyenda y hoja inferior
  const pl = mob ? 16 : 88, pr = mob ? 16 : 200, pt = 24, pb = mob ? 84 : 40;
  const aw = r.width - pl - pr, ah = r.height - pt - pb;
  const k = Math.max(0.25, Math.min(1.25, aw / (x1 - x0), ah / (y1 - y0)));
  view = { k, x: pl + aw / 2 - ((x0 + x1) / 2) * k, y: pt + ah / 2 - ((y0 + y1) / 2) * k };
  touched = false; applyTransform(animate);
}

function zoomAt(f, cx, cy, animate) {
  const k = Math.max(0.25, Math.min(2.5, view.k * f));
  const real = k / view.k;
  view = { k, x: cx - (cx - view.x) * real, y: cy - (cy - view.y) * real };
  touched = true; applyTransform(animate);
}
const center = () => { const r = svg.getBoundingClientRect(); return [r.width / 2, r.height / 2]; };
$("zin").onclick = () => zoomAt(1.3, ...center(), true);
$("zout").onclick = () => zoomAt(1 / 1.3, ...center(), true);
$("fit").onclick = () => fit(true);
const relayout = () => { moved.clear(); fresh = true; if (data) { layout(); render(); fit(true); } fresh = false; }; // render: los recuadros de Zonas se dibujan ahí
$("relayout").onclick = relayout;
const MODES = { zonas: "Zonas", red: "Red" };
const NEXT = { zonas: "red", red: "zonas" };
function paintMode() { $("organize-mode").textContent = MODES[mode]; $("organize").setAttribute("aria-label", "Organizar el mapa, ahora en " + MODES[mode]); $("organize").title = "Organizar el mapa: " + MODES[mode] + " (pulsa para cambiar)"; }
$("organize").onclick = () => { // alterna la organización y recoloca todo
  mode = NEXT[mode]; localStorage.setItem("estigia-layout", mode); paintMode(); relayout();
};
paintMode();

function focusOn(id) { // centra el nodo sin cambiar el zoom
  const r = svg.getBoundingClientRect(), p = pos[id];
  view.x = r.width / 2 - p.x * view.k; view.y = r.height / 2 - p.y * view.k;
  touched = true; applyTransform(true);
}

/* ---------- Interacción: arrastrar nodos, pan, zoom, pinch ---------- */
const ptrs = new Map();
let drag = null, pan = null, pinch = null;
const local = (e) => { const r = svg.getBoundingClientRect(); return [e.clientX - r.left, e.clientY - r.top]; };

function bindNode(g, n) {
  g.addEventListener("pointerdown", (e) => {
    if (e.button > 0 || ptrs.size) return;
    e.stopPropagation();
    g.setPointerCapture(e.pointerId); ptrs.set(e.pointerId, local(e));
    drag = { id: n.id, sx: e.clientX, sy: e.clientY, ox: pos[n.id].x, oy: pos[n.id].y, moved: false, g };
  });
  g.addEventListener("keydown", (e) => {
    if (e.key === "Enter" || e.key === " ") { e.preventDefault(); select(n.id, true); }
    const d = { ArrowLeft: [-1, 0], ArrowRight: [1, 0], ArrowUp: [0, -1], ArrowDown: [0, 1] }[e.key];
    if (d) { // alternativa por teclado al arrastre
      e.preventDefault(); const s = e.shiftKey ? 64 : 16;
      pos[n.id].x += d[0] * s; pos[n.id].y += d[1] * s; moved.add(n.id); place();
    }
  });
}

svg.addEventListener("pointerdown", (e) => {
  if (e.button > 0) return;
  svg.setPointerCapture(e.pointerId); ptrs.set(e.pointerId, local(e));
  if (ptrs.size === 2) {
    const [a, b] = [...ptrs.values()];
    pinch = { d: Math.hypot(a[0] - b[0], a[1] - b[1]), cx: (a[0] + b[0]) / 2, cy: (a[1] + b[1]) / 2 };
    pan = null; svg.classList.remove("panning");
  } else if (!drag) {
    pan = { sx: e.clientX, sy: e.clientY, vx: view.x, vy: view.y, moved: false };
    svg.classList.add("panning");
  }
});
svg.addEventListener("pointermove", (e) => {
  if (!ptrs.has(e.pointerId)) return;
  ptrs.set(e.pointerId, local(e));
  if (pinch && ptrs.size === 2) {
    const [a, b] = [...ptrs.values()], d = Math.hypot(a[0] - b[0], a[1] - b[1]);
    zoomAt(d / pinch.d, (a[0] + b[0]) / 2, (a[1] + b[1]) / 2, false); pinch.d = d;
  } else if (drag) {
    const dx = e.clientX - drag.sx, dy = e.clientY - drag.sy;
    if (!drag.moved && Math.hypot(dx, dy) < 5) return;
    if (!drag.moved) { drag.moved = true; drag.g.classList.add("dragging"); }
    pos[drag.id] = { x: drag.ox + dx / view.k, y: drag.oy + dy / view.k }; moved.add(drag.id); place();
  } else if (pan) {
    const dx = e.clientX - pan.sx, dy = e.clientY - pan.sy;
    if (Math.hypot(dx, dy) > 3) pan.moved = true;
    view.x = pan.vx + dx; view.y = pan.vy + dy; touched = true; applyTransform(false);
  }
});
function endPtr(e) {
  if (!ptrs.delete(e.pointerId)) return;
  if (ptrs.size < 2) pinch = null;
  if (drag) {
    drag.g.classList.remove("dragging");
    if (!drag.moved && e.type === "pointerup") select(drag.id, false);
    drag = null;
  } else if (pan) {
    if (!pan.moved && e.type === "pointerup" && selected) select(null); // clic en el fondo cierra el detalle
    pan = null; svg.classList.remove("panning");
  }
}
svg.addEventListener("pointerup", endPtr);
svg.addEventListener("pointercancel", endPtr);
svg.addEventListener("wheel", (e) => {
  e.preventDefault(); const [x, y] = local(e);
  zoomAt(Math.exp(-e.deltaY * (e.ctrlKey ? 0.01 : 0.0015)), x, y, false);
}, { passive: false });

/* ---------- Selección y detalle ---------- */
function markSelected() {
  for (const id in els) els[id].classList.toggle("selected", id === selected);
  linkEls.forEach(({ line, l }) => line.classList.toggle("hot", !!selected && (l.source === selected || l.target === selected)));
}
function select(id, fromKey) {
  const g0 = id && data.nodes.find((x) => x.id === id);
  if (g0 && g0.grp) { toggleGroup(id); return; }
  selected = id; markSelected();
  const panel = $("panel");
  if (id) showEvents(false);
  $("stage").classList.toggle("has-panel", !!id);
  if (!id) { panel.classList.add("hidden"); return; }
  const n = data.nodes.find((x) => x.id === id);
  $("p-title").textContent = n.label;
  $("p-use").setAttribute("href", "#i-" + (TYPES[n.type] ? n.type : "servidor"));
  const chip = $("p-state");
  chip.className = "chip " + n.status;
  chip.replaceChildren(Object.assign(document.createElement("span"), { className: "dot " + ({ online: "on", unknown: "unk" }[n.status] || "off") }), stateName(n.status));
  const rows = [["Tipo", typeName(n.type)], ["Estado", stateName(n.status)]];
  if (n.ip) rows.push(["IP", n.ip, true]);
  if (n.mac) rows.push(["MAC", n.mac, true]);
  if (n.vendor) rows.push(["Fabricante", n.vendor]);
  if (n.os) rows.push(["SO", n.os]);
  if (n.hostname) rows.push(["Nombre en red", n.vendor ? `${n.hostname} · ${n.vendor}` : n.hostname]);
  if (n.first_seen) rows.push(["Visto por primera vez", ago(n.first_seen)]);
  if (n.last_seen) rows.push(["Última vez visto", n.status === "offline" ? ago(n.last_seen) : "ahora"]); // last_seen no entra en la firma de recarga: si está en línea, es de hace <2 min
  const peers = data.links.filter((l) => l.source === id || l.target === id).map((l) => (l.source === id ? l.target : l.source));
  const dl = $("p-list"); dl.replaceChildren();
  for (const [k, v, copy] of rows) {
    const dt = document.createElement("dt"), dd = document.createElement("dd");
    dt.textContent = k;
    if (copy) {
      const b = document.createElement("button"); b.type = "button"; b.textContent = v;
      b.setAttribute("aria-label", `Copiar ${k} ${v}`); b.title = "Copiar";
      b.onclick = async () => {
        try { await navigator.clipboard.writeText(v); b.textContent = "Copiada"; } catch (_) { b.textContent = "No se pudo copiar"; }
        setTimeout(() => (b.textContent = v), 1400);
      };
      dd.appendChild(b);
    } else dd.textContent = v;
    dl.append(dt, dd);
  }
  if (peers.length) {
    const dt = document.createElement("dt"), dd = document.createElement("dd");
    dt.textContent = "Enlaces";
    peers.forEach((p, i) => {
      const t = data.nodes.find((x) => x.id === p); if (!t) return;
      const b = document.createElement("button"); b.type = "button"; b.textContent = t.label;
      b.onclick = () => { select(p, true); focusOn(p); };
      if (i) dd.append(", ");
      dd.appendChild(b);
    });
    dl.append(dt, dd);
  }
  buildExtra(n);
  panel.classList.remove("hidden");
  if (fromKey) panel.focus({ preventScroll: true });
}
/* ---------- Editar nombre y puertos (panel) ---------- */
const mkEl = (tag, props = {}, ...kids) => { const e = Object.assign(document.createElement(tag), props); e.append(...kids); return e; };
async function saveLabel(id, name, type, msg) {
  for (let i = 0; i < 2; i++) { // un 403 borra el token guardado y lo vuelve a pedir una vez
    let t = sessionStorage.getItem("estigia-token") || prompt("Token de administración");
    if (!t) return;
    sessionStorage.setItem("estigia-token", t);
    const r = await fetch("/api/label", { method: "POST", headers: { "Content-Type": "application/json", "X-Estigia-Token": t }, body: JSON.stringify({ id, name, type: type || undefined }) });
    if (r.status === 403) { sessionStorage.removeItem("estigia-token"); continue; }
    if (!r.ok) { msg.textContent = ((await r.json().catch(() => ({}))).error) || `Error ${r.status}`; return; }
    msg.textContent = "Guardado."; raw = ""; load(true); return;
  }
  msg.textContent = "Token incorrecto.";
}
function portsUi(ip) {
  const out = mkEl("p", { className: "msg", role: "status" });
  const b = mkEl("button", { className: "btn", type: "button", textContent: "Escanear puertos" });
  b.onclick = async () => {
    b.disabled = true; out.textContent = "Escaneando…";
    try {
      const r = await fetch("/api/ports?ip=" + encodeURIComponent(ip), { cache: "no-store" });
      const d = await r.json();
      out.textContent = !r.ok ? d.error || `Error ${r.status}` : d.length ? d.map((p) => `${p.port}/${p.name}`).join(", ") : "Ningún puerto común abierto.";
    } catch (_) { out.textContent = "No se pudo escanear."; }
    setTimeout(() => (b.disabled = false), 5000); // el servidor admite una consulta cada 5 s
  };
  return mkEl("div", { className: "row" }, b, out);
}
function buildExtra(n) {
  const box = $("p-extra"); box.replaceChildren();
  if (!data || ["tailnet", "subred", "internet"].includes(n.type)) return;
  if (n.ip) box.append(portsUi(n.ip));
  if (!data.editable) return;
  const id = realId(n), msg = mkEl("p", { className: "msg", role: "status" });
  const inp = mkEl("input", { id: "f-name", type: "text", maxLength: 40, value: n.label, autocomplete: "off" });
  const sel = mkEl("select", { id: "f-type" }, mkEl("option", { value: "", textContent: "(sin cambiar)" }),
    ...["pc", "servidor", "movil", "lan", "router", "vm"].map((t) => mkEl("option", { value: t, textContent: typeName(t), selected: t === n.type })));
  const save = mkEl("button", { className: "btn primary", type: "button", textContent: "Guardar" });
  const del = mkEl("button", { className: "btn", type: "button", textContent: "Quitar nombre" });
  save.onclick = () => saveLabel(id, inp.value, sel.value, msg);
  del.onclick = () => saveLabel(id, "", "", msg);
  box.append(mkEl("label", { htmlFor: "f-name" }, "Nombre", inp), mkEl("label", { htmlFor: "f-type" }, "Tipo", sel), mkEl("div", { className: "row" }, save, del), msg);
}

/* ---------- Exportar ---------- */
function exportSvg() { // el mapa actual como SVG autónomo: estilos y símbolos van dentro
  if (!data) return;
  const [x0, x1, y0, y1] = bounds(), cs = getComputedStyle(root);
  const vars = ["--bg", "--surface", "--line", "--fg", "--muted", "--faint", "--ok", "--off", "--accent", "--accent-soft", "--link", "--link-on", "--sans", "--mono"];
  const css = `:root{${vars.map((v) => `${v}:${cs.getPropertyValue(v)}`).join(";")}}` +
    [...document.styleSheets[0].cssRules].filter((r) => r instanceof CSSStyleRule && /^\.(node|link|zone|ring)/.test(r.selectorText) && !r.selectorText.includes(":")).map((r) => r.cssText).join("");
  const c = svg.cloneNode(true);
  c.removeAttribute("class"); c.removeAttribute("style"); c.removeAttribute("tabindex");
  c.setAttribute("xmlns", NS); c.setAttribute("viewBox", `${x0} ${y0} ${x1 - x0} ${y1 - y0}`);
  c.setAttribute("width", x1 - x0); c.setAttribute("height", y1 - y0);
  c.querySelector(".bg").remove(); c.querySelector("#world").removeAttribute("style");
  c.insertAdjacentHTML("afterbegin", `<style>${css}</style><rect x="${x0}" y="${y0}" width="${x1 - x0}" height="${y1 - y0}" fill="${cs.getPropertyValue("--bg")}"/>` + document.querySelector("body > svg").innerHTML);
  const url = URL.createObjectURL(new Blob([new XMLSerializer().serializeToString(c)], { type: "image/svg+xml" }));
  const a = Object.assign(document.createElement("a"), { href: url, download: "estigia.svg" });
  a.click(); URL.revokeObjectURL(url);
}
$("exp-svg").onclick = exportSvg;
$("export").querySelector(".items").addEventListener("click", () => setTimeout(() => ($("export").open = false)));

/* ---------- Actividad ---------- */
const EV = { new: "Nuevo", gone: "Desaparecido", back: "Volvió" };
async function showEvents(open) {
  $("events").classList.toggle("hidden", !open); $("activity").setAttribute("aria-expanded", String(open));
  $("stage").classList.toggle("has-panel", open || !!selected);
  if (!open) return;
  if (selected) select(null);
  $("stage").classList.add("has-panel"); // select(null) acaba de quitarla
  const ul = $("ev-list"); ul.replaceChildren();
  const li = (t, c) => Object.assign(document.createElement("li"), { className: c || "ev-empty", textContent: t });
  try {
    const r = await fetch("/api/events?limit=50", { cache: "no-store" });
    if (!r.ok) throw new Error(r.status);
    const list = await r.json();
    if (!list.length) ul.append(li("Sin actividad todavía."));
    for (const e of list) {
      const x = document.createElement("li");
      const k = Object.assign(document.createElement("span"), { className: "k " + e.kind, textContent: EV[e.kind] || e.kind });
      const w = Object.assign(document.createElement("span"), { className: "w", textContent: new Date(e.ts * 1000).toLocaleString("es-ES") + " · " + ago(e.ts) });
      x.append(k, document.createTextNode(e.label + (e.detail ? ` (${e.detail})` : "")), w); ul.append(x);
    }
  } catch (_) { ul.append(li("No se pudo leer la actividad.")); }
  $("events").focus({ preventScroll: true });
}
$("activity").onclick = () => showEvents($("events").classList.contains("hidden"));
$("ev-close").onclick = () => { showEvents(false); $("activity").focus(); };
$("p-close").onclick = () => { const id = selected; select(null); if (id && els[id]) els[id].focus(); };
document.addEventListener("keydown", (e) => {
  const menu = $("export");
  if (e.key === "Escape" && menu.open) { menu.open = false; menu.querySelector("summary").focus(); }
  else if (e.key === "Escape" && !$("events").classList.contains("hidden")) $("ev-close").click();
  else if (e.key === "Escape" && selected) { $("p-close").click(); }
  if (e.key === "/" && !/INPUT|TEXTAREA/.test(document.activeElement.tagName)) { e.preventDefault(); $("q").focus(); }
});

/* ---------- Búsqueda ---------- */
function matches(n) {
  return [n.label, n.ip, n.os, typeName(n.type), stateName(n.status)].some((v) => v && v.toLowerCase().includes(query));
}
function applyFilter() {
  const on = query.length > 0;
  let hits = 0;
  for (const n of data.nodes) {
    const m = !on || matches(n); if (on && m) hits++;
    els[n.id].classList.toggle("dim", !m);
    els[n.id].classList.toggle("match", on && m);
  }
  linkEls.forEach(({ line, l }) => {
    const a = data.nodes.find((n) => n.id === l.source), b = data.nodes.find((n) => n.id === l.target);
    line.classList.toggle("dim", on && !(matches(a) && matches(b)));
  });
  $("nomatch").classList.toggle("hidden", !(on && hits === 0));
}
$("q").addEventListener("input", (e) => { query = e.target.value.trim().toLowerCase(); if (data) applyFilter(); });
$("q").addEventListener("keydown", (e) => {
  if (e.key === "Escape") { e.target.value = ""; query = ""; if (data) applyFilter(); }
  if (e.key === "Enter" && query && data) {
    const n = data.nodes.find(matches); if (n) { select(n.id, false); focusOn(n.id); }
  }
});

/* ---------- Leyenda y resumen ---------- */
function renderMeta() {
  const types = [...new Set(data.nodes.map((n) => n.type))];
  const ul = $("legend-types"); ul.replaceChildren();
  for (const t of types) {
    const li = document.createElement("li");
    const s = el("svg", { viewBox: "0 0 48 48", "aria-hidden": "true" }); el("use", { href: "#i-" + (TYPES[t] ? t : "servidor") }, s);
    li.append(s, typeName(t)); ul.appendChild(li);
  }
  const unk = unkTotal;
  const dev = data.nodes.filter((n) => !n.alias && !["tailnet", "subred", "internet"].includes(n.type) && n.status !== "unknown");
  const on = dev.filter((n) => n.status === "online").length;
  $("summary").innerHTML = "";
  const mk = (cls, txt) => { const s = document.createElement("span"); const d = document.createElement("i"); d.className = "dot " + cls; s.append(d, txt); return s; };
  $("summary").append(`${dev.length} tuyos`, mk("on", `${on} en línea`), mk("off", `${dev.length - on} sin conexión`), ...(unk ? [mk("unk", `${unk} sin reconocer`)] : []));
}

/* ---------- Carga de datos y estados ---------- */
const show = (id, v) => $(id).classList.toggle("hidden", !v);
const clock = (d) => d.toLocaleTimeString("es-ES");

async function load(manual) {
  if (loading) return;
  loading = true; $("refresh").classList.add("spin");
  const ctl = new AbortController(), to = setTimeout(() => ctl.abort(), 10000);
  try {
    const r = await fetch("/api/topology", { signal: ctl.signal, cache: "no-store" });
    let body = null; try { body = await r.json(); } catch (_) { /* cuerpo no JSON */ }
    if (!r.ok) throw new Error((body && body.error) || `El servidor respondió ${r.status}`);
    if (body.version && ver && body.version !== ver) return location.reload(); // interfaz nueva desplegada
    ver = body.version;
    lastOk = new Date();
    show("loading", false); show("error", false); show("stale", false);
    $("updated").textContent = "Actualizado " + clock(lastOk);
    if (!body.nodes || !body.nodes.length) { data = null; raw = ""; show("empty", true); gLinks.replaceChildren(); gNodes.replaceChildren(); $("summary").replaceChildren(); return; }
    show("empty", false);
    const s = JSON.stringify(body, (k, v) => (k === "last_seen" ? undefined : v)); // cambia cada minuto: no debe redibujar
    if (s !== raw) {
      raw = s; body0 = body; data = group(body);
      if (selected && !data.nodes.some((n) => n.id === selected)) select(null);
      layout(); renderMeta(); render();
      if (selected) select(selected, false);
      if (!touched) fit(false);
    }
  } catch (e) {
    const msg = e.name === "AbortError" ? "El servidor tardó demasiado en responder." : e.message;
    show("loading", false);
    if (data) { $("stale-at").textContent = clock(lastOk); show("stale", true); }
    else { $("error-msg").textContent = msg; show("error", true); }
  } finally {
    clearTimeout(to); loading = false; $("refresh").classList.remove("spin");
  }
}
const retry = () => { show("error", false); show("empty", false); show("loading", !data); load(true); };
["refresh", "retry", "retry2", "retry3"].forEach((id) => ($(id).onclick = retry));
setInterval(() => { if (!document.hidden) load(false); }, REFRESH_MS);
document.addEventListener("visibilitychange", () => { if (!document.hidden && (!lastOk || Date.now() - lastOk > REFRESH_MS)) load(false); });
new ResizeObserver(() => { if (data && !touched) fit(false); }).observe($("stage"));

if (innerWidth < 700) $("legend").open = false;
load(false);
