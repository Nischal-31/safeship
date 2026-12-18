# Shipping safely across three AWS accounts: what the controls caught

*18 December 2026. Project 1 of a three-part DevSecOps portfolio. Code: [github.com/Nischal-31/safeship](https://github.com/Nischal-31/safeship).*

The goal of safeship was simple to state: a change should reach production only after it has passed every security gate, and a bad release should undo itself without anyone watching. The app is deliberately small, three Python services, so the work is in the pipeline around it.

## The shape

Three AWS accounts under one organization: tooling runs the pipeline, staging and production run the app. Neither environment trusts anything in tooling except roles created by the pipeline stack, and each has a $20 budget alert in place before its first deploy.

A change goes through four gates:

1. **Pull request.** Gitleaks, Semgrep (with a custom SQL-injection rule that has its own tests), Trivy and unit tests run in CodeBuild. Packages come only from CodeArtifact. Branch protection blocks the merge, admins included.
2. **Build.** Images are pushed by commit SHA to ECR with immutable tags. Inspector scans each one, and a gate fails the build on any fixable critical CVE. Syft writes a CycloneDX SBOM. Only an image that passed is signed with Cosign, using a KMS key that only the build role can use. The CDK templates go through cfn-lint and cfn-guard.
3. **Staging.** Every signature is verified before anything deploys. api goes out blue/green with CodeDeploy, orders as an ECS rolling deployment, and the notifier as a Lambda function behind a CodeDeploy alias shift. Integration tests then wait for the new version and check an order end to end.
4. **Production.** A person approves. The same deploys run as canaries: 10% of traffic for five minutes, rolled back by alarms on 5xx responses, p95 latency or Lambda errors.

## Make every control fire

A control you have never seen fail is a guess. So each one has a demonstration:

- A `vulnerable-demo` pull request with a planted secret, an injectable query and an old dependency. Its check fails on Gitleaks, Semgrep and Trivy, and GitHub refuses the merge.
- An unsigned image: `cosign verify` refuses it with "no signatures found".
- A slow release (`demo/slow-api`): every answer is right, so every test passes and staging accepts it. In production the 10% canary pushed p95 latency over a second. The latency alarm fired about eight minutes after approval, and CodeDeploy moved all traffic back to the old tasks in four seconds. Under steady load, not one request failed.

One control fired before I meant it to. The first notifier release failed in staging because the pre-traffic hook read its target version from `GetDeployment`, which does not return the AppSpec content. The hook failed, so CodeDeploy rolled back and the release stopped. That was the hook's own bug, but the safety net it sits in did exactly its job.

The first run of the slow-release demo taught me more than the second. It was rolled back, but by the wrong alarm: 5xx, not latency. api had returned 502 on 10 of several thousand requests while the pipeline replaced the single orders task, because api's pooled connections and cached DNS still pointed at a task that was going away. That gap was in every release; it only showed up because the demo put steady load on production. Three small changes closed it: orders starts its new task before stopping the old one, its DNS record lives ten seconds, and api retries connections that never reached orders. The second run was rolled back by the latency alarm alone, with no failed request.

The Inspector gate was the control I trusted most, and it let a vulnerable image through twice. The `demo/critical-cve` branch adds Django 2.2.0, which carries six critical CVEs with fixes. The first run signed the image and sent it to staging: with continuous scanning, ECR reports the scan as `ACTIVE` the moment the image is pushed, and the gate read the half-empty findings list. I made the gate wait for ECR's "scan completed" timestamp. The second run passed too: ECR said the scan finished at 06:06:17, the gate read an empty list ten seconds later, and the six criticals appeared in ECR's view after that. Inspector's own API had them at 06:06:17. The gate now asks Inspector directly, and only once Inspector's coverage says the image is scanned. Both times the image stopped before production: once at the manual approval and once because I stopped the release by hand. The lesson is the same one the demos were built for: a gate is a guess until you have watched it fail on purpose.

## Things AWS does not tell you up front

- **CloudFormation cannot change the task definition of an ECS service that CodeDeploy controls.** Any CDK change to the api task would fail the stack. The fix: the service names its task *family*, which never changes, and each release builds on the family's latest revision.
- **CodeDeploy blue/green swaps which target group each listener uses**, so CloudFormation's idea of the dependencies goes stale and deleting the stack fails on a target group "in use by a listener". Removing the listeners first fixes it.
- **Key and bucket policies remember a role by its unique ID.** Delete and recreate an environment's deploy role and the pipeline's policies still name the old one. The rollout order (pipeline without environments, then environments, then pipeline again) handles it.
- **ECR's scan findings lag behind Amazon Inspector's**, and Inspector reports a freshly pushed image as `INACTIVE` with reason `PENDING_INITIAL_SCAN`, which reads like "will never be scanned". A gate has to treat that as "wait", and read findings from Inspector, not ECR.
- **Lambda can run a container image from another account's KMS-encrypted ECR**, but the repository policy must allow the Lambda service principal, scoped to the deploy accounts' function ARNs.

## Cost

Everything billed by the hour comes down with `make down` and back with `make up`. Both environments together cost about $3 a day while up. There is no NAT gateway: tasks sit in public subnets, and security groups carry the isolation. That is the trade-off I would revisit first for a real system.

## What's next

Project 2 takes these signed images to Kubernetes, where an admission policy checks the same Cosign signatures before a pod may run.
