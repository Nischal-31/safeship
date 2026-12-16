.PHONY: help hooks venv test scan iac accounts bootstrap up down

REGION ?= us-east-1
account = $(shell aws sts get-caller-identity --profile safeship-$(1) --query Account --output text)

help: ## List targets
	@grep -E '^[a-z-]+:.*## ' $(MAKEFILE_LIST) | awk -F':.*## ' '{printf "  %-8s %s\n", $$1, $$2}'

hooks: ## Install the gitleaks pre-commit hook
	git config core.hooksPath .githooks

venv: ## Create .venv with every service's dev dependencies
	uv venv -q --allow-existing .venv
	for s in services/*/ infra/ scripts/; do uv pip install -q -p .venv -r $$s/requirements-dev.txt; done

test: ## Run the unit tests of the services, the CDK app and the scripts
	for s in services/*/ infra/ scripts/; do (cd $$s && $(CURDIR)/.venv/bin/pytest -q) || exit 1; done

scan: ## Run the local security scans (secrets, SAST, dependencies); every scan runs, then any failure fails
	@failed=""; \
	gitleaks git --log-opts=HEAD --redact --no-banner || failed="$$failed gitleaks"; \
	semgrep scan --config p/python --config policies/semgrep --exclude policies/semgrep --error --quiet --metrics off || failed="$$failed semgrep"; \
	semgrep --test --quiet policies/semgrep || failed="$$failed semgrep-rule-tests"; \
	trivy fs --scanners vuln --severity HIGH,CRITICAL --exit-code 1 . || failed="$$failed trivy"; \
	if [ -n "$$failed" ]; then echo "FAILED:$$failed"; exit 1; fi; echo "All scans passed"

iac: ## Synthesize the CDK app, then cfn-lint and cfn-guard every template
	cd infra && CDK_DEFAULT_ACCOUNT=111111111111 CDK_OUTDIR=cdk.out \
	  CDK_CONTEXT_JSON="$$(python3 -c 'import json; print(json.dumps(json.load(open("cdk.json"))["context"]))')" \
	  $(CURDIR)/.venv/bin/python app.py
	$(CURDIR)/.venv/bin/cfn-lint --non-zero-exit-code error infra/cdk.out/*.template.json
	cfn-guard test -r policies/guard/safeship.guard -t policies/guard/safeship_tests.yaml
	cfn-guard validate --show-summary fail -r policies/guard/safeship.guard $$(for t in infra/cdk.out/*.template.json; do printf -- '-d %s ' $$t; done)

accounts: ## Create the tooling, staging and production accounts (needs EMAIL_BASE)
	./scripts/create-accounts.sh

bootstrap: ## cdk bootstrap the 3 accounts; staging and production trust the tooling account
	cdk bootstrap --profile safeship-tooling aws://$(call account,tooling)/$(REGION)
	for env in staging prod; do \
	  cdk bootstrap --profile safeship-$$env --trust $(call account,tooling) \
	    --cloudformation-execution-policies arn:aws:iam::aws:policy/AdministratorAccess \
	    aws://$$(aws sts get-caller-identity --profile safeship-$$env --query Account --output text)/$(REGION) || exit 1; \
	done

up: ## Deploy the pipeline and stacks (Phase 1.6)
	@echo "Not built yet"; exit 1

down: ## Destroy the stacks (Phase 1.6)
	@echo "Not built yet"; exit 1
