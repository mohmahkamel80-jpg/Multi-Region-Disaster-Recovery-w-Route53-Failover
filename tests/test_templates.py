"""Static checks on the CloudFormation templates (no AWS account needed). cfn-lint runs separately in CI."""
import json
import os
import re
import subprocess

import pytest

import cfn_loader

NAMES = ["stackset-roles", "regional", "dns", "automation", "backup"]
T = {n: cfn_loader.load(f"templates/{n}.yaml") for n in NAMES}
REG, DNS, AUTO, BKP, ROLES = T["regional"], T["dns"], T["automation"], T["backup"], T["stackset-roles"]
PSEUDO = {"AWS::Region", "AWS::AccountId", "AWS::Partition", "AWS::NoValue", "AWS::StackName"}


def res(t, name):
    return t["Resources"][name]["Properties"]


def sub_text(node):
    return node["Fn::Sub"] if isinstance(node["Fn::Sub"], str) else node["Fn::Sub"][0]


# ---------------------------------------------------------------- generic
@pytest.mark.parametrize("name", NAMES)
def test_every_ref_and_getatt_resolves(name):
    t = T[name]
    known = set(t["Resources"]) | set(t.get("Parameters", {})) | PSEUDO
    for node in cfn_loader.walk(t):
        if isinstance(node, dict) and "Ref" in node:
            assert node["Ref"] in known, (name, node)
        if isinstance(node, dict) and "Fn::GetAtt" in node:
            target = node["Fn::GetAtt"]
            target = target.split(".")[0] if isinstance(target, str) else target[0]
            assert target in t["Resources"], (name, node)


@pytest.mark.parametrize("name", NAMES)
def test_sub_variables_are_defined(name):
    t = T[name]
    known = set(t["Resources"]) | set(t.get("Parameters", {})) | PSEUDO
    for node in cfn_loader.walk(t):
        if isinstance(node, dict) and "Fn::Sub" in node:
            local = set(node["Fn::Sub"][1]) if isinstance(node["Fn::Sub"], list) else set()
            for var in re.findall(r"\$\{([^!}]+)\}", sub_text(node)):
                assert var.split(".")[0] in known | local, (name, var)


@pytest.mark.parametrize("name", NAMES)
def test_conditions_used_exist(name):
    t = T[name]
    declared = set(t.get("Conditions", {}))
    for node in cfn_loader.walk(t):
        if isinstance(node, dict) and "Condition" in node and isinstance(node["Condition"], str):
            assert node["Condition"] in declared, (name, node)
        if isinstance(node, dict) and "Fn::If" in node:
            assert node["Fn::If"][0] in declared, (name, node)


# ---------------------------------------------------------------- StackSet roles
def test_stackset_role_names_are_the_ones_cloudformation_expects():
    assert res(ROLES, "StackSetAdministrationRole")["RoleName"] == "AWSCloudFormationStackSetAdministrationRole"
    assert res(ROLES, "StackSetExecutionRole")["RoleName"] == "AWSCloudFormationStackSetExecutionRole"
    trust = res(ROLES, "StackSetExecutionRole")["AssumeRolePolicyDocument"]["Statement"][0]["Principal"]
    assert trust == {"AWS": {"Fn::GetAtt": "StackSetAdministrationRole.Arn"}}


# ---------------------------------------------------------------- regional: role switching
def test_role_rules_pin_roles_to_regions():
    assert set(REG["Rules"]) == {"PrimaryRoleInPrimaryRegion", "SecondaryRoleInSecondaryRegion"}


def test_global_resources_exist_only_in_the_primary_stack():
    for name in ("GlobalCluster", "PrimaryCluster", "PrimaryInstance", "SessionsTable", "DbSecret", "ReplicationRole"):
        assert REG["Resources"][name]["Condition"] == "IsPrimary", name
    for name in ("SecondaryCluster", "SecondaryInstance", "ReplicationLagAlarm"):
        assert REG["Resources"][name]["Condition"] == "IsSecondary", name


def test_aurora_global_wiring():
    primary, secondary = res(REG, "PrimaryCluster"), res(REG, "SecondaryCluster")
    assert "GlobalClusterIdentifier" not in primary
    assert res(REG, "GlobalCluster")["SourceDBClusterIdentifier"] == {"Fn::GetAtt": "PrimaryCluster.DBClusterArn"}
    assert secondary["GlobalClusterIdentifier"] == res(REG, "GlobalCluster")["GlobalClusterIdentifier"]
    assert secondary["SourceRegion"] == {"Ref": "PrimaryRegion"}
    assert "MasterUserPassword" not in secondary and "MasterUsername" not in secondary
    for c in (primary, secondary):
        assert c["StorageEncrypted"] is True and "KmsKeyId" in c
        assert c["Engine"] == "aurora-mysql"
    assert "{{resolve:secretsmanager:" in primary["MasterUserPassword"]["Fn::Sub"]


def test_secret_is_replicated_to_the_secondary_region():
    assert res(REG, "DbSecret")["ReplicaRegions"] == [{"Region": {"Ref": "SecondaryRegion"}}]


def test_global_table_replicas_and_stream():
    p = res(REG, "SessionsTable")
    assert [r["Region"] for r in p["Replicas"]] == [{"Ref": "PrimaryRegion"}, {"Ref": "SecondaryRegion"}]
    assert p["StreamSpecification"]["StreamViewType"] == "NEW_AND_OLD_IMAGES"
    assert p["BillingMode"] == "PAY_PER_REQUEST"
    for r in p["Replicas"]:
        assert r["PointInTimeRecoverySpecification"]["PointInTimeRecoveryEnabled"] is True


# ---------------------------------------------------------------- regional: S3 replication
def test_bucket_is_versioned_private_and_encrypted():
    b = res(REG, "DataBucket")
    assert b["VersioningConfiguration"]["Status"] == "Enabled"
    assert all(b["PublicAccessBlockConfiguration"].values())
    assert b["BucketEncryption"]


def test_replication_rule_and_role():
    rep = res(REG, "DataBucket")["ReplicationConfiguration"]["Fn::If"]
    assert rep[0] == "ReplicationOn" and rep[2] == {"Ref": "AWS::NoValue"}
    config = rep[1]
    assert config["Role"] == {"Fn::GetAtt": "ReplicationRole.Arn"}
    rule = config["Rules"][0]
    assert rule["Status"] == "Enabled" and rule["Destination"]["Bucket"]["Fn::Sub"].endswith("${SecondaryRegion}")
    assert REG["Conditions"]["ReplicationOn"]["Fn::And"][0] == {"Fn::Condition": "IsPrimary"}
    stmts = res(REG, "ReplicationRole")["Policies"][0]["PolicyDocument"]["Statement"]
    actions = {a for s in stmts for a in s["Action"]}
    assert {"s3:ReplicateObject", "s3:ReplicateDelete", "s3:GetReplicationConfiguration",
            "s3:GetObjectVersionForReplication", "s3:ListBucket"} <= actions
    write = next(s for s in stmts if "s3:ReplicateObject" in s["Action"])
    assert "SecondaryRegion" in write["Resource"]["Fn::Sub"]  # writes only to the destination bucket


def test_replication_is_off_by_default_for_the_two_phase_deploy():
    assert REG["Parameters"]["EnableReplication"]["Default"] == "false"


# ---------------------------------------------------------------- regional: network and compute
def test_security_groups_form_a_chain():
    alb = res(REG, "AlbSecurityGroup")["SecurityGroupIngress"]
    assert [(i["FromPort"], i["CidrIp"]) for i in alb] == [(80, "0.0.0.0/0")]
    app = res(REG, "AppSecurityGroup")["SecurityGroupIngress"]
    assert all(i["SourceSecurityGroupId"] == {"Ref": "AlbSecurityGroup"} and "CidrIp" not in i for i in app)
    db = res(REG, "DbSecurityGroup")["SecurityGroupIngress"]
    assert [(i["FromPort"], i["SourceSecurityGroupId"]) for i in db] == [(3306, {"Ref": "AppSecurityGroup"})]


def test_database_subnets_have_no_internet_route():
    for assoc in [r for r in REG["Resources"].values() if r["Type"] == "AWS::EC2::SubnetRouteTableAssociation"]:
        assert assoc["Properties"]["SubnetId"] in ({"Ref": "PublicSubnetA"}, {"Ref": "PublicSubnetB"})


def test_subnets_are_large_enough():
    for name in ("PublicSubnetA", "DbSubnetA"):
        cidr = res(REG, name)["CidrBlock"]["Fn::Select"][1]["Fn::Cidr"]
        assert cidr[2] <= 8, "cidrBits above 8 would create subnets smaller than /24"


def test_asg_and_target_group_use_deep_health_check():
    tg = res(REG, "TargetGroup")
    assert tg["HealthCheckPath"] == "/health" and tg["Matcher"] == {"HttpCode": "200"}
    asg = res(REG, "AutoScalingGroup")
    assert asg["HealthCheckType"] == "ELB" and asg["AutoScalingGroupName"] == {"Fn::Sub": "${ProjectName}-asg"}
    assert {"Key": "Backup", "Value": "true", "PropagateAtLaunch": True} in asg["Tags"]


def test_instances_use_imds_v2_and_no_ssh():
    lt = res(REG, "LaunchTemplate")["LaunchTemplateData"]
    assert lt["MetadataOptions"]["HttpTokens"] == "required"
    for sg in ("AlbSecurityGroup", "AppSecurityGroup", "DbSecurityGroup"):
        assert all(i["FromPort"] != 22 for i in res(REG, sg)["SecurityGroupIngress"])


def test_instance_role_is_scoped():
    stmts = res(REG, "InstanceRole")["Policies"][0]["PolicyDocument"]["Statement"]
    for s in stmts:
        assert "*" not in json.dumps(s["Resource"]).replace("/*", "")
        assert not any(a.endswith(":*") for a in s["Action"])


def test_everything_that_holds_data_is_tagged_for_backup():
    tag = {"Key": "Backup", "Value": "true"}
    assert tag in res(REG, "DataBucket")["Tags"]
    assert tag in res(REG, "PrimaryCluster")["Tags"] and tag in res(REG, "SecondaryCluster")["Tags"]
    assert all(tag in r["Tags"] for r in res(REG, "SessionsTable")["Replicas"])


def user_data():
    sub = res(REG, "LaunchTemplate")["LaunchTemplateData"]["UserData"]["Fn::Base64"]["Fn::Sub"]
    return sub[0], sub[1]


def test_user_data_variables():
    text, local = user_data()
    assert set(local) == {"DbHost"}
    assert "${DbHost}" in text


def test_user_data_shell_and_python_are_valid(tmp_path):
    text, _ = user_data()
    text = re.sub(r"\$\{[^}]+\}", "x", text)
    script = tmp_path / "ud.sh"
    script.write_text(text)
    assert subprocess.run(["bash", "-n", str(script)]).returncode == 0
    code = re.search(r"<<'PYEOF'\n(.*?)\nPYEOF", text, re.S).group(1)
    compile(code, "app.py", "exec")
    assert '"/health"' in code or "/health" in code


# ---------------------------------------------------------------- DNS
def test_health_checks_target_the_load_balancers():
    for name, dns in (("PrimaryHealthCheck", "PrimaryAlbDnsName"), ("SecondaryHealthCheck", "SecondaryAlbDnsName")):
        c = res(DNS, name)["HealthCheckConfig"]
        assert c["Type"] == "HTTP" and c["ResourcePath"] == "/health" and c["Port"] == 80
        assert c["FullyQualifiedDomainName"] == {"Ref": dns}
    assert DNS["Parameters"]["HealthCheckInterval"]["Default"] == 10
    assert DNS["Parameters"]["FailureThreshold"]["Default"] == 3


def test_failover_records_in_both_modes():
    for kind in ("Cname", "Alias"):
        p, s = res(DNS, f"Primary{kind}Record"), res(DNS, f"Secondary{kind}Record")
        assert (p["Failover"], s["Failover"]) == ("PRIMARY", "SECONDARY")
        assert p["SetIdentifier"] != s["SetIdentifier"]
        assert p["HealthCheckId"] == {"Ref": "PrimaryHealthCheck"} and s["HealthCheckId"] == {"Ref": "SecondaryHealthCheck"}
        assert p["Name"] == s["Name"]
    assert res(DNS, "PrimaryCnameRecord")["TTL"] == {"Ref": "Ttl"}
    assert DNS["Parameters"]["Ttl"]["Default"] == 60
    assert res(DNS, "PrimaryAliasRecord")["AliasTarget"]["EvaluateTargetHealth"] is True
    assert DNS["Resources"]["PrimaryCnameRecord"]["Condition"] == "UseCname"
    assert DNS["Resources"]["PrimaryAliasRecord"]["Condition"] == "UseAlias"


def test_dns_stack_is_pinned_to_us_east_1():
    assert DNS["Rules"]["RequireUsEast1"]["Assertions"][0]["Assert"] == {"Fn::Equals": [{"Ref": "AWS::Region"}, "us-east-1"]}


def test_alarm_watches_the_route53_health_check():
    a = res(DNS, "PrimaryUnhealthyAlarm")
    assert (a["Namespace"], a["MetricName"]) == ("AWS/Route53", "HealthCheckStatus")
    assert a["Dimensions"][0]["Value"] == {"Ref": "PrimaryHealthCheck"}
    assert a["Threshold"] == 1 and a["ComparisonOperator"] == "LessThanThreshold"


def test_forward_rule_targets_the_dr_region_bus():
    rule = res(DNS, "ForwardRule")
    assert rule["EventPattern"]["detail"]["alarmName"] == [{"Ref": "PrimaryUnhealthyAlarm"}]
    assert "${AutomationRegion}" in rule["Targets"][0]["Arn"]["Fn::Sub"]
    stmt = res(DNS, "ForwardRole")["Policies"][0]["PolicyDocument"]["Statement"][0]
    assert stmt["Action"] == "events:PutEvents"


# ---------------------------------------------------------------- automation
def failover_env_names():
    src = open(os.path.join(cfn_loader.ROOT, "src", "failover", "failover.py"), encoding="utf-8").read()
    return set(re.findall(r'env(?:\.get)?\(?\[?"([A-Z_]+)"', src))


def test_lambda_gets_every_environment_variable_it_reads():
    needed = failover_env_names() - {"LOG_LEVEL"}
    provided = set(res(AUTO, "FailoverFunction")["Environment"]["Variables"])
    assert needed <= provided, needed - provided


def test_resource_names_agree_across_templates():
    env = res(AUTO, "FailoverFunction")["Environment"]["Variables"]
    assert env["GLOBAL_CLUSTER_ID"]["Fn::Sub"] == res(REG, "GlobalCluster")["GlobalClusterIdentifier"]["Fn::Sub"]
    assert env["ASG_NAME"]["Fn::Sub"] == res(REG, "AutoScalingGroup")["AutoScalingGroupName"]["Fn::Sub"]
    secondary_id = res(REG, "SecondaryCluster")["DBClusterIdentifier"]["Fn::Sub"]
    assert env["SECONDARY_CLUSTER_ARN"]["Fn::Sub"].endswith(":cluster:" + secondary_id)
    dest = res(BKP, "BackupPlan")["BackupPlan"]["BackupPlanRule"][0]["CopyActions"][0]["DestinationBackupVaultArn"]["Fn::Sub"]
    assert dest.endswith(":backup-vault:" + res(REG, "BackupVault")["BackupVaultName"]["Fn::Sub"])
    assert res(AUTO, "AlarmRule")["EventPattern"]["detail"]["alarmName"][0]["Fn::Sub"] == res(DNS, "PrimaryUnhealthyAlarm")["AlarmName"]["Fn::Sub"]


def test_runbook_handler_and_code_path_exist():
    p = res(AUTO, "FailoverFunction")
    module = p["Handler"].split(".")[0]
    assert os.path.exists(os.path.join(cfn_loader.ROOT, "templates", p["CodeUri"], module + ".py"))


def test_runbook_permissions_are_narrow():
    stmts = res(AUTO, "FailoverFunction")["Policies"][0]["Statement"]
    actions = {a for s in stmts for a in ([s["Action"]] if isinstance(s["Action"], str) else s["Action"])}
    assert actions == {"rds:DescribeGlobalClusters", "autoscaling:DescribeAutoScalingGroups", "rds:FailoverGlobalCluster",
                       "autoscaling:UpdateAutoScalingGroup", "route53:GetHealthCheckStatus", "sns:Publish"}
    wildcard = [s for s in stmts if s["Resource"] == "*"]
    assert all(set(s["Action"]) <= {"rds:DescribeGlobalClusters", "autoscaling:DescribeAutoScalingGroups"} for s in wildcard)


def test_runbook_defaults():
    assert AUTO["Parameters"]["AutoFailover"]["Default"] == "true"
    assert AUTO["Parameters"]["DryRun"]["Default"] == "false"
    assert res(AUTO, "AlarmRulePermission")["Principal"] == "events.amazonaws.com"


# ---------------------------------------------------------------- backup
def test_backup_plan_copies_to_the_secondary_vault():
    rules = res(BKP, "BackupPlan")["BackupPlan"]["BackupPlanRule"]
    assert [r["RuleName"] for r in rules] == ["daily", "weekly"]
    for r in rules:
        assert r["CopyActions"] and "Lifecycle" in r and r["TargetBackupVault"] == {"Fn::Sub": "${ProjectName}-vault"}


def test_backup_selection_uses_the_tag():
    sel = res(BKP, "BackupSelection")["BackupSelection"]
    assert sel["ListOfTags"] == [{"ConditionType": "STRINGEQUALS", "ConditionKey": "Backup", "ConditionValue": "true"}]
