# Route 53 failover routing, health checks and TTL

## Records

Two records share the name `app.example.com` and are distinguished by `SetIdentifier`:

| Record | Failover | Health check | Answered when |
|---|---|---|---|
| primary | PRIMARY | health check on the us-east-1 ALB | the primary health check is healthy |
| secondary | SECONDARY | health check on the eu-west-1 ALB | the primary is unhealthy (or no health check passes at all, then the secondary is returned anyway) |

`RecordMode` in `templates/dns.yaml` picks the record type:

| | CNAME mode (default) | Alias mode |
|---|---|---|
| TTL | you choose (`Ttl`, default 60 s) | fixed at 60 s, not configurable |
| Zone apex (`example.com`) | not allowed | allowed |
| Query charges | standard | free for alias to AWS resources |
| Extra failure signal | health check only | health check plus `EvaluateTargetHealth` on the ALB |

CNAME mode is the default because TTL tuning is a learning outcome. Use Alias for production unless you need a custom TTL.

## Health check

| Setting | Value | Why |
|---|---|---|
| Type | HTTP, port 80, path `/health` | the lab has no certificate; production should use HTTPS with ACM certificates in both regions |
| Target | the ALB DNS name | tests the whole region front door |
| Interval | 10 s (fast) | faster detection; costs a little more than the 30 s standard interval |
| Failure threshold | 3 | 3 consecutive failures, so detection takes about 30 s and one lost probe does not trigger failover |

`/health` is a **deep** check: the application returns 200 only if it can open a TCP connection to the Aurora endpoint. That catches database loss but also means a short database blip flips DNS. A shallow check (200 whenever the process runs) is more stable but misses dependency failures. Choose per application.

Route 53 health checkers probe from several AWS regions. A checker region is counted as failing or passing; the check is healthy when more than 18% of checkers consider it healthy (the AWS default), so one regional probing problem does not cause failover. The runbook applies its own stricter rule: a strict majority of checkers must report failure.

## DNS TTL tuning

Failover time seen by a client is roughly: detection time + remaining cache time.

| TTL | Faster failover | Cost of a low TTL |
|---|---|---|
| 300 s | slow: clients may keep the old answer for 5 minutes | few queries |
| 60 s (default here) | about 1 minute extra | more queries (about 5x vs 300 s) |
| 10 s | quick | many queries, and many resolvers ignore very low TTLs |

Caveats: some resolvers and clients (browsers, JVMs, mobile networks) cache longer than the TTL. DNS failover is therefore never instant for every user, and long-lived connections are not moved at all. Lower the TTL **before** a planned failover, not during it.

## Why the CloudWatch alarm lives in us-east-1

Route 53 publishes `HealthCheckStatus` to CloudWatch in us-east-1 only, so the alarm and its EventBridge forwarding rule are in `templates/dns.yaml` and must be deployed there. The runbook Lambda is in the DR region. If the whole of us-east-1 loses CloudWatch or EventBridge, DNS still fails over (Route 53 does that on its own) but the automatic runbook trigger may not arrive; the break-glass manual invocation in [runbook.md](runbook.md) covers that case.
