"use strict";

const runsEl = document.getElementById("runs");
const statusEl = document.getElementById("status");
const titleEl = document.getElementById("run-title");
const graphEl = document.getElementById("graph");
const graphFrameEl = document.getElementById("graph-frame");
const graphResizeEl = document.getElementById("graph-resize");
const graphEmptyEl = document.getElementById("graph-empty");
const recordEl = document.getElementById("record");

const MIN_ZOOM = 0.78;
const MAX_ZOOM = 1.15;
const REFRESH_MS = 250;
const SWITCH_MS = 180;
const SELECTED_KEY = "expect-observe-dashboard.selected";
const GRAPH_HEIGHT_KEY = "expect-observe-dashboard.graph-height";
// Node box in the stylesheet. Content height falls back to these
// when the renderer has not measured a bounding box yet.
const NODE_WIDTH = 140;
const NODE_HEIGHT = 52;
// Inset so wrapped labels stay inside the node border.
const LABEL_INSET = 16;
// Left-to-right column layout, in model pixels.
const COLUMN_GAP = 240;
const ROW_GAP = 120;
// Horizontal slack kept when choosing how many columns fit on a row,
// so a wrapped row does not sit on the frame edge.
const LAYOUT_GUTTER = 48;
// Padding passed to cytoscape fit, in rendered pixels. The frame
// height includes it so nodes clear the resize grip.
const FIT_PADDING = 28;
// Extra rendered pixels so a fractional zoom does not clip a border.
const FIT_SLACK = 2;
// Viewport space held back when the user drags the frame taller:
// header, title, and footer, so the readout stays reachable.
const GRAPH_DRAG_CHROME = 128;

const state = {
  graph: null,
  selected: null,
  selectedSeq: null,
  graphSig: "",
  runsSig: "",
  recordSig: "",
  userView: false,
  heightPinned: false,
  pendingFit: false,
  fitting: false,
  dragging: false,
  pointerHold: null,
  detail: null,
  refreshing: false,
  refreshQueued: false,
  sizedRun: null,
  sizeAnim: 0,
  pointer: null,
  hoverNames: null,
  hoverChip: null,
};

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

function cssVar(name) {
  return getComputedStyle(document.documentElement).getPropertyValue(name).trim();
}

function tint(base, accent, amount) {
  const channels = (value) => [0, 2, 4].map((index) =>
    parseInt(value.slice(index + 1, index + 3), 16));
  const mixed = channels(base).map((channel, index) =>
    Math.round(channel + (channels(accent)[index] - channel) * amount));
  return "#" + mixed.map((channel) => channel.toString(16).padStart(2, "0")).join("");
}

function stateLabel(record) {
  if (record.observed) return record.observed;
  return tiedStates(record).length > 1 ? "ambiguous" : "unknown";
}

function tiedStates(record) {
  // candidates comes from the observation; a reporter fed only
  // on_cycle sends matched alone, which then stands in for the tie.
  return record.candidates || record.matched || [];
}

function stateKind(record) {
  return record.observed ? "confirmed" : stateLabel(record);
}

function runKind(run) {
  if (run.last_observed) return "confirmed";
  return run.last_label === "ambiguous" ? "ambiguous" : "unknown";
}

function runSummary(run) {
  return run.last_label || run.last_observed || "unknown";
}

function latestRecord(detail) {
  const records = detail.records || [];
  return records.length ? records[records.length - 1] : null;
}

function currentEnvelope(detail) {
  const records = detail.records || [];
  if (!records.length) return null;
  if (state.selectedSeq === null) return latestRecord(detail);
  return records.find((item) => item.seq === state.selectedSeq) || latestRecord(detail);
}

function previousObserved(detail, envelope) {
  const records = detail.records || [];
  const index = records.findIndex((item) => item.seq === envelope.seq);
  if (index < 1) return null;
  let expected = envelope.seq - 1;
  for (let cursor = index - 1; cursor >= 0; cursor -= 1) {
    if (records[cursor].seq !== expected) return null;
    const observed = records[cursor].record.observed;
    if (observed) return observed;
    expected -= 1;
  }
  return null;
}

function lastMove(detail, envelope) {
  if (!envelope) return null;
  if (envelope === latestRecord(detail) && detail.last_transition) {
    return detail.last_transition;
  }
  const source = previousObserved(detail, envelope);
  const target = envelope.record.observed;
  if (source && target && source !== target) return { source, target };
  return null;
}

function tiedNames(record) {
  return stateKind(record) === "ambiguous"
    ? new Set(tiedStates(record))
    : new Set();
}

function runsSignature(runs) {
  return (state.selected || "") + "|" + runs.map((run) => [
    run.run_id,
    run.machine,
    runSummary(run),
    run.active ? "1" : "0",
  ].join(":")).join("|");
}

function rememberedRun() {
  try {
    return localStorage.getItem(SELECTED_KEY);
  } catch (error) {
    return null;
  }
}

function rememberRun(runId) {
  try {
    if (runId) localStorage.setItem(SELECTED_KEY, runId);
    else localStorage.removeItem(SELECTED_KEY);
  } catch (error) {
    return;
  }
}

function selectDefaultRun(runs) {
  if (state.selected && runs.some((run) => run.run_id === state.selected)) return;
  const remembered = rememberedRun();
  const kept = runs.find((run) => run.run_id === remembered);
  state.selected = (kept || runs.find((run) => run.active) || runs[0]).run_id;
  state.selectedSeq = null;
  rememberRun(state.selected);
}

function selectRun(runId) {
  state.selected = runId;
  state.selectedSeq = null;
  rememberRun(runId);
  refresh();
}

function renderRuns(runs) {
  if (!runs.length) {
    state.runsSig = "";
    state.selected = null;
    runsEl.replaceChildren(el("p", "No executions yet.", "meta"));
    return;
  }
  selectDefaultRun(runs);
  const signature = runsSignature(runs);
  const buttons = runsEl.querySelectorAll("button.run");
  if (signature === state.runsSig && buttons.length === runs.length) return;
  if (state.pointerHold === runsEl && buttons.length) return;
  state.runsSig = signature;
  runsEl.replaceChildren();
  for (const run of runs) runsEl.append(runButton(run));
}

function runButton(run) {
  const button = el("button", undefined, "run");
  button.type = "button";
  if (run.run_id === state.selected) button.classList.add("selected");
  button.append(el("span", undefined, run.active ? "dot active" : "dot"));
  button.append(el("strong", run.machine));
  button.append(el("span", runSummary(run), "meta " + runKind(run)));
  button.addEventListener("click", () => selectRun(run.run_id));
  return button;
}

function graphStyle() {
  const ink = cssVar("--ink");
  const node = cssVar("--node");
  const edge = cssVar("--edge");
  const plate = cssVar("--plate");
  const ok = cssVar("--ok");
  const prev = cssVar("--prev");
  const dyn = cssVar("--dyn");
  const amb = cssVar("--amb");
  const mono = cssVar("--mono");
  return [
    { selector: "node", style: {
      shape: "round-rectangle", width: NODE_WIDTH, height: NODE_HEIGHT,
      label: "data(label)", "text-wrap": "wrap",
      "text-max-width": (NODE_WIDTH - LABEL_INSET) + "px",
      "text-valign": "center", "font-family": mono, "font-size": "11px",
      color: ink, "background-color": node, "border-color": edge,
      "border-width": 1.5,
    } },
    markedNode("node.previous", prev, node),
    markedNode("node.active", ok, node),
    markedNode("node.ambiguous", amb, node),
    { selector: "node.handoff", style: { "border-style": "dashed" } },
    { selector: "node.final", style: { "border-style": "double", "border-width": 4 } },
    { selector: "edge", style: {
      width: 1.6, "line-color": edge, "target-arrow-color": edge,
      "target-arrow-shape": "triangle", "curve-style": "bezier",
      "control-point-step-size": 56, label: "data(label)",
      "font-family": mono, "font-size": "9px", color: ink,
      "text-rotation": "none", "text-wrap": "wrap", "text-max-width": "88px",
      "text-background-color": plate, "text-background-opacity": 0.92,
      "text-background-padding": "2px",
    } },
    { selector: "edge.dynamic", style: {
      width: 2, "line-style": "dashed", "line-color": dyn, "target-arrow-color": dyn,
    } },
    { selector: "edge.last-transition", style: {
      width: 3.4, "line-color": prev, "target-arrow-color": prev,
    } },
    { selector: "edge.dynamic.last-transition", style: {
      width: 3.4, "line-style": "dashed", "line-color": dyn,
      "target-arrow-color": dyn,
    } },
    { selector: "node.peek", style: {
      "underlay-color": ink,
      "underlay-opacity": 0.28,
      "underlay-padding": 8,
      "underlay-shape": "round-rectangle",
    } },
  ];
}

function markedNode(selector, color, node) {
  return { selector, style: {
    "border-color": color,
    "border-width": 3,
    "font-weight": 600,
    "background-color": tint(node, color, 0.18),
  } };
}

function stateDepths(states, edges) {
  const names = new Set(states.map((item) => item.name));
  const next = new Map(states.map((item) => [item.name, []]));
  const incoming = new Set();
  for (const edge of edges) {
    if (!names.has(edge.source) || !names.has(edge.target)) continue;
    next.get(edge.source).push(edge.target);
    if (edge.source !== edge.target) incoming.add(edge.target);
  }
  const queue = states.map((item) => item.name)
    .filter((name) => !incoming.has(name))
    .map((name) => [name, 0]);
  if (!queue.length && states.length) queue.push([states[0].name, 0]);
  const found = new Map();
  while (queue.length) {
    const [name, depth] = queue.shift();
    if (found.has(name)) continue;
    found.set(name, depth);
    for (const target of next.get(name) || []) queue.push([target, depth + 1]);
  }
  let extra = Math.max(0, ...found.values());
  for (const item of states) {
    if (!found.has(item.name)) found.set(item.name, ++extra);
  }
  return found;
}

function declaredEdges(detail) {
  const edges = [];
  for (const edge of (detail.snapshot || {}).transitions || []) {
    if (edge.target !== "*") edges.push({ ...edge, dynamic: false });
  }
  for (const edge of detail.dynamic_edges || []) {
    edges.push({ ...edge, label: "dynamic x" + edge.count, dynamic: true });
  }
  return edges;
}

function nodeClasses(item, observed, tied, move) {
  const classes = [];
  if (item.name === observed) classes.push("active");
  else if (tied.has(item.name)) classes.push("ambiguous");
  else if (move && item.name === move.source) classes.push("previous");
  if (item.final) classes.push("final");
  if (item.handoff) classes.push("handoff");
  return classes.join(" ");
}

function nodeLabel(item) {
  const bits = [];
  if (item.final) bits.push("final");
  if (item.handoff) bits.push("handoff");
  const name = item.label || item.name;
  return bits.length ? name + "\n" + bits.join(" · ") : name;
}

function graphElements(detail, envelope) {
  const snapshot = detail.snapshot || { states: [], transitions: [] };
  const states = snapshot.states || [];
  const names = new Set(states.map((item) => item.name));
  const move = lastMove(detail, envelope);
  const record = envelope ? envelope.record : null;
  const observed = record ? record.observed : null;
  const tied = record ? tiedNames(record) : new Set();
  const edges = declaredEdges(detail);
  const depth = stateDepths(states, edges);
  const elements = states.map((item) => ({
    data: {
      id: "state:" + item.name,
      label: nodeLabel(item),
      depth: depth.get(item.name) || 0,
    },
    classes: nodeClasses(item, observed, tied, move),
  }));
  let drewMove = false;
  edges.forEach((edge, index) => {
    if (!names.has(edge.source) || !names.has(edge.target)) return;
    const classes = [];
    if (edge.dynamic) classes.push("dynamic");
    if (move && edge.source === move.source && edge.target === move.target) {
      classes.push("last-transition");
      drewMove = true;
    }
    elements.push({
      data: {
        id: "edge:" + index,
        source: "state:" + edge.source,
        target: "state:" + edge.target,
        label: edge.label || "",
      },
      classes: classes.join(" "),
    });
  });
  if (move && !drewMove && names.has(move.source) && names.has(move.target)) {
    elements.push({
      data: {
        id: "edge:last-transition",
        source: "state:" + move.source,
        target: "state:" + move.target,
      },
      classes: "last-transition",
    });
  }
  return { states, elements };
}

function layoutGraph() {
  const columns = new Map();
  state.graph.nodes().forEach((node) => {
    const depth = node.data("depth") || 0;
    if (!columns.has(depth)) columns.set(depth, []);
    columns.get(depth).push(node);
  });
  const depths = [...columns.keys()].sort((a, b) => a - b);
  const natural = depths.length * COLUMN_GAP;
  const available = Math.max(graphEl.clientWidth - LAYOUT_GUTTER, COLUMN_GAP);
  const perRow = natural <= available / MIN_ZOOM
    ? depths.length
    : Math.max(1, Math.floor(available / COLUMN_GAP));
  let y = 0;
  for (let start = 0; start < depths.length; start += perRow) {
    const band = depths.slice(start, start + perRow);
    const tallest = Math.max(...band.map((depth) => columns.get(depth).length));
    band.forEach((depth, column) => {
      const group = columns.get(depth);
      group.forEach((node, row) => {
        node.position({
          x: column * COLUMN_GAP,
          y: y + (row - (group.length - 1) / 2) * ROW_GAP,
        });
      });
    });
    y += tallest * ROW_GAP;
  }
}

function fitGraph() {
  if (!state.graph || graphEl.hidden) return;
  state.fitting = true;
  state.graph.resize();
  state.graph.fit(undefined, FIT_PADDING);
  if (state.graph.zoom() > MAX_ZOOM) {
    state.graph.zoom(MAX_ZOOM);
    state.graph.center();
  } else if (state.graph.zoom() < MIN_ZOOM) {
    state.graph.zoom(MIN_ZOOM);
    const active = state.graph.nodes(".active");
    if (active.length) state.graph.center(active);
    else state.graph.center();
  }
  state.fitting = false;
}

function graphContentHeight() {
  const box = state.graph.elements().boundingBox();
  const spanH = Number.isFinite(box.h) && box.h > 0 ? box.h : NODE_HEIGHT;
  const spanW = Number.isFinite(box.w) && box.w > 0 ? box.w : NODE_WIDTH;
  const available = graphEl.clientWidth - 2 * FIT_PADDING;
  const widthFit = available > 0 ? available / spanW : MAX_ZOOM;
  const zoom = Math.min(MAX_ZOOM, Math.max(MIN_ZOOM, widthFit));
  return Math.ceil(spanH * zoom + 2 * FIT_PADDING + FIT_SLACK);
}

function sizeGraphToContent() {
  if (!state.graph || graphEl.hidden || state.graph.elements().empty()) return;
  const next = Math.max(graphHeightBounds().min, graphContentHeight());
  graphFrameEl.style.flex = "0 0 auto";
  graphFrameEl.style.height = next + "px";
  state.graph.resize();
}

function placeGraph() {
  layoutGraph();
  if (!state.heightPinned) sizeGraphToContent();
}

function settleGraph() {
  if (!state.pendingFit || state.dragging) return;
  if (!state.graph || graphEl.hidden || state.userView) {
    state.pendingFit = false;
    return;
  }
  // Resize while the frame height settles emits pan. That is not
  // a user gesture, so it must not stick as a custom view.
  state.fitting = true;
  // The frame height and the page scrollbar affect each other.
  // The second pass sees the width the first height settled on.
  placeGraph();
  placeGraph();
  state.fitting = false;
  fitGraph();
  state.pendingFit = false;
}

function graphSignature(elements) {
  // Selected execution plus states and edges. A poll that only
  // restyles the current node, or updates an edge label, leaves
  // this unchanged, so pan and zoom stay. A different execution,
  // or a new state or edge, fits the diagram again.
  return state.selected + "|" + elements.map((item) => {
    const data = item.data;
    return [data.id, data.source || "", data.target || ""].join(":");
  }).join("|");
}

function syncElements(elements) {
  const ids = new Set(elements.map((item) => item.data.id));
  state.graph.elements().forEach((item) => {
    if (!ids.has(item.id())) item.remove();
  });
  for (const item of elements) {
    const existing = state.graph.getElementById(item.data.id);
    if (existing.nonempty()) {
      existing.data(item.data);
      existing.classes(item.classes || "");
    } else {
      state.graph.add(item);
    }
  }
}

function ensureGraph() {
  if (state.graph) return;
  state.graph = cytoscape({ container: graphEl, style: graphStyle() });
  state.graph.on("zoom pan", () => {
    if (!state.fitting) state.userView = true;
  });
  state.graph.on("grab", "node", () => { state.dragging = true; });
  state.graph.on("free", "node", () => { state.dragging = false; });
  state.graph.on("mouseover", "node", (event) => {
    setHover([event.target.id().slice("state:".length)]);
  });
  state.graph.on("mouseout", "node", () => { syncHoverFromPointer(); });
}

function clearGraph() {
  if (state.graph) state.graph.destroy();
  state.graph = null;
  state.graphSig = "";
  state.pendingFit = false;
  state.dragging = false;
  graphEl.hidden = true;
  graphFrameEl.hidden = true;
  graphEmptyEl.hidden = false;
}

function renderGraph(detail, envelope) {
  const { states, elements } = graphElements(detail, envelope);
  if (!states.length) {
    clearGraph();
    return;
  }
  graphEl.hidden = false;
  graphFrameEl.hidden = false;
  graphEmptyEl.hidden = true;
  applyStoredGraphHeight();
  ensureGraph();
  if (state.dragging) return;
  const signature = graphSignature(elements);
  if (signature === state.graphSig && state.graph.nodes().length) {
    syncElements(elements);
    applyHover();
    return;
  }
  const keep = state.userView && signature === state.graphSig;
  const zoom = keep ? state.graph.zoom() : null;
  const pan = keep ? state.graph.pan() : null;
  state.graph.elements().remove();
  state.graph.add(elements);
  layoutGraph();
  if (keep && zoom !== null && pan) {
    state.fitting = true;
    state.graph.zoom(zoom);
    state.graph.pan(pan);
    state.fitting = false;
    state.pendingFit = false;
  } else {
    state.userView = false;
    // Fitted by settleGraph() after the record section is in the
    // document. Fitting here would use the frame from before that
    // section takes its height, which leaves nodes on the bottom edge.
    state.pendingFit = true;
  }
  state.graphSig = signature;
  applyHover();
}

function visibleChecks(record, name, checks) {
  const entries = Object.entries(checks);
  if (name === record.observed || !record.observed) return entries;
  return entries.filter(([, passed]) => !passed);
}

function checkTable(entries) {
  const table = el("table", undefined, "checks");
  for (const [label, passed] of entries) {
    const row = el("tr");
    row.append(
      el("td", label),
      el("td", passed ? "held" : "missed", passed ? "held" : "missed"),
    );
    table.append(row);
  }
  return table;
}

function checkGroup(record, name, labels, tied) {
  const checks = (record.evidence || {})[name] || {};
  const observed = name === record.observed;
  const error = (record.detector_errors || {})[name];
  const shown = visibleChecks(record, name, checks);
  if (!observed && record.observed && !shown.length && !error) return null;
  const group = el("section", undefined, "evidence-group");
  group.dataset.state = name;
  if (observed) group.classList.add("observed");
  else if (tied.has(name)) group.classList.add("ambiguous");
  const head = el("div", undefined, "evidence-head");
  head.append(el("h4", labels.get(name) || name));
  const ms = (record.detect_ms || {})[name];
  if (ms !== undefined) head.append(el("span", ms.toFixed(2) + " ms", "detector-time"));
  group.append(head);
  if (shown.length) group.append(checkTable(shown));
  if (error) group.append(el("p", "Detector error: " + error, "detector-error"));
  return group;
}

function renderChecks(detail, record) {
  const groups = el("div", undefined, "evidence-groups");
  const labels = new Map(((detail.snapshot || {}).states || []).map(
    (item) => [item.name, item.label || item.name]));
  const evidence = record.evidence || {};
  const errors = record.detector_errors || {};
  const names = [...new Set([...Object.keys(evidence), ...Object.keys(errors)])];
  const tied = tiedNames(record);
  for (const name of names) {
    const group = checkGroup(record, name, labels, tied);
    if (group) groups.append(group);
  }
  return groups.childElementCount ? groups : null;
}

function recordSignature(detail, envelope) {
  const chips = (detail.records || []).map((item) => [
    item.seq,
    item.record.phase || "",
    stateLabel(item.record),
  ].join(":")).join(",");
  return [
    state.selected || "",
    state.selectedSeq === null ? "" : String(state.selectedSeq),
    envelope ? String(envelope.seq) : "",
    chips,
    envelope ? JSON.stringify(envelope.record) : "",
  ].join("|");
}

function followLatest() {
  state.selectedSeq = null;
  showSelection();
  refresh();
}

function selectRecord(seq) {
  state.selectedSeq = seq;
  showSelection();
  refresh();
}

function hoverNames(record) {
  if (record.observed) return [record.observed];
  if (stateKind(record) === "ambiguous") return [...tiedStates(record)];
  return [];
}

function setHover(names, chipSeq) {
  state.hoverNames = names && names.length ? new Set(names) : null;
  state.hoverChip = chipSeq == null ? null : chipSeq;
  applyHover();
}

function clearHover() {
  if (state.hoverNames === null && state.hoverChip === null) return;
  state.hoverNames = null;
  state.hoverChip = null;
  applyHover();
}

function applyHover() {
  const names = state.hoverNames;
  const onlyChip = state.hoverChip !== null;
  for (const chip of recordEl.querySelectorAll(".record-chip")) {
    const chipNames = (chip.dataset.states || "").split(",").filter(Boolean);
    const focused = onlyChip && String(state.hoverChip) === chip.dataset.seq;
    const matched = !onlyChip
      && Boolean(names && chipNames.some((name) => names.has(name)));
    chip.classList.toggle("peek", focused || matched);
  }
  for (const group of recordEl.querySelectorAll(".evidence-group")) {
    group.classList.toggle("peek", Boolean(names && names.has(group.dataset.state)));
  }
  if (!state.graph) return;
  state.graph.nodes().removeClass("peek");
  if (!names) return;
  for (const name of names) {
    const node = state.graph.getElementById("state:" + name);
    if (node.nonempty()) node.addClass("peek");
  }
}

function syncHoverFromPointer() {
  if (!state.pointer) {
    clearHover();
    return;
  }
  const target = document.elementFromPoint(state.pointer.x, state.pointer.y);
  const chip = target && target.closest(".record-chip");
  if (chip && recordEl.contains(chip)) {
    const names = (chip.dataset.states || "").split(",").filter(Boolean);
    setHover(names, Number(chip.dataset.seq));
    return;
  }
  const group = target && target.closest(".evidence-group");
  if (group && recordEl.contains(group) && group.dataset.state) {
    setHover([group.dataset.state]);
    return;
  }
  if (target && graphEl.contains(target) && state.graph) {
    const box = graphEl.getBoundingClientRect();
    const x = state.pointer.x - box.left;
    const y = state.pointer.y - box.top;
    const node = state.graph.nodes().filter((item) => {
      const pos = item.renderedPosition();
      return Math.abs(x - pos.x) <= item.renderedWidth() / 2
        && Math.abs(y - pos.y) <= item.renderedHeight() / 2;
    })[0];
    if (node) {
      setHover([node.id().slice("state:".length)]);
      return;
    }
  }
  clearHover();
}

function observationChip(item, envelope) {
  const chip = el("button", undefined, "record-chip " + stateKind(item.record));
  chip.type = "button";
  chip.dataset.seq = String(item.seq);
  const names = hoverNames(item.record);
  if (names.length) chip.dataset.states = names.join(",");
  if (item.seq === envelope.seq) chip.classList.add("selected");
  chip.append(el("span", "seq " + item.seq), el("strong", stateLabel(item.record)));
  chip.title = "seq " + item.seq + " " + stateLabel(item.record);
  chip.addEventListener("click", () => selectRecord(item.seq));
  return chip;
}

function renderObservations(detail, envelope) {
  const head = el("div", undefined, "record-head");
  head.append(el("h3", "Observations"));
  const follow = el(
    "button",
    state.selectedSeq === null ? "Following latest" : "Follow latest",
    "follow" + (state.selectedSeq === null ? " on" : ""),
  );
  follow.type = "button";
  follow.addEventListener("click", followLatest);
  head.append(follow);
  recordEl.append(head);
  const timeline = el("div", undefined, "record-timeline");
  for (const item of detail.records || []) {
    timeline.append(observationChip(item, envelope));
  }
  recordEl.append(timeline);
}

function readoutRows(record) {
  return [
    ["observed", stateLabel(record)],
    ["expected", (record.expected || []).join(", ") || "none"],
    ["outcome", record.phase === "observed"
      ? (record.outcome || "pending")
      : (record.outcome || "no action")],
    ["cycle", String(record.cycle)],
  ];
}

function renderReadout(record) {
  recordEl.append(el("h3", state.selectedSeq === null ? "Current state" : "Selected state"));
  if (!record.observed) {
    const kind = stateLabel(record);
    recordEl.append(el(
      "p",
      kind === "ambiguous"
        ? "Ambiguous: " + tiedStates(record).join(", ") + "."
        : "Unknown: no state confirmed.",
      kind === "ambiguous" ? "ambiguous" : "unknown",
    ));
  }
  const stats = el("div", undefined, "stats");
  for (const [label, value] of readoutRows(record)) {
    const card = el("div", undefined, "stat");
    const shown = el("strong", value, "stat-value");
    if (label === "observed") shown.classList.add(stateKind(record));
    card.append(el("span", label), shown);
    stats.append(card);
  }
  recordEl.append(stats);
}

function renderRecord(detail, envelope) {
  const signature = recordSignature(detail, envelope);
  if (signature === state.recordSig && recordEl.childElementCount) return;
  if (state.pointerHold === recordEl && recordEl.childElementCount) return;
  state.recordSig = signature;
  recordEl.replaceChildren();
  if (!envelope) {
    recordEl.append(el("p", "No observations yet.", "meta"));
    return;
  }
  renderObservations(detail, envelope);
  renderReadout(envelope.record);
  const groups = renderChecks(detail, envelope.record);
  if (groups) recordEl.append(el("h3", "Checks by state"), groups);
  equalizeObservations();
  equalizeChecks();
  syncHoverFromPointer();
}

function equalizeObservations() {
  const chips = [...recordEl.querySelectorAll(".record-chip")];
  if (!chips.length) return;
  for (const chip of chips) {
    chip.style.width = "";
    chip.style.height = "";
  }
  const limit = recordEl.clientWidth || Infinity;
  const widest = Math.min(
    limit,
    Math.ceil(Math.max(...chips.map((chip) => chip.offsetWidth))),
  );
  for (const chip of chips) chip.style.width = widest + "px";
  const tallest = Math.ceil(Math.max(...chips.map((chip) => chip.offsetHeight)));
  for (const chip of chips) chip.style.height = tallest + "px";
}

function equalizeChecks() {
  const cards = [...recordEl.querySelectorAll(".evidence-group")];
  if (!cards.length) return;
  for (const card of cards) card.style.minHeight = "";
  const tallest = Math.ceil(Math.max(...cards.map((card) => card.offsetHeight)));
  for (const card of cards) card.style.minHeight = tallest + "px";
}

function showEmpty() {
  titleEl.textContent = "No execution selected";
  state.detail = null;
  state.recordSig = "";
  recordEl.replaceChildren();
}

function statusText(runs) {
  if (!runs.length) return "Waiting for executions.";
  const active = runs.filter((run) => run.active).length;
  return runs.length + " executions, " + active + " active";
}

function captureSwitch() {
  return {
    record: recordEl.getBoundingClientRect().height,
    zoom: state.graph && !graphEl.hidden ? state.graph.zoom() : null,
    pan: state.graph && !graphEl.hidden ? { ...state.graph.pan() } : null,
  };
}

async function loadSelectedRun() {
  const runId = state.selected;
  const detail = await getJson("/api/runs/" + encodeURIComponent(runId));
  if (state.selected !== runId) {
    state.refreshQueued = true;
    return;
  }
  state.detail = detail;
  titleEl.textContent = detail.machine;
  const envelope = currentEnvelope(detail);
  const switching = state.sizedRun !== null && state.sizedRun !== runId;
  const before = switching ? captureSwitch() : null;
  renderGraph(detail, envelope);
  renderRecord(detail, envelope);
  settleGraph();
  state.sizedRun = runId;
  if (before) smoothSwitch(before);
}

async function refresh() {
  if (state.refreshing) {
    state.refreshQueued = true;
    return;
  }
  state.refreshing = true;
  try {
    const data = await getJson("/api/runs");
    renderRuns(data.runs);
    statusEl.textContent = statusText(data.runs);
    if (!state.selected) showEmpty();
    else await loadSelectedRun();
  } catch (error) {
    statusEl.textContent = "Dashboard data unavailable: " + error.message;
  } finally {
    state.refreshing = false;
    if (state.refreshQueued) {
      state.refreshQueued = false;
      refresh();
    }
  }
}

function clearSize(node) {
  node.style.flex = "";
  node.style.flexBasis = "";
  node.style.overflow = "";
}

function viewChanged(before, zoom, pan) {
  if (!state.graph || before.zoom === null || !before.pan || zoom === null) return false;
  return Math.abs(zoom - before.zoom) >= 0.01
    || Math.abs(pan.x - before.pan.x) >= 1
    || Math.abs(pan.y - before.pan.y) >= 1;
}

function smoothSwitch(before) {
  if (matchMedia("(prefers-reduced-motion: reduce)").matches) return;
  const token = ++state.sizeAnim;
  clearSize(recordEl);
  const from = before.record;
  const to = recordEl.getBoundingClientRect().height;
  const sized = Math.abs(to - from) >= 4;
  if (sized) {
    recordEl.style.flex = "0 0 " + from + "px";
    recordEl.style.overflow = "hidden";
  }
  const zoomTo = state.graph && !graphEl.hidden ? state.graph.zoom() : null;
  const panTo = state.graph && !graphEl.hidden ? { ...state.graph.pan() } : null;
  const viewed = viewChanged(before, zoomTo, panTo);
  if (viewed) {
    state.fitting = true;
    state.graph.zoom(before.zoom);
    state.graph.pan(before.pan);
  }
  if (!sized && !viewed) return;
  const started = performance.now();
  const finish = () => {
    if (token !== state.sizeAnim) return;
    if (sized) clearSize(recordEl);
    state.fitting = false;
    if (state.graph && !graphEl.hidden) state.graph.resize();
  };
  const tick = () => {
    if (token !== state.sizeAnim) return;
    const t = Math.min(1, (performance.now() - started) / SWITCH_MS);
    const eased = 1 - (1 - t) * (1 - t);
    if (sized) recordEl.style.flexBasis = from + (to - from) * eased + "px";
    if (viewed) {
      state.graph.zoom(before.zoom + (zoomTo - before.zoom) * eased);
      state.graph.pan({
        x: before.pan.x + (panTo.x - before.pan.x) * eased,
        y: before.pan.y + (panTo.y - before.pan.y) * eased,
      });
    }
    if (state.graph && !graphEl.hidden) state.graph.resize();
    if (t < 1) setTimeout(tick, 16);
    else finish();
  };
  setTimeout(tick, 16);
  setTimeout(finish, SWITCH_MS + 80);
}

function showSelection() {
  if (!state.detail || state.detail.run_id !== state.selected) return;
  const envelope = currentEnvelope(state.detail);
  renderGraph(state.detail, envelope);
  renderRecord(state.detail, envelope);
  settleGraph();
}

function releaseHold() {
  state.pointerHold = null;
}

matchMedia("(prefers-color-scheme: dark)").addEventListener("change", () => {
  if (state.graph) state.graph.style(graphStyle());
  applyHover();
});
function graphHeightBounds() {
  const min = parseFloat(getComputedStyle(graphFrameEl).minHeight) || 0;
  const max = Math.max(min, window.innerHeight - GRAPH_DRAG_CHROME);
  return { min, max };
}

function clampGraphHeight(height) {
  const { min, max } = graphHeightBounds();
  return Math.min(max, Math.max(min, height));
}

function setGraphHeight(height, persist) {
  const next = clampGraphHeight(height);
  graphFrameEl.style.flex = "0 0 auto";
  graphFrameEl.style.height = next + "px";
  if (persist) {
    state.heightPinned = true;
    try {
      localStorage.setItem(GRAPH_HEIGHT_KEY, String(Math.round(next)));
    } catch (error) {
      // The dragged height still applies for this page when storage
      // is blocked. A later reload falls back to the diagram height.
    }
  }
  if (state.graph && !graphEl.hidden) {
    state.graph.resize();
    if (!state.userView) fitGraph();
  }
  return next;
}

function applyStoredGraphHeight() {
  if (graphFrameEl.style.height) return;
  let stored = null;
  try {
    stored = localStorage.getItem(GRAPH_HEIGHT_KEY);
  } catch (error) {
    stored = null;
  }
  const height = Number(stored);
  if (Number.isFinite(height) && height > 0) {
    state.heightPinned = true;
    setGraphHeight(height, false);
  }
}

function startGraphResize(event) {
  if (event.button !== undefined && event.button !== 0) return;
  event.preventDefault();
  // Pin immediately so a poll during the drag cannot snap the frame
  // back to the diagram height.
  state.heightPinned = true;
  const startY = event.clientY;
  const startH = graphFrameEl.getBoundingClientRect().height;
  try {
    graphResizeEl.setPointerCapture(event.pointerId);
  } catch (error) {
    // Window listeners still follow the drag.
  }
  const move = (next) => {
    setGraphHeight(startH + next.clientY - startY, false);
  };
  const stop = () => {
    window.removeEventListener("pointermove", move);
    window.removeEventListener("pointerup", stop);
    window.removeEventListener("pointercancel", stop);
    setGraphHeight(graphFrameEl.getBoundingClientRect().height, true);
  };
  window.addEventListener("pointermove", move);
  window.addEventListener("pointerup", stop);
  window.addEventListener("pointercancel", stop);
}

window.addEventListener("resize", () => {
  if (state.heightPinned && graphFrameEl.style.height) {
    setGraphHeight(graphFrameEl.getBoundingClientRect().height, false);
  } else if (state.graph && !graphEl.hidden && !state.dragging) {
    sizeGraphToContent();
  }
  fitGraph();
  equalizeObservations();
  equalizeChecks();
});
graphResizeEl.addEventListener("pointerdown", startGraphResize);
graphResizeEl.addEventListener("keydown", (event) => {
  if (event.key !== "ArrowUp" && event.key !== "ArrowDown") return;
  event.preventDefault();
  const step = event.key === "ArrowUp" ? -16 : 16;
  setGraphHeight(graphFrameEl.getBoundingClientRect().height + step, true);
});
document.addEventListener("pointermove", (event) => {
  state.pointer = { x: event.clientX, y: event.clientY };
  syncHoverFromPointer();
});
document.addEventListener("pointerleave", () => {
  state.pointer = null;
  clearHover();
});
document.addEventListener("pointerdown", (event) => {
  const target = event.target.closest("#runs, #record");
  if (target) state.pointerHold = target;
});
window.addEventListener("pointerup", releaseHold);
window.addEventListener("pointercancel", () => {
  releaseHold();
  refresh();
});

refresh();
setInterval(refresh, REFRESH_MS);
