"""Dashboard page in Chromium, through Playwright."""

from playwright.sync_api import sync_playwright

from expect_observe import Anomaly, Expect, Finished, Machine, State
from expect_observe_dashboard import DashboardReporter, DashboardServer


class Form(State):
    name = "form"
    label = "Form"
    checks = ("form shown",)
    transitions = {"sent": "submit"}

    def detect(self, world):
        return {"form shown": world["stage"] == "form"}

    def act(self, world, ctx):
        world["stage"] = "sent"
        return Expect("sent")


class Sent(State):
    name = "sent"
    label = "Sent"
    final = True

    def detect(self, world):
        return world["stage"] == "sent"


def report_demo(server: DashboardServer) -> None:
    machine = Machine("demo", states=[Form(), Sent()], poll=0)
    reporter = DashboardReporter(machine, url=server.url)
    result = machine.run(
        {"stage": "form"},
        {},
    )
    assert isinstance(result, Finished)
    assert reporter.close(timeout=5)


def test_empty_dashboard_page() -> None:
    with DashboardServer(port=0) as server, sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page()
        page.goto(server.url)
        page.get_by_text("Waiting for executions.").wait_for()
        page.get_by_text("No executions yet.").wait_for()
        page.get_by_text("No graph reported yet.").wait_for()
        browser.close()


def test_derived_label_renders_in_dashboard() -> None:
    class HTTPResponse(State):
        final = True

        def detect(self, world):
            return True

    with DashboardServer(port=0) as server, sync_playwright() as playwright:
        machine = Machine("derived", states=[HTTPResponse()], poll=0)
        reporter = DashboardReporter(machine, url=server.url)
        assert machine.run({}, {}) == Finished("http_response")
        assert reporter.close(timeout=5)
        browser = playwright.chromium.launch()
        page = browser.new_page()
        page.goto(server.url)
        page.get_by_role("heading", name="derived").wait_for()
        assert page.locator(".evidence-group.observed h4").inner_text() == (
            "HTTP Response"
        )
        assert (
            page.evaluate(
                """() => document.getElementById('graph')._cyreg.cy
                .getElementById('state:http_response').data('label')"""
            )
            == "HTTP Response\nfinal"
        )
        browser.close()


def test_reported_run_and_cycle_timeline() -> None:
    with DashboardServer(port=0) as server, sync_playwright() as playwright:
        report_demo(server)
        browser = playwright.chromium.launch()
        page = browser.new_page()
        errors: list[str] = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.goto(server.url)
        page.get_by_role("heading", name="demo").wait_for()
        page.get_by_role("heading", name="Observations").wait_for()
        page.locator("#graph canvas").first.wait_for()
        legend = page.locator(".legend")
        for name in (
            "State",
            "Current",
            "Previous",
            "Final",
            "Handoff",
            "Declared",
            "Last transition",
            "Dynamic",
            "Last dynamic",
            "Confirmed",
            "Unknown",
            "Ambiguous",
        ):
            legend.get_by_text(name, exact=True).wait_for()
        page.get_by_role("heading", name="Checks by state").wait_for()
        assert page.locator(".evidence-group.observed h4").inner_text() == "Sent"
        assert page.locator(".stat-value").first.inner_text() == "sent"
        page.get_by_role("button", name="seq 1 form").click()
        page.get_by_role("heading", name="Selected state").wait_for()
        assert page.locator(".stat-value").first.inner_text() == "form"
        page.get_by_role("button", name="Follow latest").click()
        page.get_by_role("heading", name="Current state").wait_for()
        assert page.locator(".stat-value").first.inner_text() == "sent"
        before = page.evaluate(
            """() => {
              const node = document.getElementById('graph')._cyreg.cy.nodes()[0];
              const point = node.renderedPosition();
              const box = document.getElementById('graph').getBoundingClientRect();
              return {x: point.x, y: point.y, left: box.left, top: box.top};
            }"""
        )
        page.mouse.move(before["left"] + before["x"], before["top"] + before["y"])
        page.mouse.down()
        page.mouse.move(
            before["left"] + before["x"] + 80,
            before["top"] + before["y"] + 36,
            steps=8,
        )
        page.mouse.up()
        page.wait_for_timeout(600)
        after = page.evaluate(
            """() => {
              const point = document.getElementById('graph')._cyreg.cy
                .nodes()[0].renderedPosition();
              return {x: point.x, y: point.y};
            }"""
        )
        assert abs(after["x"] - before["x"]) > 20
        frame = page.locator("#graph-frame")
        before_box = frame.bounding_box()
        assert before_box is not None
        handle = page.locator("#graph-resize")
        grip = handle.bounding_box()
        assert grip is not None
        page.mouse.move(grip["x"] + grip["width"] / 2, grip["y"] + grip["height"] / 2)
        page.mouse.down()
        page.mouse.move(
            grip["x"] + grip["width"] / 2,
            grip["y"] + grip["height"] / 2 + 80,
            steps=6,
        )
        page.mouse.up()
        after_box = frame.bounding_box()
        assert after_box is not None
        assert after_box["height"] > before_box["height"] + 40
        assert abs(after_box["width"] - before_box["width"]) < 2
        assert errors == []
        browser.close()


def _hover_marks(page) -> dict:
    return page.evaluate(
        """() => {
          const chip = [...document.querySelectorAll('.record-chip.peek')]
            .map(node => node.textContent.trim());
          const checks = [...document.querySelectorAll('.evidence-group.peek h4')]
            .map(node => node.textContent);
          const nodes = document.getElementById('graph')._cyreg.cy
            .nodes('.peek').map(node => node.id()).sort();
          return {chip, checks, nodes};
        }"""
    )


def test_hover_links_observation_checks_and_graph() -> None:
    with DashboardServer(port=0) as server, sync_playwright() as playwright:
        report_demo(server)
        browser = playwright.chromium.launch()
        page = browser.new_page()
        errors: list[str] = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.goto(server.url)
        page.get_by_role("heading", name="Observations").wait_for()
        page.get_by_role("button", name="seq 1 form").hover()
        page.wait_for_timeout(400)
        form = _hover_marks(page)
        assert form["chip"] == ["seq 1form"]
        assert "Form" in form["checks"]
        assert form["nodes"] == ["state:form"]
        page.locator(".evidence-group", has_text="Sent").hover()
        sent = _hover_marks(page)
        assert sent["chip"] == ["seq 2sent"]
        assert "Sent" in sent["checks"]
        assert sent["nodes"] == ["state:sent"]
        box = page.evaluate(
            """() => {
              const cy = document.getElementById('graph')._cyreg.cy;
              const pos = cy.getElementById('state:form').renderedPosition();
              const graph = document.getElementById('graph').getBoundingClientRect();
              return {x: graph.left + pos.x, y: graph.top + pos.y};
            }"""
        )
        page.mouse.move(box["x"], box["y"])
        page.wait_for_timeout(200)
        balloon = _hover_marks(page)
        assert balloon["chip"] == ["seq 1form"]
        assert "Form" in balloon["checks"]
        assert balloon["nodes"] == ["state:form"]
        page.mouse.move(0, 0)
        cleared = _hover_marks(page)
        assert cleared == {"chip": [], "checks": [], "nodes": []}
        assert errors == []
        browser.close()


def test_hover_marks_every_matching_observation_except_the_focused_chip() -> None:
    class Loop(State):
        name = "loop"
        label = "Loop"

        def detect(self, world):
            return True

        def act(self, world, ctx):
            return Expect("loop")

    with DashboardServer(port=0) as server, sync_playwright() as playwright:
        machine = Machine("loop", states=[Loop()], perpetual=True, poll=0, max_cycles=2)
        reporter = DashboardReporter(machine, url=server.url)
        try:
            machine.run(
                {},
                {},
            )
        except Anomaly as anomaly:
            assert anomaly.kind == "max_cycles"
        assert reporter.close(timeout=5)
        browser = playwright.chromium.launch()
        page = browser.new_page()
        errors: list[str] = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.goto(server.url)
        page.get_by_role("button", name="seq 1 loop").wait_for()
        page.get_by_role("button", name="seq 2 loop").wait_for()
        page.get_by_role("button", name="seq 1 loop").hover()
        page.wait_for_timeout(300)
        focused = _hover_marks(page)
        assert focused["chip"] == ["seq 1loop"]
        assert focused["checks"] == ["Loop"]
        assert focused["nodes"] == ["state:loop"]
        page.locator(".evidence-group", has_text="Loop").hover()
        page.wait_for_timeout(200)
        matched = _hover_marks(page)
        assert matched["chip"] == ["seq 1loop", "seq 2loop"]
        assert matched["checks"] == ["Loop"]
        assert matched["nodes"] == ["state:loop"]
        box = page.evaluate(
            """() => {
              const cy = document.getElementById('graph')._cyreg.cy;
              const pos = cy.getElementById('state:loop').renderedPosition();
              const graph = document.getElementById('graph').getBoundingClientRect();
              return {x: graph.left + pos.x, y: graph.top + pos.y};
            }"""
        )
        page.mouse.move(box["x"], box["y"])
        page.wait_for_timeout(200)
        balloon = _hover_marks(page)
        assert balloon["chip"] == ["seq 1loop", "seq 2loop"]
        assert balloon["checks"] == ["Loop"]
        assert balloon["nodes"] == ["state:loop"]
        assert errors == []
        browser.close()


def test_state_chip_click_survives_refresh() -> None:
    with DashboardServer(port=0) as server, sync_playwright() as playwright:
        report_demo(server)
        browser = playwright.chromium.launch()
        page = browser.new_page()
        errors: list[str] = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.goto(server.url)
        page.get_by_role("heading", name="demo").wait_for()
        chip = page.get_by_role("button", name="seq 1 form")
        chip.wait_for()
        box = chip.bounding_box()
        assert box is not None
        page.mouse.move(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
        page.mouse.down()
        page.wait_for_timeout(400)
        assert chip.bounding_box() is not None
        page.mouse.up()
        page.get_by_role("heading", name="Selected state").wait_for()
        assert page.locator(".stat-value").first.inner_text() == "form"
        assert errors == []
        browser.close()


def test_ambiguous_and_detector_error_are_named() -> None:
    class Left(State):
        name = "left"

        def detect(self, world):
            return {"shared": world["both"]}

    class Right(State):
        name = "right"

        def detect(self, world):
            return {"shared": world["both"]}

    class Watch(State):
        name = "watch"
        transitions = {"settled": "recovered"}

        def detect(self, world):
            if world["fault"]:
                world["fault"] = False
                raise RuntimeError("feed dropped")
            return {"feed up": True}

        def act(self, world, ctx):
            world["stage"] = "settled"
            return Expect("settled")

    class Settled(State):
        name = "settled"
        final = True

        def detect(self, world):
            return world["stage"] == "settled"

    with DashboardServer(port=0) as server, sync_playwright() as playwright:
        tie = Machine("tie", states=[Left(), Right()], perpetual=True, poll=0)
        tie_reporter = DashboardReporter(tie, url=server.url)
        try:
            tie.run(
                {"both": True},
                {},
            )
        except Anomaly as anomaly:
            assert anomaly.kind == "ambiguous"
        assert tie_reporter.close(timeout=5)

        watch = Machine(
            "watch", states=[Watch(), Settled()], unknown_grace_cycles=2, poll=0
        )
        watch_reporter = DashboardReporter(watch, url=server.url)
        watch.on_unknown(lambda episode: None)
        watch.run(
            {"fault": True, "stage": "watch"},
            {},
        )
        assert watch_reporter.close(timeout=5)

        browser = playwright.chromium.launch()
        page = browser.new_page(viewport={"width": 1440, "height": 900})
        errors: list[str] = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.goto(server.url)
        page.get_by_role("button", name="tie ambiguous").click()
        page.get_by_role("heading", name="tie").wait_for()
        page.reload()
        page.get_by_role("heading", name="tie").wait_for()
        chip_class = page.locator(".record-chip").first.get_attribute("class")
        assert chip_class is not None and "ambiguous" in chip_class
        tied = page.locator(".evidence-group.ambiguous h4")
        assert tied.all_inner_texts() == ["Left", "Right"]
        lit = page.evaluate(
            """() => document.getElementById('graph')._cyreg.cy
              .nodes('.ambiguous').map(node => node.id()).sort()"""
        )
        assert lit == ["state:left", "state:right"]
        page.get_by_role("button", name="watch settled").click()
        page.get_by_role("button", name="seq 1 unknown").click()
        selected = page.locator(".record-chip.selected").get_attribute("class")
        assert selected is not None and "unknown" in selected
        page.get_by_text("Detector error: RuntimeError").wait_for()
        assert errors == []
        browser.close()


def _graph_view(page) -> dict:
    return page.evaluate(
        """() => {
          const graph = document.getElementById('graph');
          const frame = document.getElementById('graph-frame');
          const cy = graph._cyreg.cy;
          const box = graph.getBoundingClientRect();
          const nodes = cy.nodes().map((node) => {
            const point = node.renderedPosition();
            const width = node.renderedWidth();
            const height = node.renderedHeight();
            return {
              id: node.id(),
              x: point.x,
              y: point.y,
              left: point.x - width / 2,
              right: point.x + width / 2,
              top: point.y - height / 2,
              bottom: point.y + height / 2,
            };
          });
          return {
            width: box.width,
            height: box.height,
            frameHeight: frame.getBoundingClientRect().height,
            zoom: cy.zoom(),
            pan: cy.pan(),
            nodes,
          };
        }"""
    )


def _assert_graph_fitted(view: dict) -> None:
    # The diagram fills the frame and sits in the middle of it.
    # The broken first paint left a tall empty frame with the nodes
    # on the bottom edge.
    assert view["nodes"]
    tops = [node["top"] for node in view["nodes"]]
    bottoms = [node["bottom"] for node in view["nodes"]]
    span = max(bottoms) - min(tops)
    assert span > view["height"] * 0.35
    centroid = sum(node["y"] for node in view["nodes"]) / len(view["nodes"])
    assert abs(centroid - view["height"] / 2) < 16
    for node in view["nodes"]:
        assert node["top"] >= 8
        assert node["bottom"] <= view["height"] - 8
        assert node["left"] >= -1
        assert node["right"] <= view["width"] + 1


def _wait_for_graph(page, count: int) -> None:
    page.wait_for_function(
        """(count) => {
          const root = document.getElementById('graph');
          const cy = root && root._cyreg && root._cyreg.cy;
          return Boolean(cy && cy.nodes().length >= count);
        }""",
        arg=count,
    )


def test_small_graph_is_fitted_on_first_paint() -> None:
    with DashboardServer(port=0) as server, sync_playwright() as playwright:
        report_demo(server)
        browser = playwright.chromium.launch()
        page = browser.new_page(viewport={"width": 1280, "height": 800})
        errors: list[str] = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.goto(server.url)
        _wait_for_graph(page, 2)
        first = _graph_view(page)
        _assert_graph_fitted(first)
        xs = {node["id"]: node["x"] for node in first["nodes"]}
        assert xs["state:form"] < xs["state:sent"] - 40
        assert first["frameHeight"] < 220
        page.wait_for_timeout(400)
        again = _graph_view(page)
        _assert_graph_fitted(again)
        assert abs(again["pan"]["x"] - first["pan"]["x"]) < 2
        assert abs(again["pan"]["y"] - first["pan"]["y"]) < 2
        assert errors == []
        browser.close()


def test_lower_node_stays_inside_a_branched_graph() -> None:
    class Start(State):
        name = "start"
        transitions = {"left": "left", "right": "right"}

        def detect(self, world):
            return world["stage"] == "start"

        def act(self, world, ctx):
            world["stage"] = "left"
            return Expect("left")

    class Left(State):
        name = "left"
        final = True

        def detect(self, world):
            return world["stage"] == "left"

    class Right(State):
        name = "right"

        def detect(self, world):
            return False

    with DashboardServer(port=0) as server, sync_playwright() as playwright:
        machine = Machine("branch", states=[Start(), Left(), Right()], poll=0)
        reporter = DashboardReporter(machine, url=server.url)
        result = machine.run(
            {"stage": "start"},
            {},
        )
        assert isinstance(result, Finished)
        assert reporter.close(timeout=5)
        browser = playwright.chromium.launch()
        page = browser.new_page(viewport={"width": 1280, "height": 800})
        errors: list[str] = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.goto(server.url)
        _wait_for_graph(page, 3)
        view = _graph_view(page)
        _assert_graph_fitted(view)
        xs = {node["id"]: node["x"] for node in view["nodes"]}
        assert xs["state:start"] < xs["state:left"] - 40
        assert abs(xs["state:left"] - xs["state:right"]) < 2
        assert errors == []
        browser.close()


def test_polling_keeps_pan_and_zoom() -> None:
    with DashboardServer(port=0) as server, sync_playwright() as playwright:
        report_demo(server)
        browser = playwright.chromium.launch()
        page = browser.new_page(viewport={"width": 1280, "height": 800})
        errors: list[str] = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.goto(server.url)
        _wait_for_graph(page, 2)
        before = _graph_view(page)
        _assert_graph_fitted(before)
        box = page.locator("#graph").bounding_box()
        assert box is not None
        page.mouse.move(box["x"] + box["width"] / 2, box["y"] + 8)
        page.mouse.down()
        page.mouse.move(
            box["x"] + box["width"] / 2 + 90,
            box["y"] + 28,
            steps=8,
        )
        page.mouse.up()
        page.mouse.wheel(0, 120)
        moved = _graph_view(page)
        assert abs(moved["pan"]["x"] - before["pan"]["x"]) > 20
        assert abs(moved["zoom"] - before["zoom"]) > 0.01
        page.wait_for_timeout(800)
        after = _graph_view(page)
        assert abs(after["pan"]["x"] - moved["pan"]["x"]) < 2
        assert abs(after["pan"]["y"] - moved["pan"]["y"]) < 2
        assert abs(after["zoom"] - moved["zoom"]) < 0.01
        assert errors == []
        browser.close()


def test_selecting_another_run_refits_the_graph() -> None:
    class Done(State):
        name = "done"
        label = "Done"
        final = True

        def detect(self, world):
            return True

    with DashboardServer(port=0) as server, sync_playwright() as playwright:
        report_demo(server)
        lone = Machine("lone", states=[Done()], poll=0)
        reporter = DashboardReporter(lone, url=server.url)
        result = lone.run(
            {},
            {},
        )
        assert isinstance(result, Finished)
        assert reporter.close(timeout=5)
        browser = playwright.chromium.launch()
        page = browser.new_page(viewport={"width": 1280, "height": 800})
        errors: list[str] = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.goto(server.url)
        page.get_by_role("heading", name="lone").wait_for()
        _wait_for_graph(page, 1)
        box = page.locator("#graph").bounding_box()
        assert box is not None
        page.mouse.move(box["x"] + 16, box["y"] + 8)
        page.mouse.down()
        page.mouse.move(box["x"] + 110, box["y"] + 28, steps=6)
        page.mouse.up()
        panned = _graph_view(page)
        page.get_by_role("button", name="demo sent").click()
        page.get_by_role("heading", name="demo").wait_for()
        _wait_for_graph(page, 2)
        page.wait_for_timeout(400)
        view = _graph_view(page)
        _assert_graph_fitted(view)
        xs = {node["id"]: node["x"] for node in view["nodes"]}
        assert xs["state:form"] < xs["state:sent"] - 40
        assert abs(view["pan"]["x"] - panned["pan"]["x"]) > 20
        assert errors == []
        browser.close()
