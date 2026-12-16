.PHONY: help hooks venv test scan accounts up down

help: ## List targets
	@grep -E '^[a-z-]+:.*## ' $(MAKEFILE_LIST) | awk -F':.*## ' '{printf "  %-8s %s\n", $$1, $$2}'

hooks: ## Install the gitleaks pre-commit hook
	git config core.hooksPath .githooks

venv: ## Create .venv with every service's dev dependencies
	uv venv -q --allow-existing .venv
	for s in services/*/; do uv pip install -q -p .venv -r $$s/requirements-dev.txt; done

test: ## Run each service's unit tests
	for s in services/*/; do (cd $$s && ../../.venv/bin/pytest -q) || exit 1; done

scan: ## Run the local security scans (secrets, SAST, dependencies)
	gitleaks git --redact --no-banner
	semgrep scan --config auto --error --quiet
	trivy fs --scanners vuln --severity HIGH,CRITICAL --exit-code 1 .

accounts: ## Create the tooling, staging and production accounts (needs EMAIL_BASE)
	./scripts/create-accounts.sh

up: ## Deploy the pipeline and stacks (Phase 1.6)
	@echo "Not built yet"; exit 1

down: ## Destroy the stacks (Phase 1.6)
	@echo "Not built yet"; exit 1
