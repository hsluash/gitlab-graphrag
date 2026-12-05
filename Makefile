.PHONY: install lint format test check probe

install:
	python -m pip install -e ".[dev]"

lint:
	ruff check .
	ruff format --check .

format:
	ruff check --fix .
	ruff format .

test:
	pytest

check: lint test

# M0 spike: list the tools of the configured GitLab MCP server.
probe:
	graphrag mcp-probe
