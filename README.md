# safeship

A secure, multi-account release pipeline on AWS. Code goes from a tooling account to staging and production only after security gates pass. Production deploys go out as a canary that rolls back on its own when CloudWatch alarms fire.

> Project 1 of a three-part DevSecOps portfolio.

## Flow

1. **Pull request checks (CodeBuild):** Gitleaks, Semgrep, Trivy and unit tests. Any failure blocks the merge.
2. **Build and sign (CodePipeline, tooling account):** Docker build, ECR scan with Inspector, CycloneDX SBOM, cfn-guard on CDK templates, Cosign signature with a KMS key.
3. **Deploy (CodeDeploy, cross-account):** blue/green to staging, then manual approval, then a 10% canary in production with alarm-based rollback.
4. **Tell people (EventBridge):** approvals waiting, failed actions and release results go to Slack.

How the accounts and services fit together:

```mermaid
flowchart LR
    dev["Developer"] -->|pull request| gh["GitHub repo"]
    gh -->|"PR webhook (owner only)"| prc
    gh -->|"push to master"| pipe

    subgraph tooling["safeship-tooling account"]
        prc["CodeBuild PR checks<br/>Gitleaks · Semgrep · Trivy<br/>cfn-lint · cfn-guard · pytest"]
        ca["CodeArtifact<br/>PyPI proxy"]
        pipe["CodePipeline V2<br/>safeship"]
        build["CodeBuild<br/>build · scan · SBOM · sign"]
        ecr[("ECR<br/>immutable tags")]
        kms["KMS<br/>alias/safeship-cosign"]
        s3[("S3<br/>SBOMs, artifacts")]
        eb["EventBridge"]
        prc --- ca
        pipe --> build
        build --> ecr
        build -->|sign digest| kms
        build --> s3
        pipe -.->|events| eb
    end

    prc -->|commit status| gh

    subgraph staging["safeship-staging account"]
        stg["SafeshipStaging<br/>ALB · ECS Fargate · Lambda"]
    end

    subgraph prod["safeship-production account"]
        prd["SafeshipProduction<br/>ALB · ECS Fargate · Lambda"]
    end

    pipe -->|"assume safeship-pipeline-deploy<br/>blue/green"| stg
    pipe -->|"manual approval, then<br/>10% canary"| prd
    stg -.->|pull signed images| ecr
    prd -.->|pull signed images| ecr
    eb -->|API destination| slack["Slack"]
```

## Stack

Python FastAPI services · AWS CDK (Python) · CodePipeline V2 · CodeBuild · CodeDeploy · ECS on Fargate · ECR · KMS · CodeArtifact · CloudWatch · X-Ray · EventBridge

## Repo layout

| Path | Contents |
|---|---|
| `services/` | FastAPI microservices and their Dockerfiles: `api` (public entry point), `orders` (SQLite store), `notifier` (a Lambda function in AWS, an HTTP service locally) |
| `docker-compose.yml` | Runs the three services locally |
| `infra/` | AWS CDK app (Python): GitHub connection, pull request checks, build and sign, the release pipeline, and the staging environment |
| `policies/` | Custom Semgrep rules and cfn-guard rules, each with tests |
| `buildspecs/` | CodeBuild buildspec files |
| `docs/` | Write-up: [the blog post](docs/blog.md) |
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

```mermaid
flowchart LR
    pr["PR opened or updated<br/>by the repo owner"] --> scans
    subgraph scans["Every scan runs, even after one fails"]
        direction TB
        g["Gitleaks<br/>secrets in history"]
        s["Semgrep<br/>p/python + policies/semgrep"]
        t["Trivy fs<br/>HIGH/CRITICAL CVEs"]
    end
    scans --> install["pip install<br/>via CodeArtifact only"]
    install --> iac["cdk synth<br/>cfn-lint · cfn-guard"]
    iac --> tests["pytest<br/>services, CDK, scripts"]
    tests --> status{"All passed?"}
    status -->|yes| ok["Status: success<br/>merge allowed"]
    status -->|no| fail["FAILED: list of gates<br/>merge blocked, admins too"]
```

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
3. **Inspector gate:** ECR enhanced scanning (Amazon Inspector) scans the image; [`scripts/inspector_gate.py`](scripts/inspector_gate.py) fails the build on any CRITICAL finding that has a fix. It waits until Inspector's coverage reports the image scanned, then reads the findings from Inspector itself: ECR's copy of the findings lags behind and once let a vulnerable image through. A failed, unsupported or timed-out scan fails the build too.
4. **Sign:** Cosign signs the image digest with an ECC P-256 key in KMS (`alias/safeship-cosign`); the private key never leaves KMS. Only images that passed the gate get a signature.

```mermaid
flowchart TD
    src["Commit on master"] --> iac["make iac<br/>synth · cfn-lint · cfn-guard"]
    iac --> push["docker build + push<br/>safeship/#lt;service#gt;:#lt;commit SHA#gt;"]
    push --> sbom["Syft CycloneDX SBOM<br/>to S3 builds/#lt;SHA#gt;/"]
    sbom --> wait["Wait for Inspector<br/>to finish the first scan"]
    wait --> gate{"CRITICAL finding<br/>with a fix?"}
    gate -->|yes| stop["Build fails<br/>image never signed"]
    gate -->|"scan failed, unsupported<br/>or timed out"| stop
    gate -->|no| sign["cosign sign digest<br/>KMS key, never leaves KMS"]
    sign --> out["images.txt<br/>pushed digests"]
```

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
| Staging | DeployOrders | ECS rolling deployment with the circuit breaker, which rolls back failing tasks |
| Staging | DeployNotifier | [`scripts/deploy_lambda.py`](scripts/deploy_lambda.py), in the target account: points the function at the signed image, publishes a version, then a CodeDeploy deployment runs the pre-traffic hook and moves the `live` alias |
| Staging | IntegrationTest | [`scripts/integration_test.py`](scripts/integration_test.py) waits until the ALB serves the new commit on `/version`, then checks health and an order round trip through all three services |
| Production | Approve | Manual approval in the CodePipeline console; nothing in production changes until a person approves the release |
| Production | VerifyAndPrepare, Deploy*, IntegrationTest | As in staging, against the production account. `api` and the notifier go out as CodeDeploy canaries: 10% of traffic for five minutes, then the rest |

Where a release goes, and where each gate stops it:

```mermaid
flowchart TD
    src["Source<br/>GitHub master"] --> bld["Build<br/>BuildScanSign"]

    subgraph S["Staging stage"]
        sv["VerifyAndPrepare<br/>cosign verify every image"]
        sa["DeployApi<br/>CodeDeploy blue/green, all at once"]
        so["DeployOrders<br/>ECS rolling + circuit breaker"]
        sn["DeployNotifier<br/>Lambda alias + pre-traffic hook"]
        si["IntegrationTest<br/>/version, health, order round trip"]
        sv --> sa & so & sn
        sa & so & sn --> si
    end

    subgraph P["Production stage"]
        pa["Approve<br/>manual, in the console"]
        pv["VerifyAndPrepare"]
        pd["DeployApi · DeployOrders · DeployNotifier<br/>api and notifier: 10% canary for 5 minutes"]
        pi["IntegrationTest"]
        pa --> pv --> pd --> pi
    end

    bld --> sv
    si --> pa

    bld -. "Inspector gate fails" .-> x1["Release stops<br/>nothing deployed"]
    sv -. "missing or bad signature" .-> x1
    sn -. "hook gets a wrong answer" .-> x2["Release stops<br/>live alias unchanged"]
    si -. "test fails" .-> x3["Release stops<br/>production never offered"]
    pd -. "5xx or p95 alarm" .-> x4["CodeDeploy rollback<br/>traffic back on old tasks"]
```

Each environment (`SafeshipStaging` in the staging account, `SafeshipProduction` in the production account) is the same CDK stack:

```mermaid
flowchart LR
    user["Client"] -->|"HTTP :80"| alb["Public ALB"]
    alb -->|"blue / green<br/>target groups"| api["api<br/>ECS Fargate task"]
    api -->|"orders.safeship.local<br/>Cloud Map"| orders["orders<br/>ECS Fargate task, SQLite"]
    api -->|"async invoke<br/>live alias"| notifier["notifier<br/>Lambda, same signed image"]
    hook["Pre-traffic hook<br/>Lambda"] -.->|"test order on<br/>new version"| notifier

    api -.-> adot["ADOT collector<br/>sidecar in each task"]
    orders -.-> adot
    adot -.-> xray["X-Ray<br/>service map"]
    notifier -.-> xray

    alb -.-> alarms["CloudWatch alarms<br/>5xx count, p95 latency"]
    alarms -->|"stop + roll back"| cd["CodeDeploy<br/>deployment group"]
    cd -->|"shift traffic"| alb
```


- **ECS on Fargate** across two Availability Zones, one task each for `api` and `orders`. `api` is behind a public ALB; `orders` is internal, found through Cloud Map (`orders.safeship.local`), and accepts traffic only from `api`.
- **notifier on Lambda,** run from the same signed image by the Lambda runtime interface client. `api` invokes its `live` alias asynchronously; its task role may invoke nothing else. A `BeforeAllowTraffic` hook ([`infra/hooks/notifier_pre_traffic.py`](infra/hooks/notifier_pre_traffic.py)) invokes the new version with a test order and fails the deployment unless it answers correctly; an alarm on the alias's errors rolls it back after traffic moves.
- **Hardened tasks:** read-only root filesystem with a writable `/tmp` volume, non-root user, logs in CloudWatch for two weeks.
- **Rollback:** CloudWatch alarms on the ALB's 5xx count and p95 latency are attached to the CodeDeploy deployment group, which rolls back on alarm or failure. In production this happens during the canary, while only 10% of traffic reaches the new tasks.
- **Differences:** staging shifts `api` traffic all at once (`ECSAllAtOnce`) and its test listener (port 8080) is open; production uses `ECSCanary10Percent5Minutes` and its test listener accepts no traffic.
- **X-Ray tracing:** the services run under OpenTelemetry auto-instrumentation (FastAPI requests, and `api`'s calls to `orders` and the notifier), with X-Ray trace IDs. Each task has an AWS Distro for OpenTelemetry collector sidecar that listens on the task's loopback only and sends the traces to X-Ray; the task role may only write traces. The service map shows `api` calling `orders` and the notifier; the Lambda function has X-Ray active tracing. Health checks are not traced, and tracing is off under `docker compose`.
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
- **Only `api` is blue/green on ECS.** It is the public service the alarms watch. `orders` uses an ECS rolling deployment, so the internal service needs no load balancer of its own.
- **Starting images.** CDK starts a new environment with `bootstrapImageTag`; every release after that comes from the pipeline. CloudFormation cannot change the task definition of a service CodeDeploy runs, so the `api` service names its task family rather than a revision: a CDK change registers a new revision, and the next release builds on it.
- **Public test listener in staging.** Port 8080 is open like port 80 so a release can be checked before traffic moves; production closes it.

Cost: about $1.50 a day per running environment (the ALB and two Fargate tasks; the Lambda function costs nothing at this volume), $3 with both. Run `make destroy-staging` and `make destroy-production` after each session.

## Slack notifications

`SafeshipNotifications` (tooling account) sends three kinds of pipeline event to a Slack channel through EventBridge rules and an API destination: a release waiting for approval, any failed action (a deploy action fails when CodeDeploy rolls back), and every release's end state. Undeliverable events go to a dead-letter queue.

The incoming webhook URL is a credential, so it is never in the repo or in a template; CloudFormation resolves it from Secrets Manager at deploy time:

```bash
aws secretsmanager create-secret --profile safeship-tooling --name safeship/slack-webhook \
  --secret-string 'https://hooks.slack.com/services/...'
make deploy-notifications
```

## Everything up, everything down

```bash
make up     # tooling, then a build, then both environments on those images, then the pipeline stages and a release
make down   # both environments and the pipeline: everything billed by the hour
```

```mermaid
flowchart TD
    subgraph up["make up"]
        u1["deploy-tooling PIPELINE_STAGES=<br/>pipeline without environments"]
        u2["release.py<br/>build and sign first images"]
        u3["deploy-staging + deploy-production<br/>BOOTSTRAP_TAG = that commit"]
        u4["deploy-tooling<br/>adds Staging and Production stages"]
        u5["make release<br/>stops at the production approval"]
        u1 --> u2 --> u3 --> u4 --> u5
    end
    subgraph down["make down"]
        d1["destroy-production<br/>remove ALB listeners, then destroy"]
        d2["destroy-staging<br/>remove ALB listeners, then destroy"]
        d3["destroy SafeshipPipeline"]
        d1 --> d2 --> d3
    end
    keep["Kept: GitHub connection, PR checks,<br/>ECR images, KMS keys, Slack, CDKToolkit"]
    down -.-> keep
```

`make up` follows the order the accounts need: the pipeline first without environments (it builds and signs the first images), the environments started on those images (`BOOTSTRAP_TAG`), then the pipeline again with its Staging and Production stages, and a release that stops at the production approval. `make release` starts a release on its own; `make release REVISION=<commit>` releases any pushed commit.

`make down` keeps what costs nothing idle and is slow to rebuild: the GitHub connection (its GitHub App authorization), the pull request checks, ECR with its images, and the Cosign key, whose signatures stay valid.

Every Lambda function, including the ones CDK adds for custom resources, logs to a log group that keeps 14 days and is deleted with its stack, so `make down` leaves no log groups behind.

[RUNBOOK.txt](RUNBOOK.txt) has the exact commands for a whole session: login, local checks, `make up`, every demo scenario step by step, `make down`, and the check that nothing billed by the hour is left.

## Demo scenarios

Each control can be shown failing on purpose. Step-by-step commands for each are in [RUNBOOK.txt](RUNBOOK.txt). The `demo/*` branches are never merged: `make release REVISION=<commit>` sends one through the pipeline without touching `master`, and the next `make release` puts `master` back.

| # | Scenario | How to run it | What you see | Time |
|---|---|---|---|---|
| 1 | Bad code can't get in | Open PR #5 (`vulnerable-demo`) | The PR check fails with `FAILED: gitleaks semgrep trivy`; GitHub blocks the merge, admins included | 2 min |
| 2 | A vulnerable image is never signed | `make release REVISION=$(git rev-parse origin/demo/critical-cve)` | Inspector finds CVE-2019-14234 (critical, fix available) in the api image's Django 2.2.0; the gate fails the build before signing; Slack posts the failure | 10 min |
| 3 | Only signed images deploy | `cosign verify --key awskms:///alias/safeship-cosign --insecure-ignore-tlog=true <image>` on a signed and an unsigned image | The signed one verifies; the unsigned one fails with "no signatures found", the same check that runs before every deploy | 1 min |
| 4 | A wrong answer stops in staging | `make release REVISION=$(git rev-parse origin/demo/wrong-answer)` | api returns double the quantity on `GET /orders/{id}`; no alarm notices, but the staging integration test fails ("GET /orders/{id} returns it") and production is never offered for approval | 15 min |
| 5 | A slow release rolls itself back | See [Rollback demo](#rollback-demo) | Staging passes; in production the 10% canary trips the p95 latency alarm and CodeDeploy moves all traffic back in seconds; Slack posts the failure | 15 min |
| 6 | A broken Lambda version gets no traffic | `make release REVISION=$(git rev-parse origin/demo/broken-notifier)` | The pre-traffic hook invokes the new version, fails the deployment, and the `live` alias never moves | 10 min |
| 7 | Every release is traceable | AWS console, one release | Commit, image digest, Inspector findings, SBOM in S3, signature, approval record, CodeDeploy canary and the X-Ray service map | 3 min |
| 8 | Nothing runs when nobody needs it | `make down`, then `make up` | Every hourly-billed resource goes away and comes back in order; budgets alert at $20 per account | talk |

Scenario 4 ran as release `b0c36b30` (commit `69d19a1`): the staging `IntegrationTest` action failed with `FAIL: GET /orders/{id} returns it`, and the release never reached the approval.

Scenario 4 leaves the wrong build in staging until the next release: an integration test failure stops the pipeline but does not roll staging back. Production is untouched.

## Rollback demo

The `demo/slow-api` branch (never merged) is a bad release: every answer is correct but takes 1.5 seconds, so the unit and integration tests pass and only an alarm can stop it.

```bash
make release REVISION=$(git rev-parse origin/demo/slow-api)   # passes staging, waits for approval
make load ENV=production MINUTES=15                            # in a second terminal: steady traffic
# approve the release in the CodePipeline console
```

In production the canary sends 10% of requests to the slow tasks. That puts the ALB's p95 response time over one second, the `safeship-production-api-p95-latency` alarm fires, and CodeDeploy moves all traffic back to the old tasks before the canary ends. The pipeline's DeployApi action fails, and Slack gets the failure.

```mermaid
sequenceDiagram
    actor Op as Operator
    participant CP as CodePipeline
    participant CD as CodeDeploy
    participant ALB as Production ALB
    participant CW as CloudWatch alarm<br/>p95 latency

    Op->>CP: make release REVISION=demo/slow-api
    CP->>CP: Build, sign, staging passes
    Op->>CP: Approve
    CP->>CD: DeployApi (ECSCanary10Percent5Minutes)
    CD->>ALB: 10% of traffic to new (slow) tasks
    ALB-->>CW: p95 response time over 1 s
    CW->>CD: ALARM
    CD->>ALB: All traffic back to old tasks
    CD-->>CP: Deployment rolled back
    CP-->>Op: DeployApi failed, Slack posts it
```

Recorded run (16 December 2026, release `d78b029a`, commit `9bfb533`):

| Time | Event |
|---|---|
| 22:48:57 | Release approved; CodeDeploy canary `d-YWQH60KEN` starts and sends 10% of traffic to the slow tasks |
| 22:56:41 | `safeship-production-api-p95-latency` goes from OK to ALARM; the 5xx alarm stays OK |
| 22:57:00 | CodeDeploy stops the canary: "Activated alarms: <safeship-production-api-p95-latency>" |
| 22:57:04 | Rollback `d-8BOKFXJEN` completes: all traffic is back on the old tasks |

The load script saw no failed request, and production kept serving the previous release. Slack received "DeployApi failed" and "release ended: FAILED".

The first run, an hour earlier, was stopped by the 5xx alarm instead: `api` returned `502` on 10 of several thousand requests while `DeployOrders` replaced the single `orders` task. That gap existed on every release. The fix: `orders` starts its new task before stopping the old one, its Cloud Map record lives 10 seconds, and `api` retries connections that never reached `orders`.

## Threat model

What the pipeline defends against, and the control that does it:

| Threat | Control |
|---|---|
| A secret committed to the repo | Gitleaks in the pre-commit hook and in the PR check |
| Vulnerable or injectable code merged | Semgrep (registry rules plus a tested custom SQL injection rule) and unit tests in the PR check; branch protection blocks the merge, admins included |
| A vulnerable or typosquatted dependency | Pinned versions; CodeArtifact as the only package source in CodeBuild; Trivy in the PR check; Inspector on every pushed image, with a gate on fixable criticals |
| An image changed after it was tested | Immutable ECR tags; deploys by digest; a Cosign signature from a KMS key that only the build can use, verified before every deploy |
| An insecure infrastructure change | cfn-lint and cfn-guard rules (encryption, no public buckets, no wildcard IAM actions, immutable and encrypted ECR) on every synthesized template |
| A compromised build reaching production | Separate accounts; environments trust only roles from the pipeline stack; a person approves every production release |
| A bad release hurting users | Integration tests in staging; canaries in production, rolled back by 5xx, latency and Lambda error alarms; a pre-traffic check on the notifier |
| An attacker inside a container | Non-root user, read-only root filesystem, no shell tools added; tasks accept traffic only from the ALB or `api`; the collector listens on loopback only |

Out of scope for this project: runtime threat detection and admission policies (Project 2), a WAF on the ALB, and DDoS protection beyond AWS Shield Standard.

## Trade-offs

- **Cost over isolation in the network.** No NAT gateway and no private subnets (see above). The security groups carry the isolation.
- **Cosign without a transparency log.** Signatures stay in ECR next to the images and are not published to the public Rekor log, because the images are private. Verification therefore trusts the KMS key alone.
- **A KMS signing key instead of keyless signing.** Keyless (OIDC) signing needs a public identity provider and log; a KMS key that only the build role can use keeps everything inside the accounts.
- **Manual approval, not automatic promotion.** Production changes only when a person approves, which is slower but makes a human the last check on every release.
- **The notifier hook checks the newest version.** CodeDeploy does not hand the hook its target version, so the hook tests the newest published one; both deploy paths publish it just before the deployment starts.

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
- [x] 1.5 Production canary and automatic rollback, notifier Lambda canary, Slack, recorded rollback
- [x] 1.6 One-command deploy, demo scenarios, write-up (`make up`/`make down` proven end to end, threat model, trade-offs, runbook and the blog post)
