#!/usr/bin/env bash
# Remove every listener of an environment's ALB before its stack is destroyed.
# Usage: remove-listeners.sh <aws-profile> <alb-name>
#
# CodeDeploy blue/green swaps which target group each listener forwards to, so the
# dependencies CloudFormation knows about go stale and it can try to delete a target
# group a listener still uses (DELETE_FAILED). With the listeners gone, it cannot.
set -euo pipefail
profile=$1 name=$2

if ! lb=$(aws elbv2 describe-load-balancers --profile "$profile" --names "$name" \
    --query 'LoadBalancers[0].LoadBalancerArn' --output text 2>/dev/null); then
  echo "no load balancer named $name; nothing to remove"
  exit 0
fi
for listener in $(aws elbv2 describe-listeners --profile "$profile" --load-balancer-arn "$lb" \
    --query 'Listeners[].ListenerArn' --output text); do
  aws elbv2 delete-listener --profile "$profile" --listener-arn "$listener"
  echo "removed listener $listener"
done
