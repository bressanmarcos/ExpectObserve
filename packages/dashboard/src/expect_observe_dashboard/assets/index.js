"use strict";
const runsEl = document.getElementById("runs");
const statusEl = document.getElementById("status");
const titleEl = document.getElementById("run-title");
const graphEl = document.getElementById("graph");
const graphEmptyEl = document.getElementById("graph-empty");
let graph = null;
let graphSignature = null;
const cycleEl = document.getElementById("cycle");
let selected = null;

function el(tag, text, className) {
  const node = document.createElement(tag);
  if (text !== undefined) node.textContent = text;
  if (className) node.className = className;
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

function graphStyle() {
  const dark = window.matchMedia("(prefers-color-scheme: dark)").matches;
  const text = dark ? "#f0f6fc" : "#1f2328";
  const page = dark ? "#0d1117" : "#ffffff";
  const node = dark ? "#161b22" : "#ffffff";
  const border = dark ? "#8b949e" : "#6e7781";
  return [
    {
      selector: "node",
      style: {
        "shape": "round-rectangle",
        "width": "label",
        "height": "label",
        "padding": "14px",
        "label": "data(label)",
        "text-wrap": "wrap",
        "text-max-width": "190px",
        "text-valign": "center",
        "text-halign": "center",
        "font-size": "13px",
        "line-height": 1.35,
        "color": text,
        "background-color": node,
        "border-color": border,
        "border-width": 2,
      },
    },
    {
      selector: "node.priority-nonzero",
      style: { "border-color": dark ? "#bc8cff" : "#8250df" },
    },
    {
      selector: "node.handoff",
      style: { "border-style": "dashed" },
    },
    {
      selector: "node.final",
      style: { "border-style": "double", "border-width": 5 },
    },
    {
      selector: "node.active",
      style: {
        "background-color": dark ? "#123524" : "#dafbe1",
        "border-color": "#2da44e",
        "border-width": 4,
        "overlay-color": "#2da44e",
        "overlay-opacity": 0.14,
        "overlay-padding": "8px",
      },
    },
    {
      selector: "edge",
      style: {
        "width": 2,
        "line-color": border,
        "target-arrow-color": border,
        "target-arrow-shape": "triangle",
        "arrow-scale": 1.1,
        "curve-style": "bezier",
        "control-point-step-size": 56,
        "label": "data(label)",
        "font-size": "11px",
        "color": text,
        "text-background-color": page,
        "text-background-opacity": 0.94,
        "text-background-padding": "3px",
        "text-border-color": border,
        "text-border-opacity": 0.4,
        "text-border-width": 1,
        "text-rotation": "autorotate",
        "text-margin-y": -10,
        "text-wrap": "wrap",
        "text-max-width": "150px",
      },
    },
    {
      selector: "edge.dynamic",
      style: {
        "line-style": "dashed",
        "line-color": "#d29922",
        "target-arrow-color": "#d29922",
      },
    },
  ];
}

function graphElements(detail, latest) {
  const snapshot = detail.snapshot || { states: [], transitions: [] };
  const states = snapshot.states || [];
  const names = new Set(states.map((state) => state.name));
  const observed = latest ? latest.cycle.observed : null;
  const elements = [];
  const signature = [detail.run_id || ""];
  const edges = [];
  for (const edge of snapshot.transitions || []) {
    // The wildcard is generic permission, not a destination.
    if (edge.target === "*") continue;
    edges.push({ ...edge, dynamic: false, label: edge.label || "" });
  }
  for (const edge of detail.dynamic_edges || []) {
    edges.push({ ...edge, dynamic: true,
                 label: "dynamic x" + edge.count });
  }
  const depths = stateDepths(states, edges);
  for (const state of states) {
    const priority = state.priority ?? 0;
    const bits = [state.name, "priority " + priority];
    if (state.final) bits.push("final");
    if (state.handoff) bits.push("handoff");
    const classes = [];
    if (state.name === observed) classes.push("active");
    if (state.final) classes.push("final");
    if (state.handoff) classes.push("handoff");
    if (priority !== 0) classes.push("priority-nonzero");
    elements.push({
      data: {
        id: "state:" + state.name,
        label: (state.label || state.name) + "\n" + bits.join(" - "),
        priority,
        depth: depths.get(state.name) ?? 0,
      },
      classes: classes.join(" "),
    });
    signature.push(["state", state.name, state.label || "", priority,
                    Boolean(state.final), Boolean(state.handoff)]);
  }
  edges.forEach((edge, index) => {
    if (!names.has(edge.source) || !names.has(edge.target)) return;
    elements.push({
      data: {
        id: "edge:" + index,
        source: "state:" + edge.source,
        target: "state:" + edge.target,
        label: edge.label,
      },
      classes: edge.dynamic ? "dynamic" : "",
    });
    signature.push(["edge", edge.source, edge.target,
                    edge.dynamic ? "dynamic" : edge.label]);
  });
  return { states, elements, signature: JSON.stringify(signature) };
}


// Breadth-first depth from the states nothing points at, so the
// flow direction is known whatever the layout picks.
function stateDepths(states, edges) {
  const names = new Set(states.map((state) => state.name));
  const outgoing = new Map(states.map((state) => [state.name, []]));
  const incoming = new Set();
  for (const edge of edges) {
    if (!names.has(edge.source) || !names.has(edge.target)) continue;
    outgoing.get(edge.source).push(edge.target);
    if (edge.source !== edge.target) incoming.add(edge.target);
  }
  const roots = states.map((state) => state.name)
    .filter((name) => !incoming.has(name));
  const queue = (roots.length ? roots : states.slice(0, 1)
    .map((state) => state.name)).map((name) => [name, 0]);
  const depths = new Map();
  while (queue.length) {
    const [name, depth] = queue.shift();
    if (depths.has(name)) continue;
    depths.set(name, depth);
    for (const target of outgoing.get(name) || []) {
      queue.push([target, depth + 1]);
    }
  }
  let deepest = Math.max(0, ...depths.values());
  for (const state of states) {
    if (!depths.has(state.name)) depths.set(state.name, ++deepest);
  }
  return depths;
}

// Breadthfirst has no orientation option. If depth runs down the
// page instead of across it, swap the axes: flow reads left to
// right by default.
function orientLeftToRight() {
  const nodes = graph.nodes();
  if (nodes.length < 2) return;
  let depthX = 0;
  let depthY = 0;
  let depthMean = 0;
  let xMean = 0;
  let yMean = 0;
  nodes.forEach((node) => {
    depthMean += node.data("depth") || 0;
    xMean += node.position("x");
    yMean += node.position("y");
  });
  depthMean /= nodes.length;
  xMean /= nodes.length;
  yMean /= nodes.length;
  nodes.forEach((node) => {
    const depth = (node.data("depth") || 0) - depthMean;
    depthX += depth * (node.position("x") - xMean);
    depthY += depth * (node.position("y") - yMean);
  });
  if (Math.abs(depthY) <= Math.abs(depthX)) return;
  nodes.forEach((node) => {
    const { x, y } = node.position();
    node.position({ x: y, y: x });
  });
}

// Size the canvas to the graph instead of the viewport, then fit
// the whole graph with a margin: no giant empty canvas with the
// nodes small in a corner.
function fitGraph() {
  const box = graph.elements().boundingBox({ includeLabels: true });
  if (box.w > 0 && box.h > 0 && graphEl.clientWidth > 0) {
    const wanted = graphEl.clientWidth * box.h / box.w + 64;
    const height = Math.round(Math.min(560, Math.max(240, wanted)));
    graphEl.style.height = height + "px";
    graph.resize();
  }
  graph.fit(undefined, 32);
}

function renderGraph(detail, latest) {
  const { states, elements, signature } = graphElements(detail, latest);
  if (!states.length) {
    if (graph) graph.destroy();
    graph = null;
    graphSignature = null;
    graphEl.hidden = true;
    graphEmptyEl.hidden = false;
    return;
  }
  graphEl.hidden = false;
  graphEmptyEl.hidden = true;
  if (typeof cytoscape !== "function") {
    graphEmptyEl.hidden = false;
    graphEmptyEl.textContent = "Graph library unavailable.";
    return;
  }
  if (!graph) {
    graph = cytoscape({
      container: graphEl,
      elements,
      style: graphStyle(),
      layout: { name: "preset" },
      minZoom: 0.15,
      maxZoom: 1.75,
      wheelSensitivity: 0.2,
    });
    graphSignature = null;
  }
  if (signature !== graphSignature) {
    graph.elements().remove();
    graph.add(elements);
    graph.layout({
      name: "breadthfirst",
      directed: true,
      padding: 32,
      spacingFactor: 1.25,
      avoidOverlap: true,
      nodeDimensionsIncludeLabels: true,
      animate: false,
      fit: false,
    }).run();
    orientLeftToRight();
    fitGraph();
    graphSignature = signature;
    return;
  }
  // Same topology: refresh labels and the lit state in place, so
  // the one-second poll never resets layout, pan, or zoom.
  for (const element of elements) {
    const current = graph.getElementById(element.data.id);
    current.data("label", element.data.label);
    current.classes(element.classes || "");
  }
}

window.matchMedia("(prefers-color-scheme: dark)")
  .addEventListener("change", () => {
    if (graph) graph.style(graphStyle()).update();
  });
window.addEventListener("resize", () => {
  if (graph) graph.resize();
});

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
