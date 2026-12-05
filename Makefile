IMAGE ?= bondengine:1.0.0
# Use docker from PATH; fall back to Docker Desktop's bundled CLI on macOS.
DOCKER ?= $(shell command -v docker 2>/dev/null || echo /Applications/Docker.app/Contents/Resources/bin/docker)
.DEFAULT_GOAL := help
.PHONY: help run local test test-thorough demo bench serve docker-serve clean

help: ## List targets
	@grep -E '^[a-z-]+:.*##' $(MAKEFILE_LIST) | awk -F':.*## ' '{printf "  make %-14s %s\n", $$1, $$2}'

run: ## ONE COMMAND: build the pinned image and run tests + demo + benchmarks in Docker
	$(DOCKER) build -t $(IMAGE) .
	$(DOCKER) run --rm -v "$(CURDIR)/out:/app/out" $(IMAGE)

local: ## Same end-to-end run without Docker (needs uv)
	uv sync --frozen
	uv run sh scripts/run_all.sh

test: ## Full test suite (derandomised Hypothesis, 100 examples/property)
	uv run pytest

test-thorough: ## Soak: 1500 Hypothesis examples per property
	HYPOTHESIS_PROFILE=thorough uv run pytest

demo: ## Price the sample book and write out/report.json
	uv run bondengine demo

bench: ## Latency/throughput benchmarks -> out/bench.json
	uv run bondengine bench

serve: ## Browser workbench at http://127.0.0.1:8000 (REST API docs at /docs)
	uv run bondengine serve

docker-serve: ## Production image serving the workbench and REST API on :8000
	$(DOCKER) build --target runtime -t $(IMAGE)-runtime .
	$(DOCKER) run --rm -p 8000:8000 $(IMAGE)-runtime

clean: ## Remove generated outputs
	rm -rf out .pytest_cache .hypothesis .coverage
