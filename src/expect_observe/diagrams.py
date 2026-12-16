"""Diagram rendering from declared and observed transitions.

Mermaid, DOT, and a dependency-free SVG, all deterministic and
built from the same edge sets: declared transitions solid, observed
undeclared ones dashed, unknown episodes as a dashed node. A
wildcard transition draws once, as a dashed edge to an "any state"
node, never as an edge to every state it permits. Priority is
only an ordering: states above the lowest priority present draw
as dashed side nodes, never with an edge to every state they can
interrupt or return to, and a transition crossing priority is
never dynamic.
"""

from html import escape

from expect_observe.state import (
    WILDCARD,
    _StateDefinition,
    crosses_priority,
    transition_allows,
    transition_label,
)
from expect_observe.store import _Store
from expect_observe.types import ObservedEntry, StateName


def edges(
    states: dict[StateName, _StateDefinition],
    observed: dict[tuple[StateName, StateName], ObservedEntry],
    expected: set[tuple[StateName, StateName]] | None = None,
) -> tuple[set[tuple[StateName, StateName]], set[tuple[StateName, StateName]]]:
    """Return declared and dynamic edges.

    Expected edges recorded from ``Expect`` and ``Stay`` outcomes
    join the declared set, so a branch expectation draws an edge to
    each destination and ``Stay`` draws its self-edge, even when the
    self-transition was never declared in ``transitions``. The
    wildcard is generic permission, not a destination, so it is not
    an edge here and never expands into one edge per state; the
    renderers draw it once against an "any state" node. An observed
    transition the wildcard permits is declared, not dynamic, and
    neither is one crossing priority, which needs no
    declared edge.

    Returns:
        A pair of edge sets: declared and expected transitions
        between real states, and observed transitions that were
        never declared.
    """
    static = {
        (s.name, t)
        for s in states.values()
        for t in s.transitions
        if t != WILDCARD and t in states
    }
    static |= expected or set()
    dynamic = {
        k
        for k, v in observed.items()
        if v.get("dynamic")
        and k[0] in states
        and not transition_allows(states[k[0]], k[1])
        and not crosses_priority(states, k[0], k[1])
    }
    return static, dynamic - static


def _higher_priority_states(
    states: dict[StateName, _StateDefinition],
) -> list[_StateDefinition]:
    """States above the lowest priority, in definition order.

    The lowest priority present is the comparison point, whatever
    its value, so shifting every priority changes no drawing.
    """
    if not states:
        return []
    lowest_priority = min(s.priority for s in states.values())
    return [s for s in states.values() if s.priority > lowest_priority]


def _uses_priority(states: dict[StateName, _StateDefinition]) -> bool:
    """Report whether more than one priority is present."""
    return len({s.priority for s in states.values()}) > 1


def _wildcard_sources(
    states: dict[StateName, _StateDefinition],
) -> list[StateName]:
    """States declaring generic permission, in definition order."""
    return [name for name, s in states.items() if WILDCARD in s.transitions]


def _any_state_ids(
    states: dict[StateName, _StateDefinition],
) -> dict[StateName, str]:
    """Diagram node id per wildcard source, colliding with nothing."""
    taken = set(states)
    ids: dict[StateName, str] = {}
    for src in _wildcard_sources(states):
        node = f"{src}_any"
        while node in taken:
            node += "_"
        taken.add(node)
        ids[src] = node
    return ids


def _edge_label(
    states: dict[StateName, _StateDefinition], src: StateName, dst: StateName
) -> str | None:
    """Label for a real edge: named wins, then the Stay self-edge."""
    if dst in states[src].transitions:
        return transition_label(states[src], dst)
    return "stay" if src == dst else None


def _dot_label(label: str) -> str:
    """Escape a label for a quoted DOT string."""
    return label.replace("\\", "\\\\").replace('"', '\\"')


def to_mermaid(
    name: str,
    states: dict[StateName, _StateDefinition],
    observed: dict[tuple[StateName, StateName], ObservedEntry],
    store: _Store,
    expected: set[tuple[StateName, StateName]] | None = None,
) -> str:
    """Render the machine as a Mermaid ``stateDiagram-v2``.

    Declared edges carry their labels, dynamic edges are annotated
    with their observed count, state labels and checks become
    aliases and notes, and final states point to ``[*]``.

    Returns:
        The diagram source.
    """
    static, dynamic = edges(states, observed, expected)
    lines = ["stateDiagram-v2"]
    for s in states.values():
        if s.label:
            lines.append(f'    state "{s.label}" as {s.name}')
        for check in s.checks:
            lines.append(f"    note right of {s.name}: {check}")
    higher_priority = _higher_priority_states(states)
    if higher_priority:
        lines.append("    classDef priority stroke-dasharray: 5 5")
        for s in higher_priority:
            lines.append(f"    class {s.name} priority")
        for s in states.values():
            lines.append(f"    note right of {s.name}: priority {s.priority}")
    for src, dst in sorted(static):
        label = _edge_label(states, src, dst)
        suffix = f" : {label}" if label else ""
        lines.append(f"    {src} --> {dst}{suffix}")
    for src, node in _any_state_ids(states).items():
        lines.append(f'    state "any state" as {node}')
        label = states[src].transitions[WILDCARD]
        suffix = f" : {label}" if label else ""
        lines.append(f"    {src} -.-> {node}{suffix}")
    for src, dst in sorted(dynamic - static):
        n = observed[(src, dst)]["count"]
        lines.append(f"    {src} --> {dst} : dynamic x{n}")
    if store.unknown_episodes:
        lines.append('    state "Unknown (observed)" as unknown_observed')
        for src in sorted(store.unknown_previous(states)):
            lines.append(f"    {src} -.-> unknown_observed : unknown")
    for s in states.values():
        if s.final:
            lines.append(f"    {s.name} --> [*]")
    return "\n".join(lines)


def to_dot(
    name: str,
    states: dict[StateName, _StateDefinition],
    observed: dict[tuple[StateName, StateName], ObservedEntry],
    store: _Store,
    expected: set[tuple[StateName, StateName]] | None = None,
) -> str:
    """Render the machine as a Graphviz DOT digraph.

    Final states are double circles and dynamic edges are dashed.

    Returns:
        The diagram source.
    """
    static, dynamic = edges(states, observed, expected)
    lines = [f'digraph "{name}" {{', "    rankdir=LR;"]
    higher_priority_names = {s.name for s in _higher_priority_states(states)}
    for s in states.values():
        if s.name in higher_priority_names:
            lines.append(
                f"    {s.name} [shape=box, style=dashed, "
                f'label="{_dot_label(s.label or s.name)} '
                f'(priority {s.priority})"];'
            )
            continue
        shape = "doublecircle" if s.final else "circle"
        if _uses_priority(states):
            lines.append(
                f"    {s.name} [shape={shape}, "
                f'label="{_dot_label(s.label or s.name)} '
                f'(priority {s.priority})"];'
            )
        else:
            lines.append(f"    {s.name} [shape={shape}];")
    for src, dst in sorted(static):
        label = _edge_label(states, src, dst)
        suffix = f' [label="{_dot_label(label)}"]' if label else ""
        lines.append(f"    {src} -> {dst}{suffix};")
    for src, node in _any_state_ids(states).items():
        lines.append(f'    {node} [shape=box, style=dashed, label="any state"];')
        label = states[src].transitions[WILDCARD] or "any state"
        lines.append(
            f'    {src} -> {node} [style=dashed, label="{_dot_label(label)}"];'
        )
    for src, dst in sorted(dynamic - static):
        lines.append(f'    {src} -> {dst} [style=dashed, label="dynamic"];')
    if store.unknown_episodes:
        lines.append(
            "    unknown_observed [shape=circle, style=dashed, "
            'label="unknown (observed)"];'
        )
        for src in sorted(store.unknown_previous(states)):
            lines.append(
                f'    {src} -> unknown_observed [style=dashed, label="unknown"];'
            )
    lines.append("}")
    return "\n".join(lines)


def to_svg(
    name: str,
    states: dict[StateName, _StateDefinition],
    observed: dict[tuple[StateName, StateName], ObservedEntry],
    store: _Store,
    expected: set[tuple[StateName, StateName]] | None = None,
) -> str:
    """Render the machine as a standalone SVG, no dependencies.

    Layout is deterministic: breadth-first layers starting from
    states with no incoming edge. Declared edges are solid, dynamic
    edges dashed with their observed count, and final states get a
    double border.

    Returns:
        The SVG document.
    """
    static, dynamic = edges(states, observed, expected)
    higher_priority = _higher_priority_states(states)
    higher_priority_names = {s.name for s in higher_priority}
    lowest_priority = {
        n: s for n, s in states.items() if n not in higher_priority_names
    }
    lowest_priority_edges = {
        (src, dst)
        for src, dst in static | dynamic
        if src in lowest_priority and dst in lowest_priority
    }
    layers = _layers(lowest_priority, lowest_priority_edges) if lowest_priority else []
    pos: dict[str, tuple[int, int]] = {}
    for depth, names in enumerate(layers):
        for i, name in enumerate(names):
            pos[name] = (110 + depth * 210, 90 + i * 110)
    # Higher-priority states sit in a dashed side column, never
    # wired to every state they can interrupt.
    for i, s in enumerate(higher_priority):
        pos[s.name] = (110 + len(layers) * 210, 90 + i * 110)
    any_ids = _any_state_ids(states)
    side_columns = (
        (1 if higher_priority else 0)
        + (1 if any_ids else 0)
        + (1 if store.unknown_episodes else 0)
    )
    width = 110 + (len(layers) + side_columns) * 210
    any_column = len(layers) + (1 if higher_priority else 0)
    for i, node in enumerate(any_ids.values()):
        pos[node] = (110 + any_column * 210, 90 + i * 110)
    if store.unknown_episodes:
        column = any_column + (1 if any_ids else 0)
        pos["unknown_observed"] = (110 + column * 210, 90)
    rows = max(
        [len(layer) for layer in layers]
        + [len(higher_priority), len(any_ids), 1 if store.unknown_episodes else 0]
    )
    height = 90 + rows * 110
    out = [
        f'<svg xmlns="http://www.w3.org/2000/svg" '
        f'viewBox="0 0 {width} {height}" font-family="sans-serif">',
        '<defs><marker id="arr" viewBox="0 0 10 10" refX="9" '
        'refY="5" markerWidth="7" markerHeight="7" '
        'orient="auto-start-reverse">'
        '<path d="M0,0 L10,5 L0,10 z" fill="#555"/></marker></defs>',
        f'<text x="30" y="36" font-size="20" font-weight="bold">{escape(name)}</text>',
    ]
    for src, dst in sorted(static):
        out.append(_svg_edge(pos, src, dst, label=_edge_label(states, src, dst)))
    for src, node in any_ids.items():
        label = states[src].transitions[WILDCARD] or "any state"
        out.append(_svg_edge(pos, src, node, dashed=True, label=label))
        x, y = pos[node]
        out.append(
            f'<rect x="{x - 60}" y="{y - 24}" width="120" '
            f'height="48" rx="14" fill="#fff8e1" stroke="#ef6c00" '
            f'stroke-width="2" stroke-dasharray="6,4"/>'
        )
        out.append(
            f'<text x="{x}" y="{y + 5}" font-size="14" '
            f'text-anchor="middle">any state</text>'
        )
    for src, dst in sorted(dynamic - static):
        n = observed[(src, dst)]["count"]
        out.append(_svg_edge(pos, src, dst, dashed=True, label=f"dynamic x{n}"))
    if store.unknown_episodes:
        for src in sorted(store.unknown_previous(states)):
            if src in pos:
                out.append(
                    _svg_edge(
                        pos,
                        src,
                        "unknown_observed",
                        dashed=True,
                        label="unknown",
                    )
                )
        x, y = pos["unknown_observed"]
        out.append(
            f'<rect x="{x - 85}" y="{y - 24}" width="170" '
            f'height="48" rx="14" fill="#fff8e1" stroke="#ef6c00" '
            f'stroke-width="2" stroke-dasharray="6,4"/>'
        )
        out.append(
            f'<text x="{x}" y="{y + 5}" font-size="14" '
            f'text-anchor="middle">Unknown (observed)</text>'
        )
    for name, s in states.items():
        x, y = pos[name]
        w = max(120, len(name) * 9 + 24)
        fill = "#e8f5e9" if s.final else "#e3f2fd"
        stroke = "#2e7d32" if s.final else "#1565c0"
        dash = ' stroke-dasharray="6,4"' if name in higher_priority_names else ""
        out.append(
            f'<rect x="{x - w // 2}" y="{y - 24}" width="{w}" '
            f'height="48" rx="14" fill="{fill}" '
            f'stroke="{stroke}" stroke-width="2"{dash}/>'
        )
        if s.final:
            out.append(
                f'<rect x="{x - w // 2 + 5}" y="{y - 19}" '
                f'width="{w - 10}" height="38" rx="10" '
                f'fill="none" stroke="{stroke}"/>'
            )
        out.append(
            f'<text x="{x}" y="{y + 5}" font-size="14" '
            f'text-anchor="middle">{escape(s.label or name)}</text>'
        )
        if _uses_priority(states):
            out.append(
                f'<text x="{x}" y="{y + 42}" font-size="10" '
                f'text-anchor="middle" fill="#666">'
                f"priority {s.priority}</text>"
            )
        check_offset = 57 if _uses_priority(states) else 42
        for i, check in enumerate(s.checks):
            out.append(
                f'<text x="{x}" y="{y + check_offset + i * 15}" '
                f'font-size="10" text-anchor="middle" '
                f'fill="#666">✓ {escape(check)}</text>'
            )
    out.append("</svg>")
    return "\n".join(out)


def _layers(
    states: dict[StateName, _StateDefinition],
    edges: set[tuple[StateName, StateName]],
) -> list[list[StateName]]:
    """Group states into breadth-first layers for the SVG layout."""
    incoming = {t for _, t in edges}
    roots = [n for n in states if n not in incoming] or [next(iter(states))]
    depth = dict.fromkeys(roots, 0)
    queue = list(roots)
    while queue:
        cur = queue.pop(0)
        for src, dst in edges:
            if src == cur and dst not in depth:
                depth[dst] = depth[cur] + 1
                queue.append(dst)
    for name in states:
        depth.setdefault(name, max(depth.values(), default=0) + 1)
    layers: list[list[StateName]] = []
    for name, d in depth.items():
        while len(layers) <= d:
            layers.append([])
        layers[d].append(name)
    return layers


def _svg_edge(
    pos: dict[str, tuple[int, int]],
    src: str,
    dst: str,
    dashed: bool = False,
    label: str | None = None,
) -> str:
    """Render one SVG edge between two positioned states."""
    x1, y1 = pos[src]
    x2, y2 = pos[dst]
    dash = ' stroke-dasharray="6,4"' if dashed else ""
    line = (
        f'<line x1="{x1 + 60}" y1="{y1}" x2="{x2 - 65}" y2="{y2}" '
        f'stroke="#555" stroke-width="1.6"{dash} '
        f'marker-end="url(#arr)"/>'
    )
    if label:
        line += (
            f'<text x="{(x1 + x2) // 2}" y="{(y1 + y2) // 2 - 6}" '
            f'font-size="11" text-anchor="middle" '
            f'fill="#555">{escape(label)}</text>'
        )
    return line
