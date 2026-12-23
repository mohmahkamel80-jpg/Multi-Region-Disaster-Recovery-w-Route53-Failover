#!/usr/bin/env bash
# Simulate a primary-region application failure by scaling the primary Auto Scaling group to zero.
# The ALB then has no healthy targets and returns 503 on /health, so Route 53 marks the primary unhealthy.
#   ./scripts/simulate_outage.sh start     begin the outage
#   ./scripts/simulate_outage.sh stop      restore the primary ASG capacity
set -euo pipefail

PROJECT="${PROJECT:-dr-app}"
PRIMARY_REGION="${PRIMARY_REGION:-us-east-1}"
ASG="$PROJECT-asg"

case "${1:-}" in
  start)
    aws autoscaling update-auto-scaling-group --region "$PRIMARY_REGION" --auto-scaling-group-name "$ASG" \
      --min-size 0 --desired-capacity 0
    echo "Primary ASG scaled to 0 at $(date -u +%H:%M:%S)Z. Watch with scripts/watch_failover.py"
    ;;
  stop)
    aws autoscaling update-auto-scaling-group --region "$PRIMARY_REGION" --auto-scaling-group-name "$ASG" \
      --min-size "${MIN_SIZE:-2}" --desired-capacity "${DESIRED:-2}"
    echo "Primary ASG restored. See docs/runbook.md for failback: the database is NOT moved back automatically."
    ;;
  *)
    echo "usage: $0 start|stop" >&2
    exit 2
    ;;
esac
