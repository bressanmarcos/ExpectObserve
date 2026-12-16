# Changelog

All notable changes to this project are documented here. The format
follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and
versions follow [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

- `priority` on a state: only the ordering matters, negatives
  allowed and no value special. The highest priority wins the tie
  over the screen underneath before history and expectation,
  crossing priority levels dispenses with declared edges in
  strict mode while moving within a level does not, and states
  above the lowest level draw as dashed side nodes in diagrams.

## [0.1.0]

First public release.

- `get_runtime()`: a frozen snapshot of the running cycle that a
  state can read inside `detect()` and `act()`.
- Wildcard transitions: `transitions = {"*": "close"}` declares
  generic permission to reach any valid state in strict mode, while
  `Expect` keeps naming the intended destination.

- State machines that follow the observed state: every state confirms
  itself from evidence before the machine trusts it.
- `Expect`, `Stay`, and `Done` outcomes, with divergence raised as a
  named `Anomaly` instead of a silent guess.
- Named evidence through `Evidence`, `Detection`, and
  `ObservedEvidence`.
- Handoff states with `Paused`, `resume()`, and `on_handoff`.
- Transient unknown grace with `on_unknown` episodes.
- Perpetual machines and an async twin over a shared decision core.
- Diagrams generated from the code: Mermaid, DOT, and SVG.
- Tutorial documentation with runnable examples, including browser
  automation with Playwright or Selenium.
