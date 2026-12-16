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
| `infra/` | AWS CDK app (Python) for the tooling account: GitHub connection, pull request checks, and build and sign |
| `policies/` | Custom Semgrep rules and cfn-guard rules, each with tests |
| `buildspecs/` | CodeBuild buildspec files |
| `scripts/` | Account setup, the image build script and the Inspector gate |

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

Every push to `master` runs [`buildspecs/build.yml`](buildspecs/build.yml) in the `safeship-build` CodeBuild project in the tooling account. After `make iac`, [`scripts/build-images.sh`](scripts/build-images.sh) does this for each service:

1. **Build and push** to ECR as `safeship/<service>:<commit SHA>`. Tags are immutable, and repositories are encrypted with a customer-managed KMS key.
2. **SBOM:** Syft writes a CycloneDX SBOM, stored with `images.txt` (the pushed digests) under `builds/<commit SHA>/` in a KMS-encrypted, non-public S3 bucket.
3. **Inspector gate:** ECR enhanced scanning (Amazon Inspector) scans the image; [`scripts/inspector_gate.py`](scripts/inspector_gate.py) fails the build on any CRITICAL finding that has a fix. A failed, unsupported or timed-out scan fails the build too.
4. **Sign:** Cosign signs the image digest with an ECC P-256 key in KMS (`alias/safeship-cosign`); the private key never leaves KMS. Only images that passed the gate get a signature.

Verify an image (from 1.4 the pipeline does this before every deploy):

```bash
cosign verify --key awskms:///alias/safeship-cosign --insecure-ignore-tlog=true \
  <account>.dkr.ecr.us-east-1.amazonaws.com/safeship/api@sha256:<digest>
```

Trade-offs:

- **No public transparency log.** Signatures stay in ECR and are not uploaded to Sigstore's public Rekor log, which would publish the registry and digests. That is why verification needs `--insecure-ignore-tlog=true`, and why Cosign is pinned to v2: v3 dropped `--tlog-upload=false`. AWS Signer is the AWS-native alternative.
- **Only fixable criticals block.** Unfixed or lower-severity findings are reported in the log but do not stop a release, to keep the gate actionable.
- **Base images come from ECR Public** (`public.ecr.aws/docker/library/python`), pinned to the same digest as Docker Hub, to avoid Docker Hub's anonymous pull limits in CodeBuild.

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
- [ ] 1.4 CodePipeline and blue/green to staging
- [ ] 1.5 Production canary and automatic rollback
- [ ] 1.6 One-command deploy, demo, write-up
