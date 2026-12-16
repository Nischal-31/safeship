#!/usr/bin/env bash
# Build, push, gate, SBOM and sign each service image. Run by buildspecs/build.yml.
# Needs REGISTRY (account ECR host) and COSIGN_KEY (awskms:///alias/...). TAG defaults to HEAD.
set -euo pipefail
: "${REGISTRY:?}" "${COSIGN_KEY:?}"
TAG="${TAG:-$(git rev-parse HEAD)}"
mkdir -p sbom
: > images.txt

for svc in api orders notifier; do
  repo="safeship/$svc"
  ref="$REGISTRY/$repo"
  if digest=$(aws ecr describe-images --repository-name "$repo" --image-ids imageTag="$TAG" \
      --query 'imageDetails[0].imageDigest' --output text 2>/dev/null); then
    # Tags are immutable, so a rerun reuses the image. If an earlier run failed its gate,
    # the image is unsigned and the deploy stage's signature check refuses it.
    echo "$repo:$TAG already exists; reusing $digest"
    echo "$svc $ref@$digest" >> images.txt
    continue
  fi
  docker build -t "$ref:$TAG" "services/$svc"
  docker push "$ref:$TAG"
  digest=$(aws ecr describe-images --repository-name "$repo" --image-ids imageTag="$TAG" \
    --query 'imageDetails[0].imageDigest' --output text)

  syft "registry:$ref@$digest" -o cyclonedx-json="sbom/$svc.cdx.json"
  # Gate before signing: only images without fixable critical CVEs get a signature.
  .venv/bin/python scripts/inspector_gate.py "$repo" "$digest"
  # No public transparency log: the signature lives next to the image in ECR.
  cosign sign --yes --tlog-upload=false --key "$COSIGN_KEY" "$ref@$digest"
  echo "$svc $ref@$digest" >> images.txt
done
cat images.txt
