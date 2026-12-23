#!/usr/bin/env bash
# Deploy the whole DR stack in the right order. Needs: aws CLI, sam CLI, and these variables:
#   HOSTED_ZONE_ID   Route 53 hosted zone you own
#   RECORD_NAME      name inside that zone, for example app.example.com
# Optional: PROJECT (dr-app), PRIMARY_REGION (us-east-1), SECONDARY_REGION (eu-west-1),
#           DB_INSTANCE_CLASS, DB_ENGINE_VERSION, NOTIFY_EMAIL, AUTO_FAILOVER (true)
set -euo pipefail
cd "$(dirname "$0")/.."

: "${HOSTED_ZONE_ID:?set HOSTED_ZONE_ID}"
: "${RECORD_NAME:?set RECORD_NAME}"
PROJECT="${PROJECT:-dr-app}"
PRIMARY_REGION="${PRIMARY_REGION:-us-east-1}"
SECONDARY_REGION="${SECONDARY_REGION:-eu-west-1}"
STACKSET="$PROJECT-regional"
ACCOUNT="$(aws sts get-caller-identity --query Account --output text)"
DB_CLASS="${DB_INSTANCE_CLASS:-db.r6g.large}"
DB_VERSION="${DB_ENGINE_VERSION:-8.0.mysql_aurora.3.08.2}"
EMAIL="${NOTIFY_EMAIL:-}"

p() { echo "ParameterKey=$1,ParameterValue=$2"; }

wait_operation() {  # wait_operation <operation-id>
  local status
  while true; do
    status="$(aws cloudformation describe-stack-set-operation --stack-set-name "$STACKSET" --operation-id "$1" \
      --region "$PRIMARY_REGION" --query StackSetOperation.Status --output text)"
    case "$status" in
      SUCCEEDED) return 0 ;;
      RUNNING|QUEUED|STOPPING) sleep 20 ;;
      *) echo "StackSet operation ended with status $status" >&2
         aws cloudformation list-stack-set-operation-results --stack-set-name "$STACKSET" --operation-id "$1" \
           --region "$PRIMARY_REGION" --query 'Summaries[].[Region,Status,StatusReason]' --output text >&2
         return 1 ;;
    esac
  done
}

stack_output() {  # stack_output <region> <key>
  local stack_id
  stack_id="$(aws cloudformation describe-stack-instance --stack-set-name "$STACKSET" --stack-instance-account "$ACCOUNT" \
    --stack-instance-region "$1" --region "$PRIMARY_REGION" --query StackInstance.StackId --output text)"
  aws cloudformation describe-stacks --stack-name "$stack_id" --region "$1" \
    --query "Stacks[0].Outputs[?OutputKey=='$2'].OutputValue" --output text
}

echo "1/7 StackSet administration and execution roles"
aws cloudformation deploy --region "$PRIMARY_REGION" --stack-name "$PROJECT-stackset-roles" \
  --template-file templates/stackset-roles.yaml --capabilities CAPABILITY_NAMED_IAM --no-fail-on-empty-changeset

echo "2/7 StackSet"
if ! aws cloudformation describe-stack-set --stack-set-name "$STACKSET" --region "$PRIMARY_REGION" >/dev/null 2>&1; then
  aws cloudformation create-stack-set --stack-set-name "$STACKSET" --region "$PRIMARY_REGION" \
    --template-body file://templates/regional.yaml --capabilities CAPABILITY_IAM \
    --parameters "$(p ProjectName "$PROJECT")" "$(p RegionRole Primary)" "$(p PrimaryRegion "$PRIMARY_REGION")" \
      "$(p SecondaryRegion "$SECONDARY_REGION")" "$(p DbInstanceClass "$DB_CLASS")" "$(p DbEngineVersion "$DB_VERSION")" \
      "$(p AlarmEmail "$EMAIL")"
fi

PRIMARY_OVERRIDES=("$(p RegionRole Primary)" "$(p VpcCidr 10.0.0.0/16)" "$(p MinSize 2)" "$(p DesiredCapacity 2)")
SECONDARY_OVERRIDES=("$(p RegionRole Secondary)" "$(p VpcCidr 10.1.0.0/16)" "$(p MinSize 1)" "$(p DesiredCapacity 1)")

echo "3/7 Primary region instance (builds Aurora, global cluster and global table; about 20-30 minutes)"
if ! aws cloudformation describe-stack-instance --stack-set-name "$STACKSET" --stack-instance-account "$ACCOUNT" \
     --stack-instance-region "$PRIMARY_REGION" --region "$PRIMARY_REGION" >/dev/null 2>&1; then
  op="$(aws cloudformation create-stack-instances --stack-set-name "$STACKSET" --accounts "$ACCOUNT" \
    --regions "$PRIMARY_REGION" --region "$PRIMARY_REGION" --parameter-overrides "${PRIMARY_OVERRIDES[@]}" \
    --query OperationId --output text)"
  wait_operation "$op"
fi

echo "4/7 Secondary region instance (needs the global cluster from step 3)"
if ! aws cloudformation describe-stack-instance --stack-set-name "$STACKSET" --stack-instance-account "$ACCOUNT" \
     --stack-instance-region "$SECONDARY_REGION" --region "$PRIMARY_REGION" >/dev/null 2>&1; then
  op="$(aws cloudformation create-stack-instances --stack-set-name "$STACKSET" --accounts "$ACCOUNT" \
    --regions "$SECONDARY_REGION" --region "$PRIMARY_REGION" --parameter-overrides "${SECONDARY_OVERRIDES[@]}" \
    --query OperationId --output text)"
  wait_operation "$op"
fi

echo "5/7 Phase 2: switch on S3 replication (the destination bucket exists now)"
op="$(aws cloudformation update-stack-instances --stack-set-name "$STACKSET" --accounts "$ACCOUNT" \
  --regions "$PRIMARY_REGION" --region "$PRIMARY_REGION" \
  --parameter-overrides "${PRIMARY_OVERRIDES[@]}" "$(p EnableReplication true)" --query OperationId --output text)"
wait_operation "$op"

PRIMARY_ALB="$(stack_output "$PRIMARY_REGION" AlbDnsName)"
PRIMARY_ZONE="$(stack_output "$PRIMARY_REGION" AlbHostedZoneId)"
SECONDARY_ALB="$(stack_output "$SECONDARY_REGION" AlbDnsName)"
SECONDARY_ZONE="$(stack_output "$SECONDARY_REGION" AlbHostedZoneId)"

echo "6/7 Route 53 failover records, health checks, alarm and event forwarding"
aws cloudformation deploy --region "$PRIMARY_REGION" --stack-name "$PROJECT-dns" --template-file templates/dns.yaml \
  --no-fail-on-empty-changeset --parameter-overrides ProjectName="$PROJECT" HostedZoneId="$HOSTED_ZONE_ID" \
  RecordName="$RECORD_NAME" PrimaryAlbDnsName="$PRIMARY_ALB" PrimaryAlbHostedZoneId="$PRIMARY_ZONE" \
  SecondaryAlbDnsName="$SECONDARY_ALB" SecondaryAlbHostedZoneId="$SECONDARY_ZONE" AutomationRegion="$SECONDARY_REGION" \
  --capabilities CAPABILITY_IAM
HC_ID="$(aws cloudformation describe-stacks --stack-name "$PROJECT-dns" --region "$PRIMARY_REGION" \
  --query "Stacks[0].Outputs[?OutputKey=='PrimaryHealthCheckId'].OutputValue" --output text)"

echo "7/7 Failover automation (DR region) and the backup plan"
sam build --template-file templates/automation.yaml
sam deploy --stack-name "$PROJECT-automation" --region "$SECONDARY_REGION" --resolve-s3 --capabilities CAPABILITY_IAM \
  --no-confirm-changeset --no-fail-on-empty-changeset \
  --parameter-overrides ProjectName="$PROJECT" PrimaryHealthCheckId="$HC_ID" AutoFailover="${AUTO_FAILOVER:-true}" \
  NotificationEmail="$EMAIL"
aws cloudformation deploy --region "$PRIMARY_REGION" --stack-name "$PROJECT-backup" --template-file templates/backup.yaml \
  --capabilities CAPABILITY_IAM --no-fail-on-empty-changeset \
  --parameter-overrides ProjectName="$PROJECT" SecondaryRegion="$SECONDARY_REGION"

echo
echo "Done. Test: curl http://$RECORD_NAME/info   (DNS and health checks need a minute or two to settle)"
