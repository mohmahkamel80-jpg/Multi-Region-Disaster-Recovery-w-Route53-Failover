# Failover, drill and failback runbook

## What happens automatically

1. Route 53 detects the unhealthy primary and starts answering with the SECONDARY record. **No automation involved.**
2. The `dr-app-primary-unhealthy` alarm fires (us-east-1), EventBridge forwards it, and the `dr-app-failover` Lambda in eu-west-1:
   1. re-checks the primary through the Route 53 health checkers (a healthy majority cancels the run; an alarm can never skip this check),
   2. raises the standby Auto Scaling group to the production minimum and desired capacity (never lowers it),
   3. promotes the Aurora secondary cluster with an unplanned global database failover (`AllowDataLoss=true`),
   4. publishes the result to the SNS topic.
3. The steps are idempotent, and a failed step does not block the other. If a step fails, the function raises, so EventBridge retries it.

Set `AutoFailover=false` on the automation stack if your organisation requires a human to approve database promotion. The alarm then only sends a notification with the command below.

## Manual failover (break-glass)

Use this when the alarm path is unavailable or you want to fail over deliberately:

```bash
aws lambda invoke --region eu-west-1 --function-name dr-app-failover \
  --cli-binary-format raw-in-base64-out --payload '{"force": true}' out.json && cat out.json
```

`force` skips the health verification, so use it only when you are sure. Add `"dryRun": true` to see the plan without changing anything.

## Verify

```bash
dig +short app.example.com                                   # which ALB is returned
curl -s http://app.example.com/info                          # region, role, dependency checks
aws autoscaling describe-auto-scaling-groups --region eu-west-1 --auto-scaling-group-names dr-app-asg \
  --query 'AutoScalingGroups[0].[MinSize,DesiredCapacity,Instances[].LifecycleState]'
aws rds describe-global-clusters --region eu-west-1 --global-cluster-identifier dr-app-global \
  --query 'GlobalClusters[0].GlobalClusterMembers[].[DBClusterArn,IsWriter]'
```

After a successful unplanned failover the eu-west-1 cluster is the writer, and the old us-east-1 cluster is no longer a member.

## Drill (rehearsal)

1. Open the application and confirm `/info` shows `us-east-1`.
2. Start measuring: `python3 scripts/watch_failover.py http://app.example.com`.
3. Optional first run with `DryRun=true` on the automation stack to check IAM and logic without side effects.
4. Simulate the outage: `./scripts/simulate_outage.sh start`.
5. Watch the answers change region, the Lambda logs (`/aws/lambda/dr-app-failover`) and the SNS email.
6. Record: time to first secondary answer, time to full capacity, time until writes succeed.
7. Restore: see failback.

If the Lambda reports `AccessDenied` for the Aurora step, read the CloudTrail event for the denied RDS action and extend the function's policy in `templates/automation.yaml`; the exact permissions the managed global failover needs are one of the things this repository has not been able to verify against a real account.

## Failback

An unplanned failover detaches the old primary cluster from the global database. It is now an independent cluster with stale, possibly divergent data. Do **not** simply point traffic back at it. A safe sequence:

1. Wait until us-east-1 is healthy again (ALB, EC2, VPC) and decide to return. There is no rush; running in eu-west-1 is fine.
2. Re-create a us-east-1 secondary cluster that replicates from the (now primary) eu-west-1 cluster:
   ```bash
   aws rds create-db-cluster --region us-east-1 --db-cluster-identifier dr-app-primary-rebuilt \
     --engine aurora-mysql --engine-version <same version> --global-cluster-identifier dr-app-global \
     --db-subnet-group-name <subnet group> --vpc-security-group-ids <db sg> --storage-encrypted --kms-key-id <key> \
     --source-region eu-west-1
   aws rds create-db-instance --region us-east-1 --db-cluster-identifier dr-app-primary-rebuilt \
     --db-instance-identifier dr-app-primary-rebuilt-1 --db-instance-class db.r6g.large --engine aurora-mysql
   ```
3. When the replication lag metric is near zero, run a **planned switchover** (no data loss):
   `aws rds switchover-global-cluster --region eu-west-1 --global-cluster-identifier dr-app-global --target-db-cluster-identifier <rebuilt cluster arn>`.
4. Restore the us-east-1 ASG (`./scripts/simulate_outage.sh stop`, or the real capacity). Route 53 returns to the primary after its health check passes again and the TTL expires.
5. Scale the eu-west-1 ASG back to the warm standby size and delete the stale old us-east-1 cluster.
6. Reconcile CloudFormation: the stacks no longer match reality (the primary cluster resource is now a different cluster). For this lab the easiest path is to delete and redeploy; in production, import the rebuilt cluster into the stack or manage the Aurora global database in its own stack. **This failback procedure has not been tested.**

DynamoDB and S3 need no failback work: DynamoDB global tables replicate in both directions, and S3 replication runs primary to secondary only, so objects written in eu-west-1 during the outage are **not** copied back automatically. Add a reverse replication rule (needs the same versioning and an IAM role) or copy them with `aws s3 sync` before declaring failback complete.

## After the event

Write down the timeline, compare it with the RTO/RPO targets, fix what slowed you down, and rehearse again.
