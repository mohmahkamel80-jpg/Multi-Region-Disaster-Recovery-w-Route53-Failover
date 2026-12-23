# The four AWS DR strategies compared

AWS describes four strategies on a spectrum. Moving right costs more and recovers faster. RPO is how much data you can lose, RTO is how long you are down. The figures below follow the AWS Well-Architected reliability guidance; they are targets, and your own numbers depend on the workload and on rehearsals.

| | Backup and restore | Pilot light | Warm standby | Multi-site active-active |
|---|---|---|---|---|
| RPO | hours | minutes | seconds to minutes | near zero |
| RTO | hours (often 24 h+) | tens of minutes | minutes | near zero |
| What runs in the DR region | nothing, only backups | data stores replicated; app servers off | everything, at minimum size | everything, at full size, taking traffic |
| Recovery action | rebuild from IaC, restore data | start app tier, scale up, switch DNS | scale up, switch DNS | none (remove the failed region from routing) |
| Relative cost | $ | $$ | $$$ | $$$$ |
| Complexity | low | medium | medium | high (data conflicts, global consistency) |
| Typical fit | internal tools, dev/test, long tolerable downtime | important apps that can accept some downtime | business-critical apps with minute-level RTO | revenue-critical, near-zero downtime |

## How the strategies differ in practice

**Backup and restore.** Cheapest. Backups (AWS Backup, S3 versioning) are copied to another region. After a disaster you redeploy infrastructure and restore data. Recovery time is dominated by restore time and by how well you rehearsed.

**Pilot light.** The data layer is live in the DR region (for example an Aurora secondary cluster) but compute is switched off or absent. Like the pilot flame of a gas heater, it can ignite the rest. Recovery means starting and scaling compute, then switching traffic.

**Warm standby.** A complete but scaled-down copy runs all the time and can serve traffic (even at reduced capacity) immediately. Recovery is mostly scaling up and promoting the database. **This is what the project implements.**

**Multi-site active-active.** Both regions serve users all the time. A regional failure only shifts traffic. It needs conflict handling (here DynamoDB global tables, which resolve concurrent writes with last-writer-wins) and a database that accepts writes in both regions (Aurora Global Database with write forwarding, or DynamoDB). It is the most expensive and the hardest to get right.

## Where this project sits

| Component | Behaviour | Strategy it demonstrates |
|---|---|---|
| Aurora Global Database | live secondary cluster with one reader instance, lag typically under 1 second | warm standby (a pilot light would run the cluster without instances) |
| EC2 Auto Scaling group | 1 instance in eu-west-1 vs 2 in us-east-1; runbook raises capacity | warm standby |
| DynamoDB global tables | both regions accept writes | active-active for this one table |
| S3 cross-region replication | continuous, asynchronous | all strategies except backup-only |
| AWS Backup with cross-region copy | daily and weekly recovery points in eu-west-1 | backup and restore, as the last line of defence |
| Route 53 failover records | automatic DNS switch | all strategies except backup-only |

A real design usually mixes strategies per tier: critical data replicated continuously, less critical components restored from backup.

## Estimated timeline of this implementation

These are design estimates from service behaviour and the template's settings, not measurements. Measure your own with `scripts/watch_failover.py` and `scripts/simulate_outage.sh`.

| Time after the primary fails | What happens |
|---|---|
| 0 s | ALB has no healthy targets, `/health` returns 503 |
| about 30 s | Route 53 health checkers have seen 3 consecutive failures (10 s interval) and mark the primary unhealthy |
| about 30 s to 90 s | Route 53 answers with the SECONDARY record; clients see it as their cached answer expires (TTL 60 s) |
| about 2 to 3 min | CloudWatch alarm (2 x 60 s periods) fires; EventBridge forwards it to eu-west-1; the runbook starts |
| about 3 to 5 min | extra standby instances boot and pass ALB health checks |
| about 3 to 6 min | Aurora unplanned failover completes (1 to 2 minutes of API work plus the promotion) |

User-visible consequence: traffic reaches the standby after about 1 to 2 minutes, but **writes to Aurora only work after the promotion**, and capacity is limited to the single standby instance until scaling finishes. Plan for a degraded, read-mostly window of several minutes. The target RTO of "about 5 to 10 minutes" in the diagram refers to full capacity with a writable database.

## Choosing RPO and RTO targets

1. Ask the business what an hour of downtime and an hour of lost data cost.
2. Pick the cheapest strategy whose RPO and RTO meet that, per workload tier.
3. Rehearse. An untested runbook has an unknown RTO.
4. Remember that replication does not protect against corruption or accidental deletion; that is what backups and PITR are for.
