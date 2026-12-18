#!/usr/bin/env bash
# Steady traffic (about 5 requests a second) to an environment's ALB, so the latency and
# 5xx alarms have data during a canary. Usage: load.sh <aws-profile> <alb-name> <minutes>
set -euo pipefail
profile=$1 name=$2 minutes=$3
dns=$(aws elbv2 describe-load-balancers --profile "$profile" --names "$name" \
  --query 'LoadBalancers[0].DNSName' --output text)
end=$((SECONDS + minutes * 60))
# The demo ALB has no domain, so no certificate: plain HTTP. NOSONAR(S5332) on the lines below.
echo "sending traffic to http://$dns for $minutes minutes"  # NOSONAR
while [ "$SECONDS" -lt "$end" ]; do
  for _ in 1 2 3 4 5; do
    curl -s -o /dev/null -w '%{http_code} %{time_total}s\n' --max-time 10 "http://$dns/orders" &  # NOSONAR
  done
  wait
  sleep 1
done
