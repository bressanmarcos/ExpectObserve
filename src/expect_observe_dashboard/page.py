"""The dashboard page: one HTML document, its style, and its script.

Everything is a string constant served by the dashboard server, so
the package needs no template engine and no static file handling.
The script builds every node with DOM calls and ``textContent``:
state names and check labels come from the watched application and
are never interpolated into markup.
"""

PAGE_HTML = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>ExpectObserve dashboard</title>
<link rel="stylesheet" href="/assets/dashboard.css">
</head>
<body>
<header>
  <h1>ExpectObserve dashboard</h1>
  <p id="status">Waiting for executions.</p>
</header>
<main>
  <aside>
    <h2>Executions</h2>
    <div id="runs"></div>
  </aside>
  <section>
    <h2 id="run-title">No execution selected</h2>
    <div id="graph"></div>
    <div id="cycle"></div>
  </section>
</main>
<script src="/assets/dashboard.js"></script>
</body>
</html>
"""

PAGE_CSS = """
:root { color-scheme: light dark; font-family: system-ui, sans-serif; }
body { margin: 0; padding: 1rem; }
header { display: flex; align-items: baseline; gap: 1rem; flex-wrap: wrap; }
h1 { font-size: 1.3rem; margin: 0; }
h2 { font-size: 1rem; }
main { display: grid; grid-template-columns: 17rem 1fr; gap: 1rem; }
@media (max-width: 760px) { main { grid-template-columns: 1fr; } }
#runs { display: grid; gap: .5rem; }
.run { text-align: left; padding: .6rem; border: 1px solid #8888;
       border-radius: .5rem; background: transparent; cursor: pointer;
       color: inherit; }
.run.selected { border-color: #4c8dff; box-shadow: 0 0 0 1px #4c8dff; }
.run .meta { opacity: .75; font-size: .85em; }
.dot { display: inline-block; width: .6em; height: .6em;
       border-radius: 50%; background: #999; margin-right: .4em; }
.dot.active { background: #2da44e; }
#graph { overflow: auto; border: 1px solid #8888; border-radius: .5rem; }
#graph svg { display: block; }
.node rect { fill: transparent; stroke: #888; }
.node.active rect { stroke: #2da44e; stroke-width: 3; }
.node.final rect { stroke-width: 2; }
.node text { fill: currentColor; font-size: 13px; }
.node .sub { font-size: 11px; opacity: .7; }
.edge { stroke: #888; fill: none; }
.edge.dynamic { stroke-dasharray: 5 4; }
.edge-label { fill: currentColor; font-size: 11px; opacity: .8; }
table { border-collapse: collapse; margin: .5rem 0; }
th, td { border: 1px solid #8888; padding: .25rem .5rem; text-align: left; }
.held { color: #2da44e; }
.missed { color: #d1242f; }
.unknown { border: 1px dashed #d1242f; border-radius: .5rem;
           padding: .6rem; }
"""

PAGE_JS = """
"use strict";
const runsEl = document.getElementById("runs");
const statusEl = document.getElementById("status");
const titleEl = document.getElementById("run-title");
const graphEl = document.getElementById("graph");
const cycleEl = document.getElementById("cycle");
let selected = null;

function el(tag, text, className) {
  const node = document.createElement(tag);
  if (text !== undefined) node.textContent = text;
  if (className) node.className = className;
  return node;
}

function svgEl(tag, attrs) {
  const node = document.createElementNS("http://www.w3.org/2000/svg", tag);
  for (const [key, value] of Object.entries(attrs || {})) {
    node.setAttribute(key, value);
  }
  return node;
}

async function getJson(path) {
  const response = await fetch(path);
  if (!response.ok) throw new Error(path + " " + response.status);
  return response.json();
}

function renderRuns(runs) {
  runsEl.replaceChildren();
  if (!runs.length) {
    runsEl.append(el("p", "No executions yet. Report one with on_cycle."));
    return;
  }
  if (!selected || !runs.some((run) => run.run_id === selected)) {
    const active = runs.find((run) => run.active);
    selected = (active || runs[0]).run_id;
  }
  for (const run of runs) {
    const button = el("button", undefined, "run");
    if (run.run_id === selected) button.classList.add("selected");
    const head = el("div");
    const dot = el("span", undefined, run.active ? "dot active" : "dot");
    head.append(dot, el("strong", run.machine));
    const state = run.last_observed || "unknown";
    const meta = el("div",
      (run.active ? "active" : "ended") + " - " + state + " - " +
      run.cycle_count + " cycles", "meta");
    button.append(head, meta);
    button.addEventListener("click", () => { selected = run.run_id; refresh(); });
    runsEl.append(button);
  }
}

function layout(states, edges) {
  const names = states.map((state) => state.name);
  const incoming = new Map(names.map((name) => [name, 0]));
  const outgoing = new Map(names.map((name) => [name, []]));
  for (const edge of edges) {
    if (!incoming.has(edge.source) || !incoming.has(edge.target)) continue;
    if (edge.source === edge.target) continue;
    incoming.set(edge.target, incoming.get(edge.target) + 1);
    outgoing.get(edge.source).push(edge.target);
  }
  const layer = new Map();
  const queue = names.filter((name) => incoming.get(name) === 0);
  for (const name of queue) layer.set(name, 0);
  while (queue.length) {
    const name = queue.shift();
    for (const target of outgoing.get(name)) {
      const next = layer.get(name) + 1;
      if (!layer.has(target) || layer.get(target) < next) {
        if (next <= names.length) {
          layer.set(target, next);
          queue.push(target);
        }
      }
    }
  }
  let deepest = Math.max(0, ...layer.values());
  for (const name of names) {
    if (!layer.has(name)) layer.set(name, ++deepest);
  }
  const rows = new Map();
  const pos = new Map();
  for (const name of names) {
    const col = layer.get(name);
    const row = rows.get(col) || 0;
    rows.set(col, row + 1);
    pos.set(name, { x: 20 + col * 215, y: 20 + row * 92 });
  }
  const width = 40 + (deepest + 1) * 215;
  const height = 40 + Math.max(1, ...rows.values()) * 92;
  return { pos, width, height };
}

function renderGraph(detail, latest) {
  graphEl.replaceChildren();
  const snapshot = detail.snapshot || { states: [], declared_edges: [] };
  const states = snapshot.states || [];
  if (!states.length) {
    graphEl.append(el("p", "No declared graph reported yet."));
    return;
  }
  const labels = new Map();
  for (const state of states) {
    for (const [target, label] of Object.entries(state.transitions || {})) {
      if (label) labels.set(state.name + "->" + target, label);
    }
  }
  const edges = [];
  for (const edge of snapshot.declared_edges || []) {
    edges.push({ ...edge, dynamic: false,
                 label: labels.get(edge.source + "->" + edge.target) || "" });
  }
  for (const edge of detail.dynamic_edges || []) {
    edges.push({ ...edge, dynamic: true,
                 label: "dynamic x" + edge.count });
  }
  const { pos, width, height } = layout(states, edges);
  const svg = svgEl("svg", { width, height, role: "img" });
  const defs = svgEl("defs");
  const marker = svgEl("marker", { id: "arrow", viewBox: "0 0 10 10",
    refX: 9, refY: 5, markerWidth: 7, markerHeight: 7,
    orient: "auto-start-reverse" });
  const tip = svgEl("path", { d: "M 0 0 L 10 5 L 0 10 z", fill: "#888" });
  marker.append(tip);
  defs.append(marker);
  svg.append(defs);
  const nodeW = 165, nodeH = 56;
  for (const edge of edges) {
    const from = pos.get(edge.source), to = pos.get(edge.target);
    if (!from || !to) continue;
    let path;
    if (edge.source === edge.target) {
      const x = from.x + nodeW / 2, y = from.y;
      path = "M " + x + " " + y + " C " + (x - 34) + " " + (y - 38) +
             ", " + (x + 34) + " " + (y - 38) + ", " + (x + 8) + " " + y;
    } else {
      path = "M " + (from.x + nodeW) + " " + (from.y + nodeH / 2) +
             " L " + to.x + " " + (to.y + nodeH / 2);
    }
    svg.append(svgEl("path", { d: path,
      class: edge.dynamic ? "edge dynamic" : "edge",
      "marker-end": "url(#arrow)" }));
    if (edge.label) {
      const text = svgEl("text", {
        x: (from.x + to.x + nodeW) / 2,
        y: (from.y + to.y) / 2 + nodeH / 2 - 6,
        "text-anchor": "middle", class: "edge-label" });
      text.textContent = edge.label;
      svg.append(text);
    }
  }
  const observed = latest ? latest.cycle.observed : null;
  for (const state of states) {
    const at = pos.get(state.name);
    const group = svgEl("g", { class: "node" +
      (state.name === observed ? " active" : "") +
      (state.final ? " final" : "") });
    group.append(svgEl("rect", { x: at.x, y: at.y, width: nodeW,
      height: nodeH, rx: 10 }));
    const title = svgEl("text", { x: at.x + 10, y: at.y + 23 });
    title.textContent = state.label || state.name;
    const sub = svgEl("text", { x: at.x + 10, y: at.y + 42, class: "sub" });
    const bits = [state.name];
    if (state.priority) bits.push("priority " + state.priority);
    if (state.final) bits.push("final");
    if (state.handoff) bits.push("handoff");
    sub.textContent = bits.join(" - ");
    group.append(title, sub);
    svg.append(group);
  }
  graphEl.append(svg);
}

function nearMisses(detail, cycle) {
  const limit = (detail.snapshot || {}).near_miss_max_missing ?? 1;
  const found = [];
  if (!limit) return found;
  for (const [state, evidence] of Object.entries(cycle.evidence || {})) {
    const checks = Object.entries(evidence);
    const held = checks.filter(([, value]) => value).length;
    const missing = checks.filter(([, value]) => !value)
                          .map(([label]) => label);
    if (held >= 1 && missing.length >= 1 && missing.length <= limit) {
      found.push({ state, missing });
    }
  }
  found.sort((a, b) => a.missing.length - b.missing.length);
  return found;
}

function table(rows) {
  const node = el("table");
  for (const [left, right, className] of rows) {
    const row = el("tr");
    row.append(el("td", left), el("td", right, className));
    node.append(row);
  }
  return node;
}

function renderCycle(detail) {
  cycleEl.replaceChildren();
  const cycles = detail.cycles || [];
  const latest = cycles[cycles.length - 1];
  if (!latest) {
    cycleEl.append(el("p", "No cycles reported yet."));
    return;
  }
  const cycle = latest.cycle;
  cycleEl.append(el("h3", "Current cycle"));
  if (!cycle.observed) {
    const box = el("div", undefined, "unknown");
    box.append(el("strong", "Unknown: no state confirmed."));
    const misses = nearMisses(detail, cycle);
    if (misses.length) {
      const list = el("ul");
      for (const miss of misses) {
        list.append(el("li", miss.state + " missing: " +
                             miss.missing.join(", ")));
      }
      box.append(el("p", "Near misses:"), list);
    }
    cycleEl.append(box);
  }
  cycleEl.append(table([
    ["observed", cycle.observed || "unknown"],
    ["candidates", (cycle.candidates || []).join(", ") || "none"],
    ["expected", (cycle.expected || []).join(", ") || "none"],
    ["outcome", cycle.outcome || "no action"],
    ["cycle", String(cycle.cycle) + " (seq " + latest.seq + ")"],
    ["act ms", cycle.act_ms === null ? "-" : cycle.act_ms.toFixed(2)],
    ["dropped", String(detail.dropped || 0)],
  ]));
  const evidenceRows = [];
  for (const [state, evidence] of Object.entries(cycle.evidence || {})) {
    for (const [label, held] of Object.entries(evidence)) {
      evidenceRows.push([state + ": " + label, held ? "held" : "missed",
                         held ? "held" : "missed"]);
    }
  }
  if (evidenceRows.length) {
    cycleEl.append(el("h3", "Evidence"), table(evidenceRows));
  }
  const detectRows = Object.entries(cycle.detect_ms || {})
    .map(([state, ms]) => [state, ms.toFixed(2) + " ms"]);
  if (detectRows.length) {
    cycleEl.append(el("h3", "Detector time"), table(detectRows));
  }
  const errorRows = Object.entries(cycle.detector_errors || {});
  if (errorRows.length) {
    cycleEl.append(el("h3", "Detector errors"), table(errorRows));
  }
}

async function refresh() {
  try {
    const data = await getJson("/api/runs");
    renderRuns(data.runs);
    statusEl.textContent = data.runs.length + " execution(s), " +
      data.runs.filter((run) => run.active).length + " active.";
    if (!selected) return;
    const detail = await getJson("/api/runs/" + encodeURIComponent(selected));
    titleEl.textContent = detail.machine + " - " +
      (detail.active ? "active" : "ended");
    const cycles = detail.cycles || [];
    renderGraph(detail, cycles[cycles.length - 1]);
    renderCycle(detail);
  } catch (error) {
    statusEl.textContent = "Dashboard data unavailable: " + error.message;
  }
}

refresh();
setInterval(refresh, 1000);
"""
