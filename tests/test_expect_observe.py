"""Offline tests for ExpectObserve, with a fake page and no browser."""

import pytest

from expect_observe import Anomaly, Done, Expect, Finished, Machine, Mode, State


class FakePage:
    def __init__(self, screen: str) -> None:
        self.screen = screen


class A(State):
    name = "a"
    transitions = {"b": ""}

    def detect(self, page):
        return page.screen in ("a", "ab")

    def act(self, page, ctx):
        page.screen = "b"
        return Expect("b")


class B(State):
    name = "b"
    transitions = {"c": ""}

    def detect(self, page):
        return page.screen in ("b", "ab")

    def act(self, page, ctx):
        page.screen = "c"
        return Expect("c")


class C(State):
    name = "c"
    final = True

    def detect(self, page):
        return page.screen == "c"


class X(State):
    name = "x"

    def detect(self, page):
        return page.screen == "x"

    def act(self, page, ctx):
        page.screen = "y"
        return Expect("y")


class Y(State):
    name = "y"
    final = True

    def detect(self, page):
        return page.screen == "y"


class Before(State):
    name = "before"
    transitions = {"after": ""}

    def detect(self, page, ctx=None):
        return page.screen == "screen" and not (ctx and ctx["done"])

    def act(self, page, ctx):
        ctx["done"] = True
        return Expect("after")


class After(State):
    name = "after"
    final = True

    def detect(self, page, ctx=None):
        return page.screen == "screen" and bool(ctx and ctx["done"])


def build(mode: Mode = "lenient") -> Machine:
    return Machine("demo", states=[A(), B(), C()], mode=mode)


def test_run_confirms_each_state() -> None:
    m = build()
    assert m.run(FakePage("a"), ctx=None, poll=0) == Finished("c")
    assert ("a", "b") in m.observed
    assert ("b", "c") in m.observed


def test_unknown_is_anomaly() -> None:
    m = build()
    with pytest.raises(Anomaly) as excinfo:
        m.infer(FakePage("zzz"))
    assert excinfo.value.kind == "unknown"


def test_ambiguous_without_history() -> None:
    m = build()
    with pytest.raises(Anomaly) as excinfo:
        m.infer(FakePage("ab"))
    assert excinfo.value.kind == "ambiguous"


def test_history_disambiguates() -> None:
    m = build()
    assert m.infer(FakePage("ab"), last="a", expected="b") == "b"


def test_observe_returns_the_observed_state() -> None:
    m = build()
    assert m.observe(FakePage("a")) == "a"
    assert m.observe(FakePage("ab"), last="a", expected="b") == "b"


def test_observe_and_infer_agree() -> None:
    # infer() stays as a compatibility alias of observe().
    m = build()
    for screen in ("a", "b", "c"):
        assert m.observe(FakePage(screen)) == m.infer(FakePage(screen))
    assert m.observe(FakePage("ab"), last="a", expected="b") == m.infer(
        FakePage("ab"), last="a", expected="b"
    )


def test_observe_unknown_and_ambiguous_are_anomalies() -> None:
    m = build()
    with pytest.raises(Anomaly) as excinfo:
        m.observe(FakePage("zzz"))
    assert excinfo.value.kind == "unknown"
    with pytest.raises(Anomaly) as excinfo:
        m.observe(FakePage("ab"))
    assert excinfo.value.kind == "ambiguous"


def test_dynamic_transition_recorded_and_drawn() -> None:
    m = Machine("dyn", states=[X(), Y()], mode="lenient")
    m.run(FakePage("x"), ctx=None, poll=0)
    assert m.observed[("x", "y")]["dynamic"]
    assert "x --> y : dynamic" in m.to_mermaid()
    assert "style=dashed" in m.to_dot()


def test_strict_rejects_undeclared() -> None:
    m = Machine("strict", states=[X(), Y()], mode="strict")
    with pytest.raises(Anomaly):
        m.run(FakePage("x"), ctx=None, poll=0)


def test_detect_with_ctx_is_mealy() -> None:
    # Same page, different state depending on the history in ctx.
    m = Machine("mealy", states=[Before(), After()])
    page = FakePage("screen")
    assert m.candidates(page, {"done": False}) == ["before"]
    assert m.run(page, {"done": False}, poll=0) == Finished("after")


def test_diagram_from_code() -> None:
    m = build()
    diagram = m.to_mermaid()
    assert "a --> b" in diagram
    assert "c --> [*]" in diagram
    assert "<svg" in m.to_svg()


def test_base_state_defaults_never_match_and_finish() -> None:
    state = State()
    assert state.detect(FakePage("a")) is False
    assert isinstance(state.act(FakePage("a"), None), Done)
