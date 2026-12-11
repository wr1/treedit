// Design-mode layout eval harness: runs page.html's real Design-mode code (designCore + the dz* view
// functions, spliced in by design_layout_eval.py) against a stub DOM, and measures what a user would see.
// Everything here is measurement; no layout logic of its own.

/* ---------- a stub DOM, just enough for dzRender and friends ---------- */
function stubEl(tag = 'div') {
  const e = {
    tag, attrs: {}, style: {}, children: [], className: '', textContent: '', hidden: false, disabled: false,
    clientWidth: CANVAS.W, clientHeight: CANVAS.H, classList: { add() {}, remove() {}, toggle() {} },
    setAttribute(k, v) { this.attrs[k] = v; }, getAttribute(k) { return this.attrs[k]; },
    append(...c) { this.children.push(...c); }, replaceChildren() { this.children = []; },
    addEventListener() {}, focus() {}, select() {}, setSelectionRange() {},
    getBoundingClientRect() { return { left: 0, top: 0, width: CANVAS.W, height: CANVAS.H }; },
    get isConnected() { return true; },
  };
  return e;
}
const ELS = {};
const $ = s => (ELS[s] ||= stubEl());
const el = (tag, cls, text) => { const e = stubEl(tag); if (cls) e.className = cls; if (text != null) e.textContent = text; return e; };
const document = { activeElement: null, createElementNS: (ns, tag) => stubEl(tag), createElement: tag => stubEl(tag), addEventListener() {} };
const editor = { value: '', selectionStart: 0, selectionEnd: 0, readOnly: false, scrollTop: 0, clientHeight: 600, focus() {}, setSelectionRange(a, b) { this.selectionStart = a; this.selectionEnd = b; } };
const replaceRange = (ta, a, b, text) => { ta.value = ta.value.slice(0, a) + text + ta.value.slice(b); ta.selectionStart = a + text.length; ta.selectionEnd = a + text.length; };
const S = { file: null, pane: 'file' }, MDP = { on: false }, H = {};
const api = async () => ({});
const toast = () => {}, syncHL = () => {}, renderMarks = () => {}, updatePos = () => {}, updateFbButton = () => {};
const resetMdPreview = () => {};
const LOAD = {};
const load = (k, d) => (k in LOAD ? LOAD[k] : d), store = (k, v) => { LOAD[k] = v; };
const isMarkdown = () => true, histStep = () => false;
const lineBox = () => () => [0, 0];
const undoKey = e => (!(e.ctrlKey || e.metaKey) || e.altKey ? 0 : e.key.toLowerCase() === 'z' ? (e.shiftKey ? 1 : -1) : 0);
const requestAnimationFrame = () => 0;
const setTimeout = () => 0, clearTimeout = () => {};  // dzSavePos's debounce: never fires (no server here)

/* ---------- geometry of what is on screen ---------- */
const SHOWN = () => DZ.at || DZ.pos;  // where the nodes show (DZ.pos is the saved place; a resolver may move a node off it)
const FONT = { node: 12.5, tree: 12, edgeLabel: 11 };  // CSS px: .dz-node text, .dz-tree, .dz-elabel
function boxes() {  // model-space [l, t, r, b] per node, from dzExtent (node + its tree overlay, an estimate)
  const out = {};
  for (const n of DZ.model.nodes) { const [l, t, r, b] = dzExtent(n.id), [x, y] = SHOWN()[n.id]; out[n.id] = [x - l, y - t, x + r, y + b]; }
  return out;
}
const scr = ([l, t, r, b]) => [l * DZ.zoom + DZ.ox, t * DZ.zoom + DZ.oy, r * DZ.zoom + DZ.ox, b * DZ.zoom + DZ.oy];
const screenPos = () => Object.fromEntries(Object.entries(SHOWN()).map(([id, [x, y]]) => [id, [x * DZ.zoom + DZ.ox, y * DZ.zoom + DZ.oy]]));
function unionArea(rs) {  // exact area of a union of rectangles (coordinate compression)
  const xs = [...new Set(rs.flatMap(r => [r[0], r[2]]))].sort((a, b) => a - b);
  let area = 0;
  for (let i = 0; i + 1 < xs.length; i++) {
    const a = xs[i], b = xs[i + 1], iv = rs.filter(r => r[0] <= a && r[2] >= b).map(r => [r[1], r[3]]).sort((p, q) => p[0] - q[0]);
    if (!iv.length) continue;
    let cov = 0, [s, e] = iv[0];
    for (const [p, q] of iv.slice(1)) { if (p > e) { cov += e - s; s = p; e = q; } else e = Math.max(e, q); }
    area += (b - a) * (cov + e - s);
  }
  return area;
}
function crossings() {
  const segs = DZ.model.edges.filter(e => e.from !== e.to).map(e => [e.from, e.to, SHOWN()[e.from], SHOWN()[e.to]]);
  const ccw = (a, b, c) => (c[1] - a[1]) * (b[0] - a[0]) - (b[1] - a[1]) * (c[0] - a[0]);
  let n = 0;
  for (let i = 0; i < segs.length; i++) for (let j = i + 1; j < segs.length; j++) {
    const [a1, a2, p1, p2] = segs[i], [b1, b2, q1, q2] = segs[j];
    if ([a1, a2].some(x => x === b1 || x === b2)) continue;
    if (ccw(p1, p2, q1) * ccw(p1, p2, q2) < 0 && ccw(q1, q2, p1) * ccw(q1, q2, p2) < 0) n++;
  }
  return n;
}
function spacing() {  // screen px, after the view transform
  const B = Object.values(boxes()).map(scr), ids = Object.keys(SHOWN());
  let overlaps = 0, overlapArea = 0;
  const nearest = B.map(() => Infinity);
  for (let i = 0; i < B.length; i++) for (let j = i + 1; j < B.length; j++) {
    const [a, b] = [B[i], B[j]];
    const gx = Math.max(b[0] - a[2], a[0] - b[2]), gy = Math.max(b[1] - a[3], a[1] - b[3]);
    if (gx < 0 && gy < 0) { overlaps++; overlapArea += gx * gy; }
    const g = Math.max(gx, gy);  // separation along the axis that separates them (negative: overlap)
    nearest[i] = Math.min(nearest[i], g); nearest[j] = Math.min(nearest[j], g);
  }
  const all = [Math.min(...B.map(b => b[0])), Math.min(...B.map(b => b[1])), Math.max(...B.map(b => b[2])), Math.max(...B.map(b => b[3]))];
  const bboxArea = (all[2] - all[0]) * (all[3] - all[1]), u = unionArea(B);
  const sorted = nearest.filter(Number.isFinite).sort((a, b) => a - b);
  return {
    nodes: ids.length, overlaps, overlapAreaFrac: +(overlapArea / (u || 1)).toFixed(3),
    minGapPx: sorted.length ? +sorted[0].toFixed(1) : null,
    medianNearestGapPx: sorted.length ? +sorted[Math.floor(sorted.length / 2)].toFixed(1) : null,
    whitespaceRatio: +(1 - u / (bboxArea || 1)).toFixed(3),
    fillOfCanvas: +(u / (CANVAS.W * CANVAS.H)).toFixed(3),
    crossings: crossings(),
  };
}
const legibility = () => ({ zoom: +DZ.zoom.toFixed(3), nodePx: +(FONT.node * DZ.zoom).toFixed(1), treePx: +(FONT.tree * DZ.zoom).toFixed(1), edgeLabelPx: +(FONT.edgeLabel * DZ.zoom).toFixed(1) });
function moved(before, after, skip = []) {  // max / mean displacement (px) of the ids in BEFORE
  const ds = Object.keys(before).filter(id => after[id] && !skip.includes(id)).map(id => Math.hypot(after[id][0] - before[id][0], after[id][1] - before[id][1]));
  return { max: ds.length ? +Math.max(...ds).toFixed(1) : 0, mean: ds.length ? +(ds.reduce((a, b) => a + b, 0) / ds.length).toFixed(1) : 0, n: ds.length };
}
const clone = o => JSON.parse(JSON.stringify(o));
function inView(id, pad = 0) {  // node: the state's own box on screen; block: with its mind map
  const inside = ([l, t, r, b]) => l >= pad && t >= pad && r <= CANVAS.W - pad && b <= CANVAS.H - pad;
  return { node: inside(scr(scene().nodes[id])), block: inside(scr(boxes()[id])), centre: (() => { const [x, y] = screenPos()[id]; return x >= 0 && y >= 0 && x <= CANVAS.W && y <= CANVAS.H; })() };
}
function boxGap(a, b) {  // separation of two [l, t, r, b] boxes along the axis that separates them (negative: overlap)
  return Math.max(b[0] - a[2], a[0] - b[2], b[1] - a[3], a[1] - b[3]);
}
const SEE = 32;  // px kept clear around a node brought into view (Minder's see() keeps 100 on a full window)
function nodeSeen(id, v = view(), pad = SEE) {  // the node's own box (not its mind map) inside the canvas less PAD, under view V
  const [l, t, r, b] = scene().nodes[id], [ox, oy, z] = v;
  return l * z + ox >= pad && t * z + oy >= pad && r * z + ox <= CANVAS.W - pad && b * z + oy <= CANVAS.H - pad;
}
function minimalPan(id, pad = SEE) {  // the smallest view shift (px) that brings the node's box inside the canvas less PAD
  const [l, t, r, b] = scr(scene().nodes[id]);
  const over = (s, e, max) => (s < pad ? pad - s : e > max - pad ? Math.max(e - (max - pad), 0) : 0);
  return Math.hypot(over(l, r, CANVAS.W), over(t, b, CANVAS.H));
}
function panNeed(box, v0, pad = SEE) {  // the least view shift (px) from view V0 that shows model box BOX inside the canvas less PAD
  if (!box) return 0;
  const [ox, oy, z] = v0, over = (s, e, max) => (s < pad ? pad - s : e > max - pad ? Math.max(e - (max - pad), 0) : 0);
  return Math.hypot(over(box[0] * z + ox, box[2] * z + ox, CANVAS.W), over(box[1] * z + oy, box[3] * z + oy, CANVAS.H));
}
const viewExcess = (v0, need) => (DZ.zoom !== v0[2] ? 99999 : +Math.max(0, Math.hypot(DZ.ox - v0[0], DZ.oy - v0[1]) - need).toFixed(1));  // camera moved past the need
const editBox = () => { const mp = DZ.edit && DZ.geo && DZ.geo.maps && DZ.geo.maps[DZ.edit.id], it = mp && mp.items.find(i => i.edit); return it ? it.box : null; };
const key = (k, mods = {}) => dzKey({ key: k, target: {}, preventDefault() {}, stopPropagation() {}, ...mods });

/* ---------- opening a file the way setDesign does (no saved layout, or a given one) ---------- */
function open(md, saved = null, folded = []) {
  Object.assign(DZ, { on: true, path: 'x.md', link: false, said: '', pos: saved ? clone(saved) : {}, active: null, drag: null, pinned: false,
    edit: null, press: null, rename: null, label: null, zoom: 1, fitNext: true, home: true, at: null, geo: null, folded: new Set(folded), ox: 0, oy: 0 });
  editor.value = md;
  dzRefresh();
}

/* ---------- the picture as layoutMetrics (tests/layout_metrics.js) reads it ---------- */
function scene() {
  if (typeof dzScene === 'function') return dzScene();
  // the d6abe34 engine: one see-through overlay box per tree below the node, straight centre-to-centre edges
  const nodes = {}, maps = {}, edges = [];
  for (const n of DZ.model.nodes) {
    const [x, y] = SHOWN()[n.id], [hw, hh] = dzHalf(n.id);
    nodes[n.id] = [x - hw, y - hh, x + hw, y + hh];
    if (DZ.model.trees[n.id] && !DZ.folded.has(n.id)) {
      const [, , r, b] = dzExtent(n.id), box = [x - hw, y + hh + 4, x + r, y + b];
      maps[n.id] = { box, items: [{ box, parent: -1 }] };
    } else maps[n.id] = { box: null, items: [] };
  }
  for (const e of DZ.model.edges) edges.push({ from: e.from, to: e.to, pts: e.from === e.to ? [] : [SHOWN()[e.from], SHOWN()[e.to]] });
  return { nodes, maps, edges };
}
const metrics = () => layoutMetrics(scene(), DZ, CANVAS);
const shownCentres = () => Object.fromEntries(Object.entries(scene().nodes).map(([id, r]) => [id, [(r[0] + r[2]) / 2, (r[1] + r[3]) / 2]]));
const view = () => [DZ.ox, DZ.oy, DZ.zoom];
const fold = (id, on) => (typeof dzFold === 'function' ? dzFold(id, on) : (DZ.folded[on ? 'add' : 'delete'](id), dzRender()));
