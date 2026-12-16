# safeship

A secure, multi-account release pipeline on AWS. Code goes from a tooling account to staging and production only after security gates pass. Production deploys go out as a canary that rolls back on its own when CloudWatch alarms fire.

> Work in progress. This is Project 1 of a three-part DevSecOps portfolio.

## Planned flow

1. **Pull request checks (CodeBuild):** Gitleaks, Semgrep, Trivy and unit tests. Any failure blocks the merge.
2. **Build and sign (CodePipeline, tooling account):** Docker build, ECR scan with Inspector, CycloneDX SBOM, cfn-guard on CDK templates, Cosign signature with a KMS key.
3. **Deploy (CodeDeploy, cross-account):** blue/green to staging, then manual approval, then a 10% canary in production with alarm-based rollback.

## Stack

Python FastAPI services · AWS CDK (Python) · CodePipeline V2 · CodeBuild · CodeDeploy · ECS on Fargate · ECR · KMS · CodeArtifact · CloudWatch · X-Ray · EventBridge

## Repo layout

| Path | Contents |
|---|---|
| `services/` | FastAPI microservices and their Dockerfiles: `api` (public entry point), `orders` (SQLite store), `notifier` (becomes a Lambda function in 1.5) |
| `docker-compose.yml` | Runs the three services locally |
| `infra/` | AWS CDK app (Python): the GitHub connection and the pull request checks, deployed to the tooling account |
| `policies/` | Custom Semgrep rules with their tests; cfn-guard rules come in 1.3 |
| `buildspecs/` | CodeBuild buildspec files |
| `scripts/` | One-off setup, such as creating the AWS accounts |

## Accounts

| Account | OU | Role |
|---|---|---|
| management | root | AWS Organizations and IAM Identity Center only |
| safeship-tooling | Workloads/NonProd | CodeBuild, CodeArtifact and, from 1.3, the pipeline, ECR and KMS keys |
| safeship-staging | Workloads/NonProd | Staging stacks |
| safeship-production | Workloads/Prod | Production stacks |

`scripts/create-accounts.sh` (`make accounts`) creates the OUs and accounts, gives the SSO user admin access and sets a $20 monthly budget alert in each account. `make bootstrap` runs `cdk bootstrap` in all three, with staging and production trusting only the tooling account.

## Pull request checks

Every pull request runs [`buildspecs/pr-checks.yml`](buildspecs/pr-checks.yml) in CodeBuild in the tooling account, and the result is posted to GitHub as the `AWS CodeBuild us-east-1 (safeship-pr-checks)` status. Branch protection on `master` requires that status, for admins too.

| Gate | Tool | Fails on |
|---|---|---|
| Secrets | Gitleaks | Any secret in the branch's commit history |
| Code | Semgrep (`p/python` plus [`policies/semgrep`](policies/semgrep)) | Any finding, such as SQL built with string formatting |
| Dependencies | Trivy (filesystem) | HIGH or CRITICAL CVEs in `requirements.txt` files |
| Tests | pytest | Any failing test in the services or the CDK app |

How the build is kept trustworthy:

- **Only the owner's pull requests run.** The repo is public, so the webhook only triggers for PRs opened by the repo owner; a stranger's PR cannot run code with the build role.
- **No stored GitHub token.** CodeBuild reaches GitHub through an AWS CodeConnections GitHub App connection.
- **One package source.** pip installs only through a CodeArtifact repository that proxies public PyPI.
- **Pinned scanners.** Gitleaks and Trivy are downloaded at fixed versions and checked against their published SHA-256 checksums.
- **Scan before install.** Every scan runs before the PR's dependencies are installed, and every scan runs even after one fails, so the log names all failing gates.

[PR #5](https://github.com/Nischal-31/safeship/pull/5) is a permanent `vulnerable-demo` draft that plants a fake secret, a SQL injection and `requests==2.19.1`. Its check fails with `FAILED: gitleaks semgrep trivy` and GitHub blocks the merge. Never merge it.

## Local setup

```bash
make hooks   # gitleaks pre-commit hook
make venv    # one .venv with every service's dev dependencies
make test    # unit tests for each service and the CDK app
make scan    # gitleaks, semgrep and trivy, the same as the PR check
make bootstrap   # cdk bootstrap tooling, staging and production (SSO profiles safeship-*)
docker compose up --build   # api on http://localhost:8000 (docs at /docs)
```

Images are built from a base image pinned by digest. Each service runs as a non-root user; locally, Compose also makes the filesystem read-only and drops all Linux capabilities.

## Status

- [x] 1.1 Organizations accounts and sample app
- [x] 1.2 Pull request checks in CodeBuild
- [ ] 1.3 Build, ECR scan, SBOM, signing, cfn-guard
- [ ] 1.4 CodePipeline and blue/green to staging
- [ ] 1.5 Production canary and automatic rollback
- [ ] 1.6 One-command deploy, demo, write-up
