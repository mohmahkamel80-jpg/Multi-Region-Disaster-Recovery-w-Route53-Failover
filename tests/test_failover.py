import json

import pytest

import failover

ARN = "arn:aws:rds:eu-west-1:111111111111:cluster:dr-app-secondary"
ENV = {"GLOBAL_CLUSTER_ID": "dr-app-global", "SECONDARY_CLUSTER_ARN": ARN, "ASG_NAME": "dr-app-asg",
       "TARGET_MIN": "2", "TARGET_DESIRED": "2", "TARGET_MAX": "6", "PRIMARY_HEALTH_CHECK_ID": "hc-1",
       "TOPIC_ARN": "arn:aws:sns:eu-west-1:111111111111:t", "AUTO_FAILOVER": "true", "DRY_RUN": "false"}
ALARM = {"source": "aws.cloudwatch", "detail": {"state": {"value": "ALARM"}}}


class FakeRoute53:
    def __init__(self, statuses):
        self.statuses = statuses

    def get_health_check_status(self, HealthCheckId):
        return {"HealthCheckObservations": [{"StatusReport": {"Status": s}} for s in self.statuses]}


class FakeAsg:
    def __init__(self, mn=1, desired=1, mx=6):
        self.group = {"MinSize": mn, "DesiredCapacity": desired, "MaxSize": mx}
        self.updates = []

    def describe_auto_scaling_groups(self, AutoScalingGroupNames):
        return {"AutoScalingGroups": [dict(self.group)]}

    def update_auto_scaling_group(self, **kw):
        self.updates.append(kw)


class FakeRds:
    def __init__(self, members):
        self.members = members
        self.failovers = []

    def describe_global_clusters(self, GlobalClusterIdentifier):
        return {"GlobalClusters": [{"GlobalClusterMembers": self.members}]}

    def failover_global_cluster(self, **kw):
        self.failovers.append(kw)


class FakeSns:
    def __init__(self):
        self.sent = []

    def publish(self, **kw):
        self.sent.append(kw)


@pytest.fixture
def world(monkeypatch):
    for k, v in ENV.items():
        monkeypatch.setenv(k, v)
    w = type("W", (), {})()
    w.r53 = FakeRoute53(["Failure: timeout"] * 6 + ["Success: HTTP 200"] * 2)
    w.asg = FakeAsg()
    w.rds = FakeRds([{"DBClusterArn": "arn:primary", "IsWriter": True}, {"DBClusterArn": ARN, "IsWriter": False}])
    w.sns = FakeSns()
    for name, fake in (("route53", w.r53), ("autoscaling", w.asg), ("rds", w.rds), ("sns", w.sns)):
        failover.set_client(name, fake)
    yield w
    for name in ("route53", "autoscaling", "rds", "sns"):
        failover.set_client(name, None)


def test_alarm_with_unhealthy_primary_fails_over(world):
    out = failover.handler(ALARM)
    assert out["status"] == "failed_over"
    assert world.asg.updates == [{"AutoScalingGroupName": "dr-app-asg", "MinSize": 2, "MaxSize": 6, "DesiredCapacity": 2}]
    assert world.rds.failovers == [{"GlobalClusterIdentifier": "dr-app-global", "TargetDbClusterIdentifier": ARN, "AllowDataLoss": True}]
    assert len(world.sns.sent) == 1


def test_healthy_primary_blocks_automatic_failover(world):
    world.r53.statuses = ["Success: HTTP 200"] * 5 + ["Failure: timeout"]
    out = failover.handler(ALARM)
    assert out["status"] == "skipped"
    assert world.asg.updates == [] and world.rds.failovers == []


def test_alarm_cannot_bypass_the_check_with_force(world):
    world.r53.statuses = ["Success: HTTP 200"] * 4
    out = failover.handler({**ALARM, "force": True})
    assert out["status"] == "skipped" and world.rds.failovers == []


def test_manual_force_skips_health_verification(world):
    world.r53.statuses = ["Success: HTTP 200"] * 4
    out = failover.handler({"force": True})
    assert out["status"] == "failed_over" and len(world.rds.failovers) == 1


def test_unverifiable_health_is_not_trusted(world, monkeypatch):
    monkeypatch.setenv("PRIMARY_HEALTH_CHECK_ID", "")
    out = failover.handler(ALARM)
    assert out["status"] == "skipped" and world.rds.failovers == []


def test_ok_state_is_ignored(world):
    out = failover.handler({"source": "aws.cloudwatch", "detail": {"state": {"value": "OK"}}})
    assert out["status"] == "ignored"


def test_auto_failover_off_only_notifies(world, monkeypatch):
    monkeypatch.setenv("AUTO_FAILOVER", "false")
    out = failover.handler(ALARM)
    assert out["status"] == "notify_only"
    assert world.rds.failovers == [] and world.asg.updates == [] and len(world.sns.sent) == 1


def test_dry_run_changes_nothing(world):
    out = failover.handler({"force": True, "dryRun": True})
    assert out["status"] == "dry_run"
    assert world.asg.updates == [] and world.rds.failovers == []
    assert [s["status"] for s in out["steps"]] == ["dry_run", "dry_run"]


def test_second_run_is_idempotent(world):
    world.asg.group.update(MinSize=2, DesiredCapacity=2)
    world.rds.members = [{"DBClusterArn": ARN, "IsWriter": True}]
    out = failover.handler(ALARM)
    assert [s["status"] for s in out["steps"]] == ["skipped", "skipped"]
    assert world.asg.updates == [] and world.rds.failovers == []


def test_detached_secondary_is_treated_as_promoted(world):
    world.rds.members = []
    out = failover.handler({"force": True})
    assert out["steps"][1]["status"] == "skipped"


def test_never_scales_down(world):
    world.asg.group.update(MinSize=3, DesiredCapacity=4, MaxSize=8)
    failover.handler({"force": True})
    assert world.asg.updates == [] or world.asg.updates[0]["DesiredCapacity"] >= 4


def test_failed_scaling_does_not_stop_database_promotion(world):
    def boom(**kw):
        raise RuntimeError("throttled")
    world.asg.update_auto_scaling_group = boom
    with pytest.raises(RuntimeError, match="incomplete"):
        failover.handler({"force": True})
    assert len(world.rds.failovers) == 1  # promotion still happened
    assert "failed" in world.sns.sent[0]["Subject"]


def test_notification_is_valid_json(world):
    failover.handler({"force": True})
    body = json.loads(world.sns.sent[0]["Message"])
    assert body["status"] == "failed_over"
