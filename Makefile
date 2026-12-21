# ==============================================================================
# Tactical Edge Gateway - Developer & Automation Makefile
# ==============================================================================

SHELL := /bin/bash
.DEFAULT_GOAL := help

VENV ?= .venv
PYTHON ?= $(VENV)/bin/python3
PIP ?= $(VENV)/bin/pip

.PHONY: help venv install dev-install lint format test security pre-commit pre-commit-install clean keys docker-build zarf-package export-cds-bundle verify-cds-bundle offline-ci-sim compliance-validate lula-lint lula-validate demo atak-package atak-serve

help: ## Show available commands
	@grep -E '^[a-zA-Z_-]+:.*?## .*$$' $(MAKEFILE_LIST) | sort | awk 'BEGIN {FS = ":.*?## "}; {printf "\033[36m%-20s\033[0m %s\n", $$1, $$2}'

$(VENV)/bin/activate:
	python3 -m venv $(VENV)
	$(PIP) install --upgrade pip setuptools wheel

venv: $(VENV)/bin/activate ## Create Python virtual environment

install: venv ## Install project dependencies
	$(PIP) install -e .

dev-install: venv ## Install project dependencies in editable mode with development tools
	$(PIP) install -e ".[dev]"
	@if command -v pre-commit >/dev/null 2>&1; then \
		pre-commit install; \
	fi

lint: venv ## Run flake8 and code formatting checks
	$(VENV)/bin/flake8 src tests scripts
	$(VENV)/bin/black --check src tests scripts
	$(VENV)/bin/isort --check-only src tests scripts

format: venv ## Automatically format code using black and isort
	$(VENV)/bin/black src tests scripts
	$(VENV)/bin/isort src tests scripts

test: venv ## Run unit and integration tests with coverage
	$(VENV)/bin/pytest tests/

pre-commit: ## Run all pre-commit hooks against the codebase
	pre-commit run --all-files

pre-commit-install: ## Install pre-commit git hooks
	pre-commit install

security: ## Run local SAST, secret, and vulnerability security checks
	@echo "==> Running Bandit SAST scan..."
	$(VENV)/bin/bandit -c pyproject.toml -r src
	@echo "==> Running Pip-Audit dependency vulnerability check..."
	$(VENV)/bin/pip-audit
	@echo "==> Running Trivy filesystem and secret scan..."
	@if command -v trivy >/dev/null 2>&1; then \
		trivy fs --scanners vuln,secret,misconfig .; \
	else \
		echo "Trivy CLI not found in PATH. Skipping Trivy scan."; \
	fi

keys: ## Generate deterministic cryptographic host and service keys for edge testing
	@python3 scripts/generate-deterministic-keys.py --seed "tactical-edge-gateway-lab-seed"

docker-build: ## Build lightweight OCI container image
	docker build -t tactical-edge-gateway:latest .

zarf-package: ## Build declarative air-gapped Zarf package
	@if command -v zarf >/dev/null 2>&1; then \
		zarf package create packages/zarf --confirm --output packages/zarf; \
	else \
		echo "Zarf CLI not found in PATH. Please install zarf to package for air-gap."; \
	fi

export-cds-bundle: ## Export signed Low-Side -> High-Side CDS build bundle (git bundle, wheelhouse, SBOM, Trivy)
	@./scripts/export-cds-bundle.sh $(ARGS)

verify-cds-bundle: ## Verify CDS bundle signature, SHA-256 manifest, SBOM, and zero-CRITICAL CVE gate
	@./scripts/verify-cds-bundle.sh $(ARGS)

offline-ci-sim: venv ## Run headless MAVLink/ROS2 DIL simulation and emit JUnit XML artifact
	$(PYTHON) scripts/run-e2e-simulation.py --headless --duration 3.0 --outage-start 0.8 --outage-duration 1.0 --rate 10.0 --tak-port 0 --junit-xml dist/hil-junit.xml $(ARGS)

compliance-validate: venv ## Validate Kyverno v1.20 CEL STIG compliance and emit MITRE SAF HDF + DISA .ckl evidence
	@./scripts/validate-kyverno-compliance.sh $(ARGS)

lula-lint: ## [Legacy] Lint OSCAL Component Definition against upstream schema
	@if command -v lula >/dev/null 2>&1; then \
		lula tools lint -f compliance/lula/oscal-component.yaml; \
	else \
		echo "Lula CLI not found in PATH. Please install lula to lint OSCAL definitions."; \
	fi

lula-validate: ## Run automated Lula OSCAL compliance assessment
	@./scripts/validate-lula-compliance.sh

demo: venv ## Run interactive end-to-end mission simulation with simulated RF blackout
	$(PYTHON) scripts/run-e2e-simulation.py $(ARGS)

atak-package: venv ## Build custom ATAK mission package (.zip and .pref) with auto-discovered or specified IP
	$(PYTHON) scripts/build-atak-package.py $(ARGS)

atak-serve: venv ## Build custom ATAK mission package and serve over HTTP for direct mobile download
	$(PYTHON) scripts/build-atak-package.py --serve $(ARGS)

clean: ## Clean build, test, and temporary cache artifacts
	rm -rf build/ dist/ *.egg-info .pytest_cache/ .coverage htmlcov/
	find . -type d -name "__pycache__" -exec rm -rf {} +
	find . -type f -name "*.pyc" -delete
