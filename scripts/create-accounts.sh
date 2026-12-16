#!/usr/bin/env bash
# Creates the Project 1 accounts in the AWS Organization. Safe to re-run: every step skips what exists.
#   Workloads/NonProd: safeship-tooling, safeship-staging
#   Workloads/Prod:    safeship-production
# Each account gets SSO admin access for SSO_USER and a monthly budget alert.
#
# Usage (from the management account):
#   AWS_PROFILE=safeship-mgmt EMAIL_BASE=you@gmail.com make accounts
# Account emails become you+safeship-<env>@gmail.com; the address is never stored in the repo.
set -euo pipefail

: "${EMAIL_BASE:?set EMAIL_BASE, e.g. you@gmail.com}"
SSO_USER="${SSO_USER:-nischal}"
PERMISSION_SET="${PERMISSION_SET:-AdministratorAccess}"
BUDGET_USD="${BUDGET_USD:-20}"
local_part="${EMAIL_BASE%@*}"
domain="${EMAIL_BASE#*@}"
export AWS_PAGER=""

log() { printf '\n== %s\n' "$*"; }

ou_id() { # ou_id <parent-id> <name>: prints the OU id, creating the OU if missing
  local id
  id=$(aws organizations list-organizational-units-for-parent --parent-id "$1" \
    --query "OrganizationalUnits[?Name=='$2'].Id" --output text)
  if [[ -z "$id" || "$id" == "None" ]]; then
    id=$(aws organizations create-organizational-unit --parent-id "$1" --name "$2" \
      --query 'OrganizationalUnit.Id' --output text)
  fi
  echo "$id"
}

account_id() { # account_id <name>: prints the id of an active account with this name, or nothing
  aws organizations list-accounts \
    --query "Accounts[?Name=='$1' && Status=='ACTIVE'].Id" --output text | grep -v None || true
}

create_account() { # create_account <name> <email>: prints the new account id once ready
  local req state id reason
  req=$(aws organizations create-account --account-name "$1" --email "$2" \
    --role-name OrganizationAccountAccessRole --query 'CreateAccountStatus.Id' --output text)
  while true; do
    read -r state id reason < <(aws organizations describe-create-account-status \
      --create-account-request-id "$req" \
      --query 'CreateAccountStatus.[State,AccountId,FailureReason]' --output text)
    case "$state" in
      SUCCEEDED) echo "$id"; return ;;
      FAILED) echo "create $1 failed: $reason" >&2; exit 1 ;;
    esac
    sleep 15
  done
}

log "Organizational units"
root=$(aws organizations list-roots --query 'Roots[0].Id' --output text)
workloads=$(ou_id "$root" Workloads)
prod_ou=$(ou_id "$workloads" Prod)
nonprod_ou=$(ou_id "$workloads" NonProd)
echo "Workloads=$workloads Prod=$prod_ou NonProd=$nonprod_ou"

log "Identity Center"
read -r instance store < <(aws sso-admin list-instances \
  --query 'Instances[0].[InstanceArn,IdentityStoreId]' --output text)
user_id=$(aws identitystore get-user-id --identity-store-id "$store" \
  --alternate-identifier "{\"UniqueAttribute\":{\"AttributePath\":\"userName\",\"AttributeValue\":\"$SSO_USER\"}}" \
  --query UserId --output text)
ps_arn=""
for arn in $(aws sso-admin list-permission-sets --instance-arn "$instance" --query 'PermissionSets[]' --output text); do
  name=$(aws sso-admin describe-permission-set --instance-arn "$instance" --permission-set-arn "$arn" \
    --query 'PermissionSet.Name' --output text)
  [[ "$name" == "$PERMISSION_SET" ]] && ps_arn="$arn"
done
[[ -n "$ps_arn" ]] || { echo "permission set $PERMISSION_SET not found" >&2; exit 1; }

for env in tooling staging production; do
  name="safeship-$env"
  ou="$nonprod_ou"; [[ "$env" == production ]] && ou="$prod_ou"

  log "$name"
  id=$(account_id "$name")
  if [[ -z "$id" ]]; then
    echo "creating (takes a few minutes)"
    id=$(create_account "$name" "${local_part}+${name}@${domain}")
  fi
  echo "account $id"

  parent=$(aws organizations list-parents --child-id "$id" --query 'Parents[0].Id' --output text)
  if [[ "$parent" != "$ou" ]]; then
    aws organizations move-account --account-id "$id" --source-parent-id "$parent" --destination-parent-id "$ou"
    echo "moved to $ou"
  fi

  assigned=$(aws sso-admin list-account-assignments --instance-arn "$instance" --account-id "$id" \
    --permission-set-arn "$ps_arn" --query "AccountAssignments[?PrincipalId=='$user_id'].PrincipalId" --output text)
  if [[ -z "$assigned" ]]; then
    aws sso-admin create-account-assignment --instance-arn "$instance" --target-id "$id" \
      --target-type AWS_ACCOUNT --permission-set-arn "$ps_arn" \
      --principal-type USER --principal-id "$user_id" >/dev/null
    echo "SSO $PERMISSION_SET assigned to $SSO_USER"
  fi

  # Budgets live in the member account, so act through the role Organizations created there.
  creds=""
  for _ in 1 2 3 4 5 6; do # a brand-new account's role can take a minute to become assumable
    creds=$(aws sts assume-role --role-arn "arn:aws:iam::$id:role/OrganizationAccountAccessRole" \
      --role-session-name safeship-setup \
      --query 'Credentials.[AccessKeyId,SecretAccessKey,SessionToken]' --output text 2>/dev/null) && break
    sleep 20
  done
  [[ -n "$creds" ]] || { echo "cannot assume OrganizationAccountAccessRole in $id" >&2; exit 1; }
  read -r ak sk st <<<"$creds"
  if AWS_ACCESS_KEY_ID=$ak AWS_SECRET_ACCESS_KEY=$sk AWS_SESSION_TOKEN=$st env -u AWS_PROFILE \
     aws budgets describe-budget --account-id "$id" --budget-name safeship-monthly >/dev/null 2>&1; then
    echo "budget exists"
  else
    AWS_ACCESS_KEY_ID=$ak AWS_SECRET_ACCESS_KEY=$sk AWS_SESSION_TOKEN=$st env -u AWS_PROFILE \
    aws budgets create-budget --account-id "$id" \
      --budget "{\"BudgetName\":\"safeship-monthly\",\"BudgetType\":\"COST\",\"TimeUnit\":\"MONTHLY\",\"BudgetLimit\":{\"Amount\":\"$BUDGET_USD\",\"Unit\":\"USD\"}}" \
      --notifications-with-subscribers \
        "[{\"Notification\":{\"NotificationType\":\"ACTUAL\",\"ComparisonOperator\":\"GREATER_THAN\",\"Threshold\":80,\"ThresholdType\":\"PERCENTAGE\"},\"Subscribers\":[{\"SubscriptionType\":\"EMAIL\",\"Address\":\"$EMAIL_BASE\"}]},
          {\"Notification\":{\"NotificationType\":\"FORECASTED\",\"ComparisonOperator\":\"GREATER_THAN\",\"Threshold\":100,\"ThresholdType\":\"PERCENTAGE\"},\"Subscribers\":[{\"SubscriptionType\":\"EMAIL\",\"Address\":\"$EMAIL_BASE\"}]}]"
    echo "budget \$$BUDGET_USD/month created (alerts at 80% actual, 100% forecast)"
  fi
done

log "Accounts"
aws organizations list-accounts --query "Accounts[?starts_with(Name,'safeship-')].[Name,Id]" --output text
