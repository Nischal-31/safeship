.PHONY: help hooks scan up down

help: ## List targets
	@grep -E '^[a-z-]+:.*## ' $(MAKEFILE_LIST) | awk -F':.*## ' '{printf "  %-8s %s\n", $$1, $$2}'

hooks: ## Install the gitleaks pre-commit hook
	git config core.hooksPath .githooks

scan: ## Run the local security scans (secrets, SAST, dependencies)
	gitleaks git --redact --no-banner
	semgrep scan --config auto --error --quiet
	trivy fs --scanners vuln --severity HIGH,CRITICAL --exit-code 1 .

up: ## Deploy the pipeline and stacks (Phase 1.6)
	@echo "Not built yet"; exit 1

down: ## Destroy the stacks (Phase 1.6)
	@echo "Not built yet"; exit 1
