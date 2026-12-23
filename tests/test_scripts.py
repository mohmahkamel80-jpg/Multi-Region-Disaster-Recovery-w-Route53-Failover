import importlib.util
import os

SCRIPTS = os.path.join(os.path.dirname(__file__), "..", "scripts")


def load(name):
    spec = importlib.util.spec_from_file_location(name, os.path.join(SCRIPTS, name + ".py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


watch = load("watch_failover")


def test_summary_of_a_clean_failover():
    samples = [(0, "us-east-1"), (5, "us-east-1"), (10, None), (15, None), (20, None), (25, "eu-west-1"), (30, "eu-west-1")]
    s = watch.summarise(samples)
    assert s["first_region"] == "us-east-1" and s["first_failure"] == 10
    assert s["recovered_in"] == "eu-west-1" and s["outage_seconds"] == 15 and s["failover_seconds"] == 15
    assert s["switches"] == [(25, "us-east-1", "eu-west-1")]


def test_summary_without_failure():
    s = watch.summarise([(0, "us-east-1"), (5, "us-east-1")])
    assert s["first_failure"] is None and s["outage_seconds"] is None and s["switches"] == []


def test_summary_when_same_region_recovers():
    s = watch.summarise([(0, "us-east-1"), (5, None), (10, "us-east-1")])
    assert s["outage_seconds"] == 5 and s["failover_seconds"] is None


def test_failures_before_the_first_answer_are_not_an_outage():
    s = watch.summarise([(0, None), (5, None), (10, "us-east-1")])
    assert s["first_failure"] is None


def test_deploy_script_orders_the_phases():
    text = open(os.path.join(SCRIPTS, "deploy.sh"), encoding="utf-8").read()
    order = ["stackset-roles.yaml", "create-stack-set", "RegionRole Primary", "RegionRole Secondary",
             "EnableReplication true", "templates/dns.yaml", "templates/automation.yaml", "templates/backup.yaml"]
    positions = [text.index(item) for item in order]
    assert positions == sorted(positions)
    assert text.index("create-stack-instances") < text.index('"${SECONDARY_OVERRIDES[@]}"')
