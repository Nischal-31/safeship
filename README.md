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
| `infra/` | AWS CDK app (Python): GitHub connection, pull request checks, build and sign, the release pipeline, and the staging environment |
| `policies/` | Custom Semgrep rules and cfn-guard rules, each with tests |
| `buildspecs/` | CodeBuild buildspec files |
| `scripts/` | Account setup, the image build script, the Inspector gate, and the pipeline's deploy, integration test and teardown helpers |

## Accounts

| Account | OU | Role |
|---|---|---|
| management | root | AWS Organizations and IAM Identity Center only |
| safeship-tooling | Workloads/NonProd | The pipeline, CodeBuild, CodeArtifact, ECR and the KMS keys |
| safeship-staging | Workloads/NonProd | The staging environment (`SafeshipStaging`) |
| safeship-production | Workloads/Prod | Production stacks |

`scripts/create-accounts.sh` (`make accounts`) creates the OUs and accounts, gives the SSO user admin access and sets a $20 monthly budget alert in each account. `make bootstrap` runs `cdk bootstrap` in all three, with staging and production trusting only the tooling account.

## Pull request checks

Every pull request runs [`buildspecs/pr-checks.yml`](buildspecs/pr-checks.yml) in CodeBuild in the tooling account, and the result is posted to GitHub as the `AWS CodeBuild us-east-1 (safeship-pr-checks)` status. Branch protection on `master` requires that status, for admins too.

| Gate | Tool | Fails on |
|---|---|---|
| Secrets | Gitleaks | Any secret in the branch's commit history |
| Code | Semgrep (`p/python` plus [`policies/semgrep`](policies/semgrep)) | Any finding, such as SQL built with string formatting |
| Dependencies | Trivy (filesystem) | HIGH or CRITICAL CVEs in `requirements.txt` files |
| Infrastructure | cfn-lint and cfn-guard ([`policies/guard`](policies/guard)) on the synthesized CDK templates | Lint errors; unencrypted or public buckets, `*` IAM actions, mutable or unencrypted ECR repositories |
| Tests | pytest | Any failing test in the services, the CDK app or the scripts |

How the build is kept trustworthy:

- **Only the owner's pull requests run.** The repo is public, so the webhook only triggers for PRs opened by the repo owner; a stranger's PR cannot run code with the build role.
- **No stored GitHub token.** CodeBuild reaches GitHub through an AWS CodeConnections GitHub App connection.
- **One package source.** pip installs only through a CodeArtifact repository that proxies public PyPI.
- **Pinned scanners.** Gitleaks, Trivy and cfn-guard are downloaded at fixed versions and checked against their published SHA-256 checksums.
- **Scan before install.** Every scan runs before the PR's dependencies are installed, and every scan runs even after one fails, so the log names all failing gates.

[PR #5](https://github.com/Nischal-31/safeship/pull/5) is a permanent `vulnerable-demo` draft that plants a fake secret, a SQL injection and `requests==2.19.1`. Its check fails with `FAILED: gitleaks semgrep trivy` and GitHub blocks the merge. Never merge it.

## Build and sign

The pipeline's Build stage runs [`buildspecs/build.yml`](buildspecs/build.yml) in the `safeship-build` CodeBuild project in the tooling account. After `make iac`, [`scripts/build-images.sh`](scripts/build-images.sh) does this for each service:

1. **Build and push** to ECR as `safeship/<service>:<commit SHA>`. Tags are immutable, and repositories are encrypted with a customer-managed KMS key.
2. **SBOM:** Syft writes a CycloneDX SBOM, stored with `images.txt` (the pushed digests) under `builds/<commit SHA>/` in a KMS-encrypted, non-public S3 bucket.
3. **Inspector gate:** ECR enhanced scanning (Amazon Inspector) scans the image; [`scripts/inspector_gate.py`](scripts/inspector_gate.py) fails the build on any CRITICAL finding that has a fix. A failed, unsupported or timed-out scan fails the build too.
4. **Sign:** Cosign signs the image digest with an ECC P-256 key in KMS (`alias/safeship-cosign`); the private key never leaves KMS. Only images that passed the gate get a signature.

Verify an image by hand (the pipeline does this before every deploy):

```bash
cosign verify --key awskms:///alias/safeship-cosign --insecure-ignore-tlog=true \
  <account>.dkr.ecr.us-east-1.amazonaws.com/safeship/api@sha256:<digest>
```

Trade-offs:

- **No public transparency log.** Signatures stay in ECR and are not uploaded to Sigstore's public Rekor log, which would publish the registry and digests. That is why verification needs `--insecure-ignore-tlog=true`, and why Cosign is pinned to v2: v3 dropped `--tlog-upload=false`. AWS Signer is the AWS-native alternative.
- **Only fixable criticals block.** Unfixed or lower-severity findings are reported in the log but do not stop a release, to keep the gate actionable.
- **Base images come from ECR Public** (`public.ecr.aws/docker/library/python`), pinned to the same digest as Docker Hub, to avoid Docker Hub's anonymous pull limits in CodeBuild.

## Release pipeline

`SafeshipPipeline` is a CodePipeline V2 pipeline in the tooling account. It starts on every push to `master`, and its artifacts are in a KMS-encrypted, non-public S3 bucket.

| Stage | Action | What it does |
|---|---|---|
| Source | GitHub | Pulls `master` through the CodeConnections GitHub App |
| Build | BuildScanSign | Build and sign, above |
| Staging | VerifyAndPrepare | Runs `cosign verify` on every image and stops the release if any signature is missing or invalid; [`scripts/prepare_deploy.py`](scripts/prepare_deploy.py) writes the deploy inputs |
| Staging | DeployApi | CodeDeploy blue/green: starts the new `api` tasks behind the test listener (port 8080), then moves the production listener (port 80) to them |
| Staging | DeployOrders, DeployNotifier | ECS rolling deployments with the circuit breaker, which rolls back failing tasks |
| Staging | IntegrationTest | [`scripts/integration_test.py`](scripts/integration_test.py) waits until the ALB serves the new commit on `/version`, then checks health and an order round trip through all three services |
| Production | Approve | Manual approval in the CodePipeline console; nothing in production changes until a person approves the release |
| Production | VerifyAndPrepare, Deploy*, IntegrationTest | As in staging, against the production account. `api` goes out as a CodeDeploy canary: 10% of traffic for five minutes, then the rest |

Each environment (`SafeshipStaging` in the staging account, `SafeshipProduction` in the production account) is the same CDK stack:

- **ECS on Fargate** across two Availability Zones, one task per service. `api` is behind a public ALB; `orders` and `notifier` are internal and found through Cloud Map (`orders.safeship.local`), and accept traffic only from `api`.
- **Hardened tasks:** read-only root filesystem with a writable `/tmp` volume, non-root user, logs in CloudWatch for two weeks.
- **Rollback:** CloudWatch alarms on the ALB's 5xx count and p95 latency are attached to the CodeDeploy deployment group, which rolls back on alarm or failure. In production this happens during the canary, while only 10% of traffic reaches the new tasks.
- **Differences:** staging shifts `api` traffic all at once (`ECSAllAtOnce`) and its test listener (port 8080) is open; production uses `ECSCanary10Percent5Minutes` and its test listener accepts no traffic.
- **X-Ray tracing:** the services run under OpenTelemetry auto-instrumentation (FastAPI requests, and `api`'s calls to `orders` and `notifier`), with X-Ray trace IDs. Each task has an AWS Distro for OpenTelemetry collector sidecar that listens on the task's loopback only and sends the traces to X-Ray; the task role may only write traces. The service map shows `api` calling `orders` and `notifier`. Health checks are not traced, and tracing is off under `docker compose`.
- **Cross-account access:** the pipeline deploys by assuming `safeship-pipeline-deploy` in the environment's account; reads use `safeship-pipeline-read`. Only roles from the `SafeshipPipeline` stack in the tooling account can assume them. Both environments pull images from the tooling account's ECR.

Deploy and remove (all CDK commands run as the tooling account, which staging and production trust):

```bash
make deploy-tooling    # GitHub connection, PR checks, build, pipeline
make deploy-staging    # create or update staging
make destroy-staging   # remove staging between sessions
make deploy-production    # create or update production
make destroy-production   # remove production between sessions
```

The destroy targets first remove the ALB's listeners ([`scripts/remove-listeners.sh`](scripts/remove-listeners.sh)): CodeDeploy swaps which target group each listener uses, so CloudFormation's delete order goes stale and it would otherwise try to delete a target group still in use.

To bring an environment back after a destroy, use the first-rollout order below, starting with `PIPELINE_STAGES= make deploy-tooling`. The pipeline's key and bucket policies name the old deploy role, and a recreated role is a new principal.

First rollout on new accounts, in this order: `PIPELINE_STAGES= make deploy-tooling` (the pipeline without environments builds and signs the first images), set `bootstrapImageTag` in [`infra/cdk.json`](infra/cdk.json) to that commit, `make deploy-staging` and `make deploy-production`, then `make deploy-tooling` again and release. The environment's deploy role must exist before the pipeline can name it, and the environment needs signed images first.

Trade-offs:

- **No NAT gateway.** Tasks run in public subnets with public IPs to pull images, saving about $32 a month; their security groups accept traffic only from the ALB or `api`. Private subnets with a NAT gateway or VPC endpoints are the production-grade alternative.
- **Only `api` is blue/green.** It is the public service the alarms watch. `orders` and `notifier` use ECS rolling deployments, so the internal services need no load balancer of their own.
- **Starting images.** CDK starts a new environment with `bootstrapImageTag`; every release after that comes from the pipeline. CloudFormation cannot change the task definition of a service CodeDeploy runs, so the `api` service names its task family rather than a revision: a CDK change registers a new revision, and the next release builds on it.
- **Public test listener in staging.** Port 8080 is open like port 80 so a release can be checked before traffic moves; production closes it.

Cost: about $1.50 a day per running environment (the ALB and three Fargate tasks), $3 with both. Run `make destroy-staging` and `make destroy-production` after each session.

## Local setup

```bash
make hooks   # gitleaks pre-commit hook
make venv    # one .venv with every service's dev dependencies
make test    # unit tests for the services, the CDK app and the scripts
make scan    # gitleaks, semgrep and trivy, the same as the PR check
make iac     # synth the CDK app, then cfn-lint and cfn-guard the templates
make bootstrap   # cdk bootstrap tooling, staging and production (SSO profiles safeship-*)
docker compose up --build   # api on http://localhost:8000 (docs at /docs)
```

Images are built from a base image pinned by digest. Each service runs as a non-root user; locally, Compose also makes the filesystem read-only and drops all Linux capabilities.

## Status

- [x] 1.1 Organizations accounts and sample app
- [x] 1.2 Pull request checks in CodeBuild
- [x] 1.3 Build, ECR scan, SBOM, signing, cfn-guard
- [x] 1.4 CodePipeline, blue/green to staging, signature check, integration tests, X-Ray tracing
- [ ] 1.5 Production canary and automatic rollback (production, manual approval and canary with alarm rollback done; notifier Lambda canary, EventBridge to Slack and the rollback recording left)
- [ ] 1.6 One-command deploy, demo, write-up
