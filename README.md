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
| `infra/` | AWS CDK app |
| `policies/` | cfn-guard and Semgrep rules |
| `buildspecs/` | CodeBuild buildspec files |

## Local setup

```bash
make hooks   # gitleaks pre-commit hook
make venv    # one .venv with every service's dev dependencies
make test    # unit tests for each service
make scan    # run the security scans locally
make bootstrap   # cdk bootstrap tooling, staging and production (SSO profiles safeship-*)
docker compose up --build   # api on http://localhost:8000 (docs at /docs)
```

Images are built from a base image pinned by digest. Each service runs as a non-root user; locally, Compose also makes the filesystem read-only and drops all Linux capabilities.

## Status

- [x] 1.1 Organizations accounts and sample app
- [ ] 1.2 Pull request checks in CodeBuild
- [ ] 1.3 Build, ECR scan, SBOM, signing, cfn-guard
- [ ] 1.4 CodePipeline and blue/green to staging
- [ ] 1.5 Production canary and automatic rollback
- [ ] 1.6 One-command deploy, demo, write-up
