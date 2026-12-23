#!/usr/bin/env bash
# Tear everything down in dependency order. Deletes data in both regions.
set -uo pipefail

PROJECT="${PROJECT:-dr-app}"
PRIMARY_REGION="${PRIMARY_REGION:-us-east-1}"
SECONDARY_REGION="${SECONDARY_REGION:-eu-west-1}"
STACKSET="$PROJECT-regional"
ACCOUNT="$(aws sts get-caller-identity --query Account --output text)"

read -r -p "Delete the DR stacks, databases, buckets and backups of '$PROJECT' in both regions? [y/N] " answer
[ "$answer" = "y" ] || { echo "Aborted."; exit 1; }

delete_stack() {  # delete_stack <name> <region>
  aws cloudformation delete-stack --stack-name "$1" --region "$2"
  aws cloudformation wait stack-delete-complete --stack-name "$1" --region "$2"
}

empty_bucket() {  # empty_bucket <bucket> <region>  (versioned bucket: delete every version and marker)
  local b="$1" r="$2" tmp
  tmp="$(mktemp)"
  aws s3api list-object-versions --bucket "$b" --region "$r" --output json \
    --query '{Objects: [Versions, DeleteMarkers][].{Key: Key, VersionId: VersionId}}' > "$tmp" 2>/dev/null || { rm -f "$tmp"; return 0; }
  if grep -q '"Key"' "$tmp"; then
    aws s3api delete-objects --bucket "$b" --region "$r" --delete "file://$tmp" >/dev/null
  fi
  rm -f "$tmp"
}

empty_vault() {  # recovery points block vault deletion
  local vault="$PROJECT-vault" region="$1" arn
  for arn in $(aws backup list-recovery-points-by-backup-vault --backup-vault-name "$vault" --region "$region" \
      --query 'RecoveryPoints[].RecoveryPointArn' --output text 2>/dev/null); do
    aws backup delete-recovery-point --backup-vault-name "$vault" --recovery-point-arn "$arn" --region "$region" >/dev/null
  done
}

echo "Stacks that depend on the StackSet"
delete_stack "$PROJECT-backup" "$PRIMARY_REGION"
delete_stack "$PROJECT-dns" "$PRIMARY_REGION"
delete_stack "$PROJECT-automation" "$SECONDARY_REGION"

echo "Buckets and recovery points"
for r in "$PRIMARY_REGION" "$SECONDARY_REGION"; do
  empty_bucket "$PROJECT-data-$ACCOUNT-$r" "$r"
  empty_vault "$r"
done

echo "StackSet instances: secondary first (its Aurora cluster belongs to the primary's global cluster)"
for r in "$SECONDARY_REGION" "$PRIMARY_REGION"; do
  op="$(aws cloudformation delete-stack-instances --stack-set-name "$STACKSET" --accounts "$ACCOUNT" --regions "$r" \
    --no-retain-stacks --region "$PRIMARY_REGION" --query OperationId --output text)"
  while [ "$(aws cloudformation describe-stack-set-operation --stack-set-name "$STACKSET" --operation-id "$op" \
      --region "$PRIMARY_REGION" --query StackSetOperation.Status --output text)" = "RUNNING" ]; do sleep 20; done
done
aws cloudformation delete-stack-set --stack-set-name "$STACKSET" --region "$PRIMARY_REGION"
echo "Optional: delete the $PROJECT-stackset-roles stack. The Aurora secret has a recovery window unless force-deleted."
