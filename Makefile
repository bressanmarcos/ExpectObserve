UV ?= uv

.PHONY: sync check test lint format typecheck examples build dashboard

sync:
	$(UV) sync
	$(UV) run playwright install chromium

check: lint typecheck test

test:
	$(UV) run pytest

lint:
	$(UV) run ruff check .
	$(UV) run ruff format --check .

format:
	$(UV) run ruff format .
	$(UV) run ruff check --fix .

typecheck:
	$(UV) run ty check

examples:
	$(UV) run python examples/quickstart.py
	$(UV) run python examples/login_with_code.py
	$(UV) run python examples/confirmed_send.py
	$(UV) run python examples/form_submission.py
	$(UV) run python examples/long_running_watch.py
	$(UV) run python examples/robot_supervisor.py
	$(UV) run python examples/state_dependencies.py
	$(UV) run python examples/async_login.py
	$(UV) run python examples/desk_limits.py

build:
	$(UV) build --all-packages

dashboard:
	$(UV) run python -m expect_observe_dashboard
