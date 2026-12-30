'use strict';
// The planner's map: draws one plan (map.json, wires.geojson) with layers that switch, watches a plan being made, and holds the form.
const $ = id => document.getElementById(id);
const el = (tag, props = {}, ...kids) => { const e = Object.assign(document.createElement(tag), props); e.append(...kids.filter(k => k != null)); return e; };
const get = async url => { const r = await fetch(url); if (!r.ok) throw new Error((await r.json().catch(() => ({}))).error || r.statusText); return r.json(); };
const send = async (url, body, method = 'POST') => { const r = await fetch(url, { method, headers: { 'Content-Type': 'application/json' }, body: body ? JSON.stringify(body) : undefined }); const j = await r.json().catch(() => ({})); if (!r.ok) throw new Error(j.error || r.statusText); return j; };
const kept = (key, otherwise) => { try { return JSON.parse(localStorage.getItem(key)) ?? otherwise; } catch { return otherwise; } };
const keep = (key, v) => { try { localStorage.setItem(key, JSON.stringify(v)); } catch { /* a browser that keeps nothing */ } };
const FT = 0.3048, MPH = 2.23694;
const far = m => m < 950 ? `${Math.round(m)} m` : `${(m / 1000).toFixed(1)} km (${(m / 1609.344).toFixed(1)} mi)`;
const high = m => `${Math.round(m)} m (${Math.round(m / FT)} ft)`;
const mins = s => s < 50 ? 'under a minute' : s < 90 ? 'about a minute' : `about ${Math.round(s / 60)} minutes`;

// ---- the map
const BASES = {
  'USGS topographic': ['https://basemap.nationalmap.gov/arcgis/rest/services/USGSTopo/MapServer/tile/{z}/{y}/{x}', { maxNativeZoom: 16, attribution: 'USGS The National Map' }],
  'USGS photos with roads': ['https://basemap.nationalmap.gov/arcgis/rest/services/USGSImageryTopo/MapServer/tile/{z}/{y}/{x}', { maxNativeZoom: 16, attribution: 'USGS The National Map' }],
  'Esri photos, sharper': ['https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}', { maxNativeZoom: 19, attribution: 'Esri, Maxar, Earthstar Geographics' }],
  'OpenStreetMap': ['https://tile.openstreetmap.org/{z}/{x}/{y}.png', { maxNativeZoom: 19, attribution: '&copy; OpenStreetMap contributors' }],
};
const map = L.map('map', { preferCanvas: true, zoomSnap: 0.5 });
map.attributionControl.setPrefix('Leaflet');
map.setView([34.27, -118.07], 11);
L.control.scale({ imperial: true }).addTo(map);
let base;
const setBase = name => { if (base) base.remove(); base = L.tileLayer(BASES[name][0], { maxZoom: 20, ...BASES[name][1] }).addTo(map); base.bringToBack(); keep('routeplan.base', name); };
for (const name in BASES) $('base').append(el('option', { textContent: name }));
$('base').value = BASES[kept('routeplan.base')] ? kept('routeplan.base') : 'USGS topographic';
$('base').onchange = () => setBase($('base').value);
setBase($('base').value);

// ---- what can be switched on and off. Poles and wires show where both their source and their kind are on
const MAPC = '#5b2a86', SCANC = '#c2410c';
const WIRES = [
  ['source', 'From', [['map', 'Published maps', 'OpenStreetMap, the federal map of big lines, the FAA\'s obstacle file', { c: MAPC, shape: 'line' }],
    ['scan', 'Laser scans', 'found in the government\'s laser scans of the ground', { c: SCANC, shape: 'line' }]]],
  ['pole', 'Poles and towers', [['published', 'On a map', 'not seen in a scan, or no scan there', { shape: 'dot', c: MAPC }],
    ['confirmed', 'On a map and seen in a scan', '', { shape: 'dot', c: MAPC, b: '#111' }],
    ['detected', 'Detected in a scan', 'on no map', { shape: 'dot', c: SCANC }],
    ['suspected', 'Suspected', 'not seen: taken to be where a measured wire ends or bends', { shape: 'dot', c: SCANC, f: '#fff' }]]],
  ['wire', 'Wires', [['published', 'On a map', 'where a map draws the line: not measured', { shape: 'line', c: MAPC }],
    ['measured', 'Measured', 'the wire itself, as a scan saw it', { shape: 'line', c: SCANC, w: '4px' }],
    ['assumed', 'Assumed between poles', 'not measured: a straight line between two poles that stand near each other with no line mapped between them', { shape: 'line', c: MAPC, s: 'dashed' }],
    ['doubtful', 'Doubtful', 'a row of points that could be one wire, or treetops', { shape: 'line', c: SCANC, s: 'dotted' }]]],
];
const OTHER = [['route', 'Route', '', { shape: 'line', c: '#111', w: '4px' }], ['free', 'With no rules', 'the way it would take if nothing were in the way', { shape: 'line', c: '#111', s: 'dashed', w: '2px' }],
  ['unscanned', 'Where no scan has looked', 'stretches of the route where wires on no map are only bounded, not seen', { shape: 'line', c: '#e6007a', w: '5px' }],
  ['numbers', 'Numbers of the list', '', null], ['searched', 'Where scans were searched for wires', 'outside it, a wire on no map can\'t have been found', { shape: 'area', c: SCANC }]];
let on = { route: true, free: true, unscanned: true, numbers: true, searched: false, ...kept('routeplan.layers', {}) };
const NEAR = 13, MANY = 1500;  // where a plan has more poles than this, they are drawn only from this zoom in: a town has thousands
let poles = 0;
const isOn = key => key === 'near' ? poles <= MANY || map.getZoom() >= NEAR : on[key] !== false && !(key === 'searched' && on[key] !== true);

let layers = [];  // {layer, keys: [...]} : shown while every key is on
let now = { id: null, plan: null, detail: null }, drawn = L.layerGroup().addTo(map), ends = L.layerGroup().addTo(map), hover = null, picking = null;
const sync = () => { for (const x of layers) { const want = x.keys.every(isOn); if (want && !drawn.hasLayer(x.layer)) drawn.addLayer(x.layer); if (!want && drawn.hasLayer(x.layer)) drawn.removeLayer(x.layer); } };
const add = (layer, ...keys) => { layers.push({ layer, keys }); return layer; };

function toggle(key, label, note, sw, count, sub) {
  const box = el('input', { type: 'checkbox', checked: isOn(key) });
  box.onchange = () => { on[key] = box.checked; keep('routeplan.layers', on); sync(); };
  const mark = sw ? el('i', { className: `sw ${sw.shape}` }) : null;
  if (mark) for (const k of ['c', 'f', 'b', 's', 'w']) if (sw[k]) mark.style.setProperty('--' + k, sw[k]);
  return el('label', { className: 'tog' + (sub ? ' sub' : ''), title: note || '' }, box, mark, el('span', {}, label, count == null ? null : el('small', { textContent: ` ${count}` })));
}

// ---- poles and wires
function sorted(f) {
  // a pole or a wire, as wires.geojson has it: which two switches it answers to
  const p = f.properties, what = p.what === 'pole' ? 'pole' : 'wire';
  const status = what === 'wire' && p.doubtful ? 'doubtful' : p.status;
  return { what, status, source: p.source === 'scan' ? 'scan' : 'map' };
}
function fromList(plan) {
  // until a plan has a wires.geojson: the power lines and tall things on its list, which is all that map.json knows of them
  const out = [];
  for (const r of plan.restrictions) {
    if (r.rule !== 'above' || !r.geometry) continue;
    const scan = r.kind === 'power-seen', point = r.geometry.type.includes('Point');
    out.push({ type: 'Feature', geometry: r.geometry, properties: { what: point ? 'pole' : 'wire', source: scan ? 'scan' : 'map', status: point ? 'published' : scan ? 'measured' : 'published', kind: r.kind, name: [r.kind_name, r.name].filter(Boolean).join(': '), n: r.n } });
  }
  for (const d of plan.doubts || []) out.push({ type: 'Feature', geometry: { type: 'Point', coordinates: [d.at[1], d.at[0]] }, properties: { what: 'wire', source: 'scan', status: 'measured', doubtful: true, name: `Could be a wire or treetops: ${Math.round(d.metres)} m long, up to ${Math.round(d.high)} m over the ground` } });
  return { type: 'FeatureCollection', features: out, partial: true };
}
function about(p, s) {
  const t = { 'pole-published': 'On a map', 'pole-confirmed': 'On a map and seen in a laser scan', 'pole-detected': 'Detected in a laser scan, on no map', 'pole-suspected': 'Suspected: not seen, taken to be where a measured wire ends or bends',
    'wire-published': 'On a map: not measured', 'wire-measured': 'Measured: the wire as a laser scan saw it' + (p.on_map === true ? ', on a map too' : p.on_map === false ? ', on no map' : ''),
    'wire-assumed': 'Assumed: not measured, a straight line between two poles', 'wire-doubtful': 'Doubtful: could be one wire, or treetops in a row' }[`${s.what}-${s.status}`] || s.status;
  const lines = [t];
  if (p.volts) lines.push(`${p.volts / 1000} kV`);
  if (p.height_m != null) lines.push(`${high(p.height_m)} tall`);
  if (p.over_ground_m != null) lines.push(`Up to ${high(p.over_ground_m)} over the ground`);
  return `<b>${esc(p.name || (s.what === 'pole' ? ({ tower: 'Tower', mast: 'Mast' }[p.kind] || 'Pole') : 'Wires'))}</b>${lines.map(esc).join('<br>')}`;
}
const esc = s => String(s).replace(/[&<>"]/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
function styleOf(s, p) {
  const c = s.source === 'scan' ? SCANC : MAPC;
  if (s.what === 'pole') {
    const r = p.kind === 'pole' ? 4 : 5.5;
    return { radius: r, color: s.status === 'confirmed' ? '#111' : s.status === 'suspected' ? c : '#fff', weight: s.status === 'suspected' ? 2.5 : s.status === 'confirmed' ? 2 : 1, fillColor: s.status === 'suspected' ? '#fff' : c, fillOpacity: s.status === 'suspected' ? 0.85 : 1 };
  }
  const big = p.kind === 'power-high';
  return { color: c, weight: s.status === 'measured' ? 4 : big ? 3 : 2, opacity: 0.95, dashArray: s.status === 'assumed' ? '8 7' : s.status === 'doubtful' ? '1 6' : null, lineCap: s.status === 'doubtful' ? 'round' : 'butt' };
}
function drawWires(fc) {
  const counts = {};
  const groups = {};
  for (const f of fc.features) {
    if (!f.geometry) continue;
    const s = sorted(f), key = `${s.source}|${s.what}|${s.status}`;
    (groups[key] = groups[key] || { s, fs: [] }).fs.push(f);
    for (const k of [`source:${s.source}`, `${s.what}:${s.status}`]) counts[k] = (counts[k] || 0) + 1;
  }
  for (const key in groups) {
    const { s, fs } = groups[key];
    const layer = L.geoJSON(fs, { style: f => styleOf(s, f.properties), pointToLayer: (f, ll) => L.circleMarker(ll, styleOf(s, f.properties)), onEachFeature: (f, l) => l.bindPopup(() => about(f.properties, s) + above(l)) });
    add(layer, `source:${s.source}`, `${s.what}:${s.status}`, ...(s.what === 'pole' || s.status === 'assumed' ? ['near'] : []));
    if (s.what === 'pole') poles += fs.length;
  }
  return counts;
}
const above = l => { const c = l.getLatLng ? l.getLatLng() : l.getBounds().getCenter(); return `<br><a href="https://www.google.com/maps/@?api=1&map_action=map&center=${c.lat.toFixed(5)},${c.lng.toFixed(5)}&zoom=19&basemap=satellite" target="_blank" rel="noopener">See it from above</a>`; };

// ---- one plan
function clear() { poles = 0; layers = []; drawn.clearLayers(); ends.clearLayers(); hover = null; $('under').hidden = true; }
function endMarks(start, end, names) {
  ends.clearLayers();
  [[start, names?.[0] || 'Start'], [end, names?.[1] || 'End']].forEach(([at, name]) => {
    if (!at) return;
    L.circleMarker(at, { radius: 7, color: '#fff', weight: 3, fillColor: '#111', fillOpacity: 1 }).addTo(ends);
    L.marker(at, { interactive: false, icon: L.divIcon({ className: 'endlabel', html: esc(name), iconAnchor: [-12, 9] }) }).addTo(ends);
  });
}
function drawPlan(id, plan, wires) {
  clear();
  const groups = plan.groups, counts = {};
  const line = plan.route.map(q => [q[0], q[1]]);
  if (plan.free) add(L.polyline(plan.free, { color: '#111', weight: 2, dashArray: '4 7', interactive: false }), 'free');
  add(L.polyline(line, { color: '#fff', weight: 8, interactive: false }), 'route');
  add(L.polyline(line, { color: '#111', weight: 4, interactive: false }), 'route');
  for (const part of plan.unscanned || []) add(L.polyline(part, { color: '#e6007a', weight: 5, opacity: 0.9 }).bindPopup('No laser scan has looked here. Wires on no map are only bounded by how far a small line could span, not seen.'), 'unscanned', 'route');
  if (plan.searched) add(L.geoJSON(plan.searched.area, { style: { color: SCANC, weight: 1.5, fillOpacity: 0.07, dashArray: '3 4' }, interactive: false }), 'searched');
  // areas, the biggest first so that the small ones are on top
  const byN = {};
  const areas = plan.restrictions.filter(r => r.rule !== 'above' && r.geometry);
  for (const r of areas) {
    const c = groups[r.group]?.colour || '#555', quiet = ['height', 'quiet'].includes(r.what) || r.group === 'notice';
    const layer = L.geoJSON(r.geometry, { style: { color: c, weight: quiet ? 1.5 : 2, dashArray: quiet ? '7 5' : null, fillColor: c, fillOpacity: quiet ? 0.04 : 0.18 } });
    layer.bindPopup(`<b>${r.n}. ${esc(r.kind_name)}${r.name ? ': ' + esc(r.name) : ''}</b>${esc(plan.said[r.what] || '')}<br>${esc(r.text)}`);
    add(layer, `group:${r.group}`);
    byN[r.n] = { r, layer };
    counts[r.group] = (counts[r.group] || 0) + 1;
  }
  const fc = wires && wires.features ? wires : fromList(plan);
  const wcounts = drawWires(fc);
  // the numbers of the list, where each thing is nearest the route
  for (const r of plan.restrictions) {
    let at = r.at;
    if (!at && r.geometry) { const b = L.geoJSON(r.geometry).getBounds(); if (b.isValid()) { const view = L.latLngBounds(L.latLng(plan.box[1], plan.box[0]), L.latLng(plan.box[3], plan.box[2])); const c = b.getCenter(); at = view.contains(c) ? [c.lat, c.lng] : null; } }
    if (!at) continue;
    const c = groups[r.group]?.colour || '#555';
    const m = L.marker(at, { icon: L.divIcon({ className: 'num', html: String(r.n), iconSize: [14 + 7 * String(r.n).length, 20] }) });
    m.getElement; m.on('add', () => m.getElement()?.style.setProperty('--c', c));
    m.on('click', () => pick(r.n, true));
    add(m, 'numbers', r.rule === 'above' ? 'numbers' : `group:${r.group}`);
    (byN[r.n] = byN[r.n] || { r }).at = at;
  }
  now.byN = byN;
  endMarks(line[0], line[line.length - 1], plan.names);
  hover = L.circleMarker(line[0], { radius: 7, color: '#111', weight: 3, fillColor: '#fff', fillOpacity: 1, interactive: false });
  sync();
  map.fitBounds(L.latLngBounds(line).pad(0.25));

  // the side: headline, files, switches, list
  const s = plan.summary;
  $('headline').textContent = plan.headline;
  $('sub').textContent = `${plan.title}. ${s.km.toFixed(1)} km (${(s.km / 1.609344).toFixed(1)} mi), ${Math.round(s.lowest)} to ${Math.round(s.highest)} m (${Math.round(s.lowest / FT)} to ${Math.round(s.highest / FT)} ft) above the ground, ${Math.round(s.climb).toLocaleString()} m of climb. Restrictions read ${new Date(plan.checked).toLocaleString([], { dateStyle: 'medium', timeStyle: 'short' })}.`;
  const warn = Object.entries(plan.missing || {}).map(([k, v]) => `Not checked: ${k} (${v})`);
  if (s.over > 0) warn.push(`${far(s.over)} of the route is over 400 ft above the ground.`);
  if (s.by_structures > 0) warn.push(`${far(s.by_structures)} more is over 400 ft but within the room that the law gives over a pole, tower or mast (14 CFR 107.51(b)).`);
  if (s.under > 0) warn.push(`${far(s.under)} of the route is under the ${Math.round(plan.limits.lowest)} m asked for.`);
  if (fc.partial) warn.push('This plan has no file of poles and wires (wires.geojson), so only the power lines and tall things on its list are drawn.');
  $('warnings').replaceChildren(...warn.map(t => el('li', { textContent: t })));
  $('warnings').hidden = !warn.length;
  const files = now.detail.files;
  const link = (file, text, download = true) => files.includes(file) || file === 'all.zip' || file === 'aircraft.toml' ? el('a', { href: `/api/plans/${id}/${file}${download && !file.includes('.zip') && file !== 'aircraft.toml' ? '?download' : ''}`, textContent: text, target: download ? '' : '_blank' }) : null;
  $('files').replaceChildren(...[link('index.html', 'The full page, to read', false), link('route.waypoints', 'Waypoints for ArduPilot'), link('route.csv', 'Route as CSV'), link('route.geojson', 'Route as GeoJSON'),
    link('wires.geojson', 'Poles and wires'), link('map.json', 'Map data'), now.detail.request.arguments ? link('aircraft.toml', 'Its settings, as an aircraft file') : null, link('all.zip', 'Everything, zipped')].filter(Boolean));
  const t = $('toggles');
  t.replaceChildren(el('h3', { textContent: 'Route' }), ...OTHER.filter(([k]) => k !== 'searched' && (k !== 'free' || plan.free) && (k !== 'unscanned' || plan.unscanned?.length)).map(([k, label, note, sw]) => toggle(k, label, note, sw)));
  const used = Object.keys(groups).filter(g => counts[g]);
  if (used.length) t.append(el('h3', { textContent: 'Airspace and land' }), ...used.map(g => toggle(`group:${g}`, groups[g].name, '', { shape: 'area', c: groups[g].colour }, counts[g])));
  for (const [what, title, rows] of WIRES) {
    t.append(el('h3', { textContent: what === 'source' ? 'Poles and wires, by where they are known from' : title }));
    if (what === 'pole' && poles > MANY) t.append(el('p', { className: 'soft', id: 'zoomin', textContent: `${poles.toLocaleString()} poles: zoom in to see them, and the wires assumed between them.`, hidden: isOn('near') }));
    for (const [key, label, note, sw] of rows) {
      const shape = what === 'pole' && key ? { ...sw, shape: 'dot' } : sw;
      t.append(toggle(`${what}:${key}`, label, note, shape, wcounts[`${what}:${key}`] || 0));
    }
  }
  if (plan.searched) t.append(el('h3', { textContent: 'Laser scans' }), toggle('searched', OTHER[4][1], OTHER[4][2], OTHER[4][3]));
  const lists = $('lists');
  lists.replaceChildren();
  for (const what in plan.said) {
    const those = plan.restrictions.filter(r => r.what === what);
    if (!those.length) continue;
    const ol = el('ol');
    for (const r of those) {
      const li = el('li', { className: r.bad ? 'bad' : '' }, el('b', { className: 'n', textContent: r.n }), el('div', {}, el('strong', { textContent: r.kind_name + (r.name ? ': ' + r.name : '') }), el('p', { textContent: r.text })));
      li.style.setProperty('--c', groups[r.group]?.colour || '#555');
      li.dataset.n = r.n;
      li.onclick = () => pick(r.n, false);
      ol.append(li);
    }
    const box = el('details', { open: ['crossed', 'avoided', 'over', 'noted'].includes(what) }, el('summary', { textContent: `${plan.said[what]} (${those.length})` }), ol);
    lists.append(box);
  }
  profile(plan);
}
function pick(n, fromMap) {
  const x = now.byN?.[n];
  if (!x) return;
  document.querySelectorAll('#lists li.on').forEach(e => e.classList.remove('on'));
  const li = document.querySelector(`#lists li[data-n="${n}"]`);
  if (li) { li.classList.add('on'); li.closest('details').open = true; if (fromMap) li.scrollIntoView({ block: 'center' }); }
  if (!fromMap) {
    if (x.at) map.setView(x.at, Math.max(map.getZoom(), 15));
    else if (x.layer) map.fitBounds(x.layer.getBounds().pad(0.1));
    if (x.layer && drawn.hasLayer(x.layer) && x.at) x.layer.openPopup(x.at);
  }
}

// ---- heights along the way
function profile(plan) {
  const P = plan.profile, svg = $('profile'), L_ = plan.limits;
  $('under').hidden = false;
  map.invalidateSize();
  const W = Math.max(400, svg.clientWidth), H = 150, left = 50, right = 8, up = 8, down = 20, end = P.s[P.s.length - 1];
  const over = kept('routeplan.profile') === 'ground';  // heights above the ground, in place of above the sea
  $('over').value = over ? 'ground' : 'sea';
  const G = over ? P.g.map(() => 0) : P.g, Z = over ? P.z.map((v, i) => v - P.g[i]) : P.z, T = over ? P.t.map((v, i) => v == null ? null : Math.max(0, v - P.g[i])) : P.t;
  const lo = over ? 0 : Math.floor(Math.min(...G) / 100) * 100, hi = over ? Math.max(150, Math.ceil((Math.max(...Z) + 5) / 50) * 50) : Math.ceil(Math.max(...Z, ...G.map(g => g + L_.highest)) / 100) * 100;
  const x = s => left + (W - left - right) * s / end, y = v => H - down - (H - up - down) * (v - lo) / (hi - lo);
  const path = (vals, skip) => { let d = '', pen = false; vals.forEach((v, i) => { if (v == null) { pen = false; return; } d += `${pen ? 'L' : 'M'}${x(P.s[i]).toFixed(1)} ${y(v).toFixed(1)}`; pen = true; }); return d; };
  const step = [25, 50, 100, 200, 500, 1000].find(s => (hi - lo) / s <= 5) || 1000;
  let g = '';
  for (let v = Math.ceil(lo / step) * step; v <= hi; v += step) g += `<path class="grid" d="M${left} ${y(v)}H${W - right}"/><text x="${left - 6}" y="${y(v) + 4}" text-anchor="end">${v.toLocaleString()} m</text>`;
  const km = end / 1000, each = [1, 2, 5, 10, 20, 50, 100].find(s => km / s <= 10) || 100;
  for (let k = 0; k <= km; k += each) g += `<text x="${x(k * 1000)}" y="${H - 5}" text-anchor="middle">${k}${k ? '' : ' km'}</text>`;
  const band = path(G.map(v => v + L_.highest)) + P.s.map((s, i) => `L${x(s).toFixed(1)} ${y(G[i] + L_.lowest).toFixed(1)}`).reverse().join('') + 'Z';
  const law = over ? `<path class="law" d="M${left} ${y(L_.legal)}H${W - right}"/><text x="${W - right - 4}" y="${y(L_.legal) - 4}" text-anchor="end">400 ft</text>` : '';
  const stood = plan.restrictions.filter(r => r.rule === 'above' && r.km != null && r.room != null).map(r => { const i = nearest(P.s, r.km * 1000), top = Z[i] - r.room; return `<path class="stood" d="M${x(r.km * 1000).toFixed(1)} ${y(G[i]).toFixed(1)}V${y(Math.max(top, G[i])).toFixed(1)}m-4 0h8"><title>${esc(r.kind_name)}</title></path>`; }).join('');
  svg.setAttribute('viewBox', `0 0 ${W} ${H}`);
  svg.innerHTML = `${g}<path class="band" d="${band}"/>${over ? '' : `<path class="soil" d="${path(G)}L${x(end)} ${y(lo)}L${left} ${y(lo)}Z"/>`}${law}<path class="saw" d="${path(T)}"/>${stood}<path class="flown" d="${path(Z)}"/><path class="hair"/>`;
  const was = `Heights along the way. The pale band is ${Math.round(L_.lowest)} to ${Math.round(L_.highest)} m above the ground${P.t.some(v => v != null) ? `, and the thin line the highest thing a laser scan saw within ${Math.round(L_.beside)} m` : ''}. Move over it to follow the route on the map.`;
  $('say').textContent = was;
  svg.onpointermove = e => {
    const b = svg.getBoundingClientRect(), s = ((e.clientX - b.left) / b.width * W - left) / (W - left - right) * end;
    if (s < 0 || s > end) return;
    const i = nearest(P.s, s), h = P.z[i] - P.g[i], t = P.t[i];
    svg.querySelector('.hair').setAttribute('d', `M${x(P.s[i])} ${up}V${H - down}`);
    hover.setLatLng(P.ll[i]).addTo(map);
    $('say').textContent = `${(P.s[i] / 1000).toFixed(1)} km along: ${high(h)} above the ground, ${Math.round(P.z[i]).toLocaleString()} m above the sea` + (t == null ? '' : `, ${Math.round(P.z[i] - t)} m over the highest thing a scan saw within ${Math.round(L_.beside)} m`);
  };
  svg.onpointerleave = () => { svg.querySelector('.hair').removeAttribute('d'); hover.remove(); $('say').textContent = was; };
}
const nearest = (arr, v) => { let i = 0, j = arr.length - 1; while (j - i > 1) { const m = (i + j) >> 1; arr[m] < v ? i = m : j = m; } return v - arr[i] < arr[j] - v ? i : j; };
map.on('zoomend', () => { sync(); const z = $('zoomin'); if (z) z.hidden = isOn('near'); });
window.addEventListener('resize', () => { if (now.plan) profile(now.plan); });
$('over').onchange = () => { keep('routeplan.profile', $('over').value); if (now.plan) profile(now.plan); };

// ---- which plan, and watching one that is being made
let plans = [], timer = null, draftsDrawn = '';
const panels = ['empty', 'making', 'failed', 'plan', 'form'];
const panel = name => panels.forEach(p => $(p).hidden = p !== name);
const STATE = { waiting: 'waiting', running: 'being planned', failed: 'failed', cancelled: 'stopped' };
async function list(select) {
  plans = (await get('/api/plans')).plans;
  $('plans').replaceChildren(...plans.map(p => el('option', { value: p.id, textContent: p.title + (STATE[p.state] ? ` (${STATE[p.state]})` : '') })));
  if (select && plans.some(p => p.id === select)) $('plans').value = select; else if (now.id) $('plans').value = now.id;
  $('plans').hidden = !plans.length;
}
async function show(id) {
  clearTimeout(timer);
  now = { id, plan: null, detail: null };
  draftsDrawn = '';
  location.hash = id;
  $('plans').value = id;
  await watch(true);
}
async function watch(first) {
  const id = now.id;
  let d;
  try { d = await get(`/api/plans/${id}`); } catch { if (first) { clear(); panel('empty'); } return; }
  if (now.id !== id) return;
  now.detail = d;
  const state = d.status.state, asked = d.request;
  if (state === 'waiting' || state === 'running') {
    if (!$('form').hidden && !first) { timer = setTimeout(watch, 2000); return; }
    panel('making');
    $('making-title').textContent = asked.title || id;
    if (first) { clear(); endMarks(asked.start, asked.end, asked.names); if (asked.start && asked.end) map.fitBounds(L.latLngBounds([asked.start, asked.end]).pad(0.4)); }
    const p = d.progress;
    if (state === 'waiting') {
      $('making-say').textContent = d.ahead ? `Waiting for ${d.ahead} other plan${d.ahead > 1 ? 's' : ''} to finish first. One is made at a time.` : 'About to start.';
      $('bar').style.width = '0%'; $('eta').textContent = ''; $('steps').replaceChildren();
    } else if (p) {
      $('making-say').textContent = `${d.status.km} km between the ends. Started ${mins(p.elapsed).replace('about ', '')} ago.`;
      $('bar').style.width = `${(p.fraction * 100).toFixed(0)}%`;
      $('eta').textContent = `${mins(p.left)[0].toUpperCase() + mins(p.left).slice(1)} left, going by ${p.from}.`;
      $('steps').replaceChildren(...p.steps.map(s => el('li', { className: s.state === 'done' ? 'done' : s.state === 'now' ? 'now' : '' }, s.name[0].toUpperCase() + s.name.slice(1), s.took != null ? el('small', { textContent: ` ${Math.round(s.took)} s` }) : null)));
    }
    $('log').textContent = d.log;
    const key = JSON.stringify(d.drafts.map(x => [x.name, x.line.length]));
    if (key !== draftsDrawn) {  // the ways found so far, drawn as they come
      draftsDrawn = key; drawn.clearLayers();
      d.drafts.forEach((x, i) => L.polyline(x.line, i === d.drafts.length - 1 && x.name !== 'with no rules' ? { color: '#111', weight: 4, opacity: 0.75 } : { color: '#111', weight: 2, dashArray: '4 7' }).bindTooltip(`The way ${x.name}: ${x.km} km`, { sticky: true }).addTo(drawn));
    }
    timer = setTimeout(watch, 2000);
    return;
  }
  if (state === 'done' && d.files.includes('map.json')) {
    const [plan, wires] = await Promise.all([get(`/api/plans/${id}/map.json`), d.files.includes('wires.geojson') ? get(`/api/plans/${id}/wires.geojson`).catch(() => null) : null]);
    if (now.id !== id) return;
    now.plan = plan;
    panel('plan');
    drawPlan(id, plan, wires);
    if (!first) list(id);
    return;
  }
  clear();
  panel('failed');
  if (asked.start) { endMarks(asked.start, asked.end, asked.names); }
  $('failed-title').textContent = `${asked.title || id}: ${state === 'cancelled' ? 'stopped' : 'no plan'}`;
  $('failed-say').textContent = state === 'cancelled' ? 'This plan was stopped before it finished.' : d.status.error || 'The planner stopped without a plan.';
  $('failed-log').textContent = d.log;
  if (!first) list(id);
}
$('plans').onchange = () => show($('plans').value);
$('cancel').onclick = async () => { await send(`/api/plans/${now.id}/cancel`); };
const forget = async () => { if (!confirm('Delete this plan and its files?')) return; await send(`/api/plans/${now.id}`, null, 'DELETE'); now.id = null; await list(); plans.length ? show(plans[0].id) : (clear(), panel('empty')); };
$('delete').onclick = forget; $('forget').onclick = forget;

// ---- the form
let settings = [], aircraft = [];
const field = name => document.querySelector(`[data-setting="${name}"]`);
function unit(s, v) {
  if (v === '' || v == null || isNaN(v)) return s.unit;
  if (s.unit === 'm/s') return `m/s = ${(v * MPH).toFixed(1)} mph`;
  if (s.unit === 'm') return `m = ${Math.round(v / FT).toLocaleString()} ft`;
  if (s.unit === 'km') return `km = ${(v / 1.609344).toFixed(1)} mi`;
  return s.unit;
}
function build() {
  const groups = {};
  for (const s of settings) {
    const box = el('div', { className: 'field' });
    box.dataset.setting = s.name;
    const label = s.name.replace(/_/g, ' ');
    const mark = () => box.classList.toggle('changed', JSON.stringify(read(s)) !== JSON.stringify(s.default ?? null));
    if (s.kind === 'flag') {
      box.append(el('label', { className: 'flag' }, el('input', { type: 'checkbox', onchange: mark }), label));
    } else {
      const row = el('div', { className: 'in' }), u = el('span', { className: 'unit', textContent: s.unit });
      const input = (i) => { const e = el('input', { type: s.kind === 'time' ? 'datetime-local' : s.kind === 'number' || s.kind === 'pair' ? 'number' : 'text', step: 'any', placeholder: s.default == null ? (s.kind === 'list' ? 'names, with commas between' : 'not set') : '' }); e.oninput = () => { mark(); if (s.unit) u.textContent = unit(s, s.kind === 'pair' ? row.querySelector('input').value : e.value); }; return e; };
      if (s.kind === 'choice') row.append(el('select', { onchange: mark }, ...s.choices.map(c => el('option', { textContent: c }))));
      else if (s.kind === 'pair') row.append(input(0), el('span', { textContent: 'to' }), input(1));
      else row.append(input(0));
      if (s.unit) row.append(u);
      box.append(el('label', { textContent: label }), row);
    }
    box.append(el('div', { className: 'help', textContent: s.help }));
    (groups[s.group] = groups[s.group] || []).push(box);
  }
  $('fields').replaceChildren(...Object.entries(groups).map(([name, boxes]) => el('details', { open: name === 'Aircraft' }, el('summary', { textContent: name }), ...boxes)));
}
function read(s) {
  const box = field(s.name), ins = [...box.querySelectorAll('input,select')];
  const num = e => e.value === '' ? null : Number(e.value);
  if (s.kind === 'flag') return ins[0].checked;
  if (s.kind === 'pair') { const v = ins.map(num); return v.some(x => x == null) ? null : v; }
  if (s.kind === 'number') return num(ins[0]);
  if (s.kind === 'list') return ins[0].value.split(',').map(x => x.trim()).filter(Boolean);
  return ins[0].value === '' ? null : ins[0].value;
}
function write(s, v) {
  const box = field(s.name), ins = [...box.querySelectorAll('input,select')];
  if (s.kind === 'flag') ins[0].checked = v === true;
  else if (s.kind === 'pair') ins.forEach((e, i) => e.value = v?.[i] ?? '');
  else if (s.kind === 'list') ins[0].value = (v || []).join(', ');
  else ins[0].value = v ?? '';
  const u = box.querySelector('.unit');
  if (u) u.textContent = unit(s, s.kind === 'pair' ? v?.[0] : v);
  box.classList.toggle('changed', JSON.stringify(read(s)) !== JSON.stringify(s.default ?? null));
}
const fill = values => { for (const s of settings) write(s, s.name in values ? values[s.name] : s.default); };
const values = () => Object.fromEntries(settings.map(s => [s.name, read(s)]).filter(([, v]) => v != null && !(Array.isArray(v) && !v.length)));
const NOT_SAVED = ['when', 'allow'];  // of one flight, not of an aircraft or a place's rules
const place = id => { const m = $(id).value.trim().match(/^(-?\d+(?:\.\d+)?)[,\s]+(-?\d+(?:\.\d+)?)$/); return m ? [Number(m[1]), Number(m[2])] : null; };
function asked() {
  return { title: $('f-title').value.trim(), start: place('f-start'), end: place('f-end'), names: [$('f-start-name').value.trim() || 'Start', $('f-end-name').value.trim() || 'End'], settings: values() };
}
function marks() { if (!$('form').hidden) endMarks(place('f-start'), place('f-end'), [$('f-start-name').value || 'Start', $('f-end-name').value || 'End']); }
function openForm(from) {
  clearTimeout(timer);
  panel('form');
  $('f-error').hidden = true;
  const mine = kept('routeplan.defaults');
  if (from) {
    fill(from.settings || {});
    $('f-title').value = from.title || ''; $('f-start').value = (from.start || []).join(', '); $('f-end').value = (from.end || []).join(', ');
    $('f-start-name').value = from.names?.[0] || ''; $('f-end-name').value = from.names?.[1] || '';
    $('f-source').textContent = 'Filled in from the plan you were looking at.';
  } else {
    fill(mine?.settings || {});
    $('f-source').textContent = mine ? `Filled in from the defaults you saved here on ${new Date(mine.at).toLocaleDateString([], { dateStyle: 'medium' })}.` : 'Filled in with the planner\'s own defaults. A dot marks each setting that differs from them.';
    const last = kept('routeplan.last', {});
    for (const k of ['title', 'start', 'end', 'start-name', 'end-name']) if (!$(`f-${k}`).value && last[k]) $(`f-${k}`).value = last[k];
  }
  $('f-aircraft').value = '';
  drawn.clearLayers(); $('under').hidden = true; map.invalidateSize();
  marks();
}
$('new').onclick = () => openForm();
$('copy').onclick = () => openForm(now.detail.request.start ? now.detail.request : null);
$('again').onclick = () => openForm(now.detail.request);
$('close').onclick = () => now.id ? show(now.id) : panel('empty');
$('f-aircraft').onchange = () => {
  const a = aircraft.find(x => x.file === $('f-aircraft').value);
  if (!a) return;
  const keepers = Object.fromEntries(NOT_SAVED.concat(['hours']).map(k => [k, values()[k]]).filter(([, v]) => v != null));
  fill({ ...a.values, ...keepers });
  $('f-source').textContent = `Filled in from ${a.file}: ${a.name}. What that file doesn't set is at the planner's defaults.`;
};
$('save').onclick = () => {
  const v = values(); NOT_SAVED.forEach(k => delete v[k]);
  keep('routeplan.defaults', { at: Date.now(), settings: v });
  $('f-saved').textContent = 'Saved in this browser. This form starts from them from now on.';
};
$('reset').onclick = () => { try { localStorage.removeItem('routeplan.defaults'); } catch { /* nothing kept */ } fill({}); $('f-source').textContent = 'Back at the planner\'s own defaults, and your saved defaults are forgotten.'; $('f-saved').textContent = ''; };
$('export').onclick = () => {
  const v = values(), lines = [`name = ${JSON.stringify($('f-title').value.trim() || 'My aircraft')}`, ''];
  for (const s of settings) if (v[s.name] != null && !['list', 'time'].includes(s.kind) && !['hours', 'room'].includes(s.name)) lines.push(`${s.name.replace(/_/g, '-')} = ${JSON.stringify(v[s.name])}`);
  const a = el('a', { href: URL.createObjectURL(new Blob([lines.join('\n') + '\n'], { type: 'text/plain' })), download: 'aircraft.toml' });
  a.click(); URL.revokeObjectURL(a.href);
};
document.querySelectorAll('[data-pick]').forEach(b => b.onclick = () => { picking = b.dataset.pick; document.body.classList.add('picking'); b.textContent = 'Click the map…'; });
map.on('click', e => {
  if (!picking) return;
  $(`f-${picking}`).value = `${e.latlng.lat.toFixed(5)}, ${e.latlng.lng.toFixed(5)}`;
  document.querySelector(`[data-pick="${picking}"]`).textContent = 'Pick on map';
  picking = null; document.body.classList.remove('picking'); marks();
});
['f-start', 'f-end', 'f-start-name', 'f-end-name'].forEach(id => $(id).addEventListener('change', marks));
$('go').onclick = async () => {
  const a = asked(), err = $('f-error');
  err.hidden = true;
  if (!a.start || !a.end) { err.textContent = 'Give the start and the end as a latitude and a longitude, such as 34.206, -118.130. Or pick them on the map.'; err.hidden = false; return; }
  $('go').disabled = true;
  try {
    const { id } = await send('/api/plans', a);
    keep('routeplan.last', { title: a.title, start: $('f-start').value, end: $('f-end').value, 'start-name': $('f-start-name').value, 'end-name': $('f-end-name').value });
    await list(id);
    panel('making');
    await show(id);
  } catch (e) { err.textContent = `The planner won't take that: ${e.message}`; err.hidden = false; }
  $('go').disabled = false;
};

(async () => {
  const s = await get('/api/settings');
  settings = s.settings; aircraft = s.aircraft;
  $('f-aircraft').replaceChildren(el('option', { value: '', textContent: 'Choose one to fill in the settings below' }), ...aircraft.map(a => el('option', { value: a.file, textContent: `${a.name} (${a.file})` })));
  build();
  await list();
  const want = decodeURIComponent(location.hash.slice(1));
  if (plans.some(p => p.id === want)) show(want); else if (plans.length) show(plans[0].id); else panel('empty');
  setInterval(() => { if (!$('plans').matches(':focus')) list(); }, 8000);
})();
