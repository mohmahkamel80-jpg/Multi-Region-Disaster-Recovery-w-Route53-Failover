"""Failover runbook, runs in the DR region (eu-west-1).

Triggered by EventBridge when the CloudWatch alarm on the Route 53 health check goes to ALARM, or
invoked by hand (break-glass) with {"force": true}. Steps are idempotent so retries are safe:

1. verify that the primary really looks unhealthy (Route 53 health checker majority)
2. scale the warm-standby Auto Scaling group up (slowest step, so it starts first)
3. promote the Aurora secondary cluster (unplanned global database failover, accepts data loss)
4. publish the outcome to SNS

Route 53 itself switches DNS without this function; the function handles what DNS cannot.
boto3 is imported lazily so the tests can run with fakes.
"""
import json
import logging
import os

LOG = logging.getLogger()
LOG.setLevel(os.environ.get("LOG_LEVEL", "INFO"))

_clients = {}
_overrides = {}


def client(name):
    if name in _overrides:
        return _overrides[name]
    if name not in _clients:
        import boto3

        _clients[name] = boto3.client(name)
    return _clients[name]


def set_client(name, fake):
    """Test hook. Pass None to remove the override."""
    if fake is None:
        _overrides.pop(name, None)
    else:
        _overrides[name] = fake


def _flag(value):
    return str(value).strip().lower() == "true"


def config():
    env = os.environ
    return {
        "global_cluster": env["GLOBAL_CLUSTER_ID"],
        "secondary_cluster_arn": env["SECONDARY_CLUSTER_ARN"],
        "asg": env["ASG_NAME"],
        "target_min": int(env["TARGET_MIN"]),
        "target_desired": int(env["TARGET_DESIRED"]),
        "target_max": int(env["TARGET_MAX"]),
        "health_check_id": env.get("PRIMARY_HEALTH_CHECK_ID", ""),
        "topic_arn": env.get("TOPIC_ARN", ""),
        "auto": _flag(env.get("AUTO_FAILOVER", "true")),
        "dry_run": _flag(env.get("DRY_RUN", "false")),
    }


def primary_is_unhealthy(health_check_id):
    """True/False from the Route 53 health checkers' majority, None when it cannot be verified."""
    if not health_check_id:
        return None
    reports = client("route53").get_health_check_status(HealthCheckId=health_check_id)["HealthCheckObservations"]
    if not reports:
        return None
    ok = sum(1 for r in reports if r["StatusReport"]["Status"].startswith("Success"))
    return (len(reports) - ok) > ok


def scale_asg(cfg, dry_run):
    asg = client("autoscaling")
    groups = asg.describe_auto_scaling_groups(AutoScalingGroupNames=[cfg["asg"]])["AutoScalingGroups"]
    if not groups:
        raise RuntimeError(f"Auto Scaling group {cfg['asg']} not found")
    group = groups[0]
    new_min = max(cfg["target_min"], group["MinSize"])
    new_desired = max(cfg["target_desired"], group["DesiredCapacity"])
    new_max = max(cfg["target_max"], group["MaxSize"], new_desired)
    if group["MinSize"] >= new_min and group["DesiredCapacity"] >= new_desired and group["MaxSize"] >= new_max:
        return {"step": "scale_asg", "status": "skipped", "detail": "already at or above target capacity"}
    detail = f"min {group['MinSize']}->{new_min}, desired {group['DesiredCapacity']}->{new_desired}, max {group['MaxSize']}->{new_max}"
    if dry_run:
        return {"step": "scale_asg", "status": "dry_run", "detail": detail}
    asg.update_auto_scaling_group(AutoScalingGroupName=cfg["asg"], MinSize=new_min, MaxSize=new_max,
                                  DesiredCapacity=new_desired)
    return {"step": "scale_asg", "status": "done", "detail": detail}


def promote_database(cfg, dry_run):
    rds = client("rds")
    clusters = rds.describe_global_clusters(GlobalClusterIdentifier=cfg["global_cluster"])["GlobalClusters"]
    members = clusters[0]["GlobalClusterMembers"] if clusters else []
    mine = [m for m in members if m["DBClusterArn"] == cfg["secondary_cluster_arn"]]
    if not mine:
        return {"step": "promote_database", "status": "skipped", "detail": "secondary is no longer a member (already promoted)"}
    if mine[0].get("IsWriter"):
        return {"step": "promote_database", "status": "skipped", "detail": "secondary is already the writer"}
    if dry_run:
        return {"step": "promote_database", "status": "dry_run", "detail": "would fail over the global cluster (AllowDataLoss)"}
    rds.failover_global_cluster(GlobalClusterIdentifier=cfg["global_cluster"],
                                TargetDbClusterIdentifier=cfg["secondary_cluster_arn"], AllowDataLoss=True)
    return {"step": "promote_database", "status": "done", "detail": "global cluster failover started"}


def notify(cfg, subject, body):
    if not cfg["topic_arn"]:
        return
    try:
        client("sns").publish(TopicArn=cfg["topic_arn"], Subject=subject[:99], Message=json.dumps(body, indent=2))
    except Exception:
        LOG.exception("Could not publish the notification")


def handler(event, context=None):
    cfg = config()
    is_alarm = event.get("source") == "aws.cloudwatch"
    force = bool(event.get("force")) and not is_alarm  # alarms can never skip the safety check
    dry_run = cfg["dry_run"] or bool(event.get("dryRun"))

    if is_alarm:
        state = event.get("detail", {}).get("state", {}).get("value")
        if state != "ALARM":
            return {"status": "ignored", "reason": f"alarm state {state}"}
        if not cfg["auto"]:
            notify(cfg, "DR: primary alarm fired, manual failover needed",
                   {"action": "invoke this function with {\"force\": true} to fail over"})
            return {"status": "notify_only", "reason": "AUTO_FAILOVER is false"}

    if not force:
        unhealthy = primary_is_unhealthy(cfg["health_check_id"])
        if unhealthy is None:
            notify(cfg, "DR: cannot verify primary health", {"action": "invoke with {\"force\": true} if you are sure"})
            return {"status": "skipped", "reason": "primary health could not be verified"}
        if not unhealthy:
            return {"status": "skipped", "reason": "primary is healthy according to Route 53"}

    steps = []
    failed = False
    for step in (scale_asg, promote_database):  # scaling first: instances take longest to become ready
        try:
            steps.append(step(cfg, dry_run))
        except Exception as exc:
            LOG.exception("Step %s failed", step.__name__)
            failed = True
            steps.append({"step": step.__name__, "status": "failed", "detail": type(exc).__name__})
    status = "failed" if failed else ("dry_run" if dry_run else "failed_over")
    result = {"status": status, "steps": steps}
    notify(cfg, f"DR failover {status}", result)
    if failed:
        raise RuntimeError("Failover incomplete: " + json.dumps(steps))  # lets EventBridge retry the idempotent steps
    return result
