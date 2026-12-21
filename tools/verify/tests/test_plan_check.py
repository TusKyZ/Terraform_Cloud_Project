"""Unit tests for Terraform JSON plan verification (including cdn null==null blind spot)."""

from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from cloud_verify.cli import main
from cloud_verify.models import CheckStatus, ProfileName
from cloud_verify.plan_check import (
    MANAGED_ALL_VIEWER_POLICY_ID,
    MANAGED_CACHING_DISABLED_POLICY_ID,
    MANAGED_SECURITY_HEADERS_POLICY_ID,
    check_plan_dict,
    check_plan_file,
)


def make_valid_plan(*, profile: ProfileName = ProfileName.PROD) -> dict[str, object]:
    """Build a realistic terraform show -json document matching wordpress-aws-terraform."""
    is_prod = profile == ProfileName.PROD
    prefix = "web-school-prod" if is_prod else "web-school-demo"

    return {
        "format_version": "1.2",
        "terraform_version": "1.11.4",
        "planned_values": {
            "root_module": {
                "resources": [
                    {
                        "address": "random_password.origin_verify",
                        "mode": "managed",
                        "type": "random_password",
                        "name": "origin_verify",
                        "provider_name": "registry.terraform.io/hashicorp/random",
                        "values": {"length": 32, "special": False},
                    }
                ],
                "child_modules": [
                    {
                        "address": "module.cdn",
                        "resources": [
                            {
                                "address": "module.cdn.data.aws_cloudfront_cache_policy.caching_disabled",
                                "mode": "data",
                                "type": "aws_cloudfront_cache_policy",
                                "name": "caching_disabled",
                                "provider_name": "registry.terraform.io/hashicorp/aws",
                                "values": {
                                    "id": MANAGED_CACHING_DISABLED_POLICY_ID,
                                    "name": "Managed-CachingDisabled",
                                },
                            },
                            {
                                "address": "module.cdn.data.aws_cloudfront_origin_request_policy.all_viewer",
                                "mode": "data",
                                "type": "aws_cloudfront_origin_request_policy",
                                "name": "all_viewer",
                                "provider_name": "registry.terraform.io/hashicorp/aws",
                                "values": {
                                    "id": MANAGED_ALL_VIEWER_POLICY_ID,
                                    "name": "Managed-AllViewer",
                                },
                            },
                            {
                                "address": "module.cdn.aws_cloudfront_distribution.this",
                                "mode": "managed",
                                "type": "aws_cloudfront_distribution",
                                "name": "this",
                                "provider_name": "registry.terraform.io/hashicorp/aws",
                                "values": {
                                    "enabled": True,
                                    "origin": [
                                        {
                                            "origin_id": "alb",
                                            "domain_name": "origin.webschool.example",
                                            "custom_origin_config": [
                                                {
                                                    "http_port": 80,
                                                    "https_port": 443,
                                                    "origin_protocol_policy": "https-only",
                                                    "origin_ssl_protocols": ["TLSv1.2"],
                                                }
                                            ],
                                            "custom_header": [
                                                {
                                                    "name": "X-Origin-Verify",
                                                    "value": "FakeOriginSecretValue0123456789ab",
                                                }
                                            ],
                                        }
                                    ],
                                    "default_cache_behavior": [
                                        {
                                            "target_origin_id": "alb",
                                            "viewer_protocol_policy": "redirect-to-https",
                                            "cache_policy_id": MANAGED_CACHING_DISABLED_POLICY_ID,
                                            "origin_request_policy_id": MANAGED_ALL_VIEWER_POLICY_ID,
                                            "response_headers_policy_id": MANAGED_SECURITY_HEADERS_POLICY_ID,
                                        }
                                    ],
                                    "ordered_cache_behavior": [
                                        {
                                            "path_pattern": "/wp-content/*",
                                            "viewer_protocol_policy": "redirect-to-https",
                                            "origin_request_policy_id": None,
                                        },
                                        {
                                            "path_pattern": "/wp-includes/*",
                                            "viewer_protocol_policy": "redirect-to-https",
                                            "origin_request_policy_id": None,
                                        },
                                    ],
                                },
                            },
                        ],
                    },
                    {
                        "address": "module.compute",
                        "resources": [
                            {
                                "address": "module.compute.aws_launch_template.this",
                                "mode": "managed",
                                "type": "aws_launch_template",
                                "name": "this",
                                "provider_name": "registry.terraform.io/hashicorp/aws",
                                "values": {
                                    "name": f"{prefix}-app-lt",
                                    "metadata_options": [
                                        {
                                            "http_endpoint": "enabled",
                                            "http_tokens": "required",
                                            "http_put_response_hop_limit": 1,
                                        }
                                    ],
                                },
                            }
                        ],
                    },
                    {
                        "address": "module.database",
                        "resources": [
                            {
                                "address": "module.database.random_id.final_snapshot",
                                "mode": "managed",
                                "type": "random_id",
                                "name": "final_snapshot",
                                "provider_name": "registry.terraform.io/hashicorp/random",
                                "values": {"byte_length": 4, "hex": "a1b2c3d4"},
                            },
                            {
                                "address": "module.database.aws_db_instance.this",
                                "mode": "managed",
                                "type": "aws_db_instance",
                                "name": "this",
                                "provider_name": "registry.terraform.io/hashicorp/aws",
                                "values": {
                                    "identifier": f"{prefix}-db",
                                    "storage_encrypted": True,
                                    "publicly_accessible": False,
                                    "multi_az": True,
                                    "manage_master_user_password": True,
                                    "deletion_protection": is_prod,
                                    "skip_final_snapshot": not is_prod,
                                    "final_snapshot_identifier": f"{prefix}-db-final-a1b2c3d4",
                                },
                            },
                        ],
                    },
                    {
                        "address": "module.alb",
                        "resources": [
                            {
                                "address": "module.alb.aws_lb.this",
                                "mode": "managed",
                                "type": "aws_lb",
                                "name": "this",
                                "provider_name": "registry.terraform.io/hashicorp/aws",
                                "values": {
                                    "name": f"{prefix}-alb",
                                    "drop_invalid_header_fields": True,
                                    "enable_deletion_protection": is_prod,
                                },
                            },
                            {
                                "address": "module.alb.aws_lb_listener.https",
                                "mode": "managed",
                                "type": "aws_lb_listener",
                                "name": "https",
                                "provider_name": "registry.terraform.io/hashicorp/aws",
                                "values": {
                                    "port": 443,
                                    "protocol": "HTTPS",
                                    "ssl_policy": "ELBSecurityPolicy-TLS13-1-2-Res-PQ-2025-09",
                                    "default_action": [
                                        {
                                            "type": "fixed-response",
                                            "fixed_response": [
                                                {
                                                    "content_type": "text/plain",
                                                    "message_body": "Forbidden",
                                                    "status_code": "403",
                                                }
                                            ],
                                        }
                                    ],
                                },
                            },
                            {
                                "address": "module.alb.aws_lb_listener_rule.origin_verify",
                                "mode": "managed",
                                "type": "aws_lb_listener_rule",
                                "name": "origin_verify",
                                "provider_name": "registry.terraform.io/hashicorp/aws",
                                "values": {
                                    "priority": 100,
                                    "condition": [
                                        {
                                            "http_header": [
                                                {
                                                    "http_header_name": "X-Origin-Verify",
                                                    "values": ["FakeOriginSecretValue0123456789ab"],
                                                }
                                            ]
                                        }
                                    ],
                                },
                            },
                            {
                                "address": "module.alb.aws_lb_target_group.app",
                                "mode": "managed",
                                "type": "aws_lb_target_group",
                                "name": "app",
                                "provider_name": "registry.terraform.io/hashicorp/aws",
                                "values": {
                                    "port": 80,
                                    "protocol": "HTTP",
                                    "health_check": [
                                        {
                                            "path": "/license.txt",
                                            "matcher": "200",
                                            "interval": 15,
                                            "healthy_threshold": 2,
                                        }
                                    ],
                                },
                            },
                        ],
                    },
                    {
                        "address": "module.security",
                        "resources": [
                            {
                                "address": "module.security.aws_security_group.alb",
                                "mode": "managed",
                                "type": "aws_security_group",
                                "name": "alb",
                                "provider_name": "registry.terraform.io/hashicorp/aws",
                                "values": {"id": "sg-alb", "ingress": []},
                            },
                            {
                                "address": "module.security.aws_security_group.app",
                                "mode": "managed",
                                "type": "aws_security_group",
                                "name": "app",
                                "provider_name": "registry.terraform.io/hashicorp/aws",
                                "values": {"id": "sg-app", "ingress": []},
                            },
                            {
                                "address": "module.security.aws_security_group.db",
                                "mode": "managed",
                                "type": "aws_security_group",
                                "name": "db",
                                "provider_name": "registry.terraform.io/hashicorp/aws",
                                "values": {"id": "sg-db", "ingress": []},
                            },
                            {
                                "address": "module.security.aws_vpc_security_group_ingress_rule.alb_https_from_cloudfront",
                                "mode": "managed",
                                "type": "aws_vpc_security_group_ingress_rule",
                                "name": "alb_https_from_cloudfront",
                                "provider_name": "registry.terraform.io/hashicorp/aws",
                                "values": {
                                    "security_group_id": "sg-alb",
                                    "from_port": 443,
                                    "to_port": 443,
                                    "prefix_list_id": "pl-cloudfront",
                                    "cidr_ipv4": None,
                                    "cidr_ipv6": None,
                                },
                            },
                            {
                                "address": "module.security.aws_vpc_security_group_ingress_rule.app_http_from_alb",
                                "mode": "managed",
                                "type": "aws_vpc_security_group_ingress_rule",
                                "name": "app_http_from_alb",
                                "provider_name": "registry.terraform.io/hashicorp/aws",
                                "values": {
                                    "security_group_id": "sg-app",
                                    "from_port": 80,
                                    "to_port": 80,
                                    "referenced_security_group_id": "sg-alb",
                                    "cidr_ipv4": None,
                                    "cidr_ipv6": None,
                                },
                            },
                            {
                                "address": "module.security.aws_vpc_security_group_ingress_rule.db_mysql_from_app",
                                "mode": "managed",
                                "type": "aws_vpc_security_group_ingress_rule",
                                "name": "db_mysql_from_app",
                                "provider_name": "registry.terraform.io/hashicorp/aws",
                                "values": {
                                    "security_group_id": "sg-db",
                                    "from_port": 3306,
                                    "to_port": 3306,
                                    "referenced_security_group_id": "sg-app",
                                    "cidr_ipv4": None,
                                    "cidr_ipv6": None,
                                },
                            },
                        ],
                    },
                ],
            }
        },
        "resource_changes": [],
    }


def _find_resource(plan: dict[str, object], address: str) -> dict[str, object]:
    planned = plan["planned_values"]
    assert isinstance(planned, dict)
    root = planned["root_module"]
    assert isinstance(root, dict)
    modules = [root, *root.get("child_modules", [])]
    for module in modules:
        assert isinstance(module, dict)
        for resource in module.get("resources", []):
            assert isinstance(resource, dict)
            if resource.get("address") == address:
                return resource
    raise KeyError(address)


def test_valid_prod_plan_passes_all_invariants() -> None:
    report = check_plan_dict(make_valid_plan(profile=ProfileName.PROD), profile=ProfileName.PROD)
    assert report.ok is True
    assert report.failed == 0
    assert report.skipped == 0


def test_valid_demo_plan_passes_demo_profile() -> None:
    report = check_plan_dict(make_valid_plan(profile=ProfileName.DEMO), profile=ProfileName.DEMO)
    assert report.ok is True
    assert report.failed == 0


def test_cdn_null_equals_null_blind_spot_fails_for_cache_and_origin_policies() -> None:
    """Explicit regression test for tests/cdn.tftest.hcl mock null == null blind spot."""
    plan = make_valid_plan()
    cache_data = _find_resource(plan, "module.cdn.data.aws_cloudfront_cache_policy.caching_disabled")
    origin_data = _find_resource(
        plan, "module.cdn.data.aws_cloudfront_origin_request_policy.all_viewer"
    )
    dist = _find_resource(plan, "module.cdn.aws_cloudfront_distribution.this")

    assert isinstance(cache_data["values"], dict)
    assert isinstance(origin_data["values"], dict)
    assert isinstance(dist["values"], dict)
    cache_data["values"]["id"] = None
    origin_data["values"]["id"] = None
    behaviors = dist["values"]["default_cache_behavior"]
    assert isinstance(behaviors, list)
    assert isinstance(behaviors[0], dict)
    behaviors[0]["cache_policy_id"] = None
    behaviors[0]["origin_request_policy_id"] = None

    report = check_plan_dict(plan, profile=ProfileName.PROD)
    failed_ids = {c.check_id for c in report.checks if c.status == CheckStatus.FAIL}
    assert "plan.cdn.cache_policy_id" in failed_ids
    assert "plan.cdn.origin_request_policy_id" in failed_ids


def test_cdn_non_uuid_policy_id_fails() -> None:
    plan = make_valid_plan()
    dist = _find_resource(plan, "module.cdn.aws_cloudfront_distribution.this")
    assert isinstance(dist["values"], dict)
    behaviors = dist["values"]["default_cache_behavior"]
    assert isinstance(behaviors, list)
    assert isinstance(behaviors[0], dict)
    behaviors[0]["origin_request_policy_id"] = "not-a-uuid"

    report = check_plan_dict(plan)
    failed_ids = {c.check_id for c in report.checks if c.status == CheckStatus.FAIL}
    assert "plan.cdn.origin_request_policy_id" in failed_ids


def test_cdn_static_behavior_with_origin_request_policy_fails() -> None:
    """Catches the §7.3 mutation where static cache behaviors forward viewer Host."""
    plan = make_valid_plan()
    dist = _find_resource(plan, "module.cdn.aws_cloudfront_distribution.this")
    assert isinstance(dist["values"], dict)
    ordered = dist["values"]["ordered_cache_behavior"]
    assert isinstance(ordered, list)
    assert isinstance(ordered[0], dict)
    ordered[0]["origin_request_policy_id"] = MANAGED_ALL_VIEWER_POLICY_ID

    report = check_plan_dict(plan)
    failed_ids = {c.check_id for c in report.checks if c.status == CheckStatus.FAIL}
    assert "plan.cdn.static_behaviors_no_origin_request_policy" in failed_ids


def test_compute_imdsv2_hop_limit_2_fails() -> None:
    plan = make_valid_plan()
    lt = _find_resource(plan, "module.compute.aws_launch_template.this")
    assert isinstance(lt["values"], dict)
    meta = lt["values"]["metadata_options"]
    assert isinstance(meta, list)
    assert isinstance(meta[0], dict)
    meta[0]["http_put_response_hop_limit"] = 2

    report = check_plan_dict(plan)
    failed_ids = {c.check_id for c in report.checks if c.status == CheckStatus.FAIL}
    assert "plan.compute.imdsv2" in failed_ids


def test_rds_static_final_snapshot_without_random_suffix_fails() -> None:
    plan = make_valid_plan()
    db = _find_resource(plan, "module.database.aws_db_instance.this")
    assert isinstance(db["values"], dict)
    db["values"]["final_snapshot_identifier"] = "web-school-prod-db-final"

    report = check_plan_dict(plan)
    failed_ids = {c.check_id for c in report.checks if c.status == CheckStatus.FAIL}
    assert "plan.database.final_snapshot_suffix" in failed_ids


def test_rds_unknown_final_snapshot_backed_by_random_id_passes() -> None:
    """First-time plans have unknown random_id.hex; must still pass when random_id exists."""
    plan = make_valid_plan()
    db = _find_resource(plan, "module.database.aws_db_instance.this")
    assert isinstance(db["values"], dict)
    db["values"]["final_snapshot_identifier"] = None
    plan["resource_changes"] = [
        {
            "address": "module.database.aws_db_instance.this",
            "mode": "managed",
            "type": "aws_db_instance",
            "name": "this",
            "change": {
                "actions": ["create"],
                "before": None,
                "after": copy.deepcopy(db["values"]),
                "after_unknown": {"final_snapshot_identifier": True},
            },
        }
    ]

    report = check_plan_dict(plan, profile=ProfileName.PROD)
    assert report.ok is True


def test_rds_unencrypted_or_public_fails() -> None:
    plan = make_valid_plan()
    db = _find_resource(plan, "module.database.aws_db_instance.this")
    assert isinstance(db["values"], dict)
    db["values"]["storage_encrypted"] = False
    db["values"]["publicly_accessible"] = True

    report = check_plan_dict(plan)
    failed_ids = {c.check_id for c in report.checks if c.status == CheckStatus.FAIL}
    assert "plan.database.security_ha" in failed_ids


def test_alb_health_check_interval_or_path_regression_fails() -> None:
    plan = make_valid_plan()
    tg = _find_resource(plan, "module.alb.aws_lb_target_group.app")
    assert isinstance(tg["values"], dict)
    hc = tg["values"]["health_check"]
    assert isinstance(hc, list)
    assert isinstance(hc[0], dict)
    hc[0]["interval"] = 30
    hc[0]["healthy_threshold"] = 5

    report = check_plan_dict(plan)
    failed_ids = {c.check_id for c in report.checks if c.status == CheckStatus.FAIL}
    assert "plan.alb.health_check" in failed_ids


def test_alb_missing_403_or_bad_tls_policy_fails() -> None:
    plan = make_valid_plan()
    listener = _find_resource(plan, "module.alb.aws_lb_listener.https")
    assert isinstance(listener["values"], dict)
    listener["values"]["ssl_policy"] = "ELBSecurityPolicy-2016-08"

    report = check_plan_dict(plan)
    failed_ids = {c.check_id for c in report.checks if c.status == CheckStatus.FAIL}
    assert "plan.alb.security" in failed_ids


def test_security_group_world_ingress_on_app_or_db_fails() -> None:
    plan = make_valid_plan()
    app_rule = _find_resource(
        plan, "module.security.aws_vpc_security_group_ingress_rule.app_http_from_alb"
    )
    assert isinstance(app_rule["values"], dict)
    app_rule["values"]["cidr_ipv4"] = "0.0.0.0/0"

    report = check_plan_dict(plan)
    failed_ids = {c.check_id for c in report.checks if c.status == CheckStatus.FAIL}
    assert "plan.security.no_world_ingress" in failed_ids


def test_prod_profile_mismatch_fails_when_demo_plan_supplied() -> None:
    demo_plan = make_valid_plan(profile=ProfileName.DEMO)
    report = check_plan_dict(demo_plan, profile=ProfileName.PROD)
    failed_ids = {c.check_id for c in report.checks if c.status == CheckStatus.FAIL}
    assert "plan.profile.protections" in failed_ids


def test_check_plan_file_and_cli(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    plan_file = tmp_path / "tfplan.json"
    plan_file.write_text(json.dumps(make_valid_plan(profile=ProfileName.PROD)), encoding="utf-8")

    report = check_plan_file(plan_file, profile=ProfileName.PROD)
    assert report.ok is True

    exit_code = main(["check-plan", str(plan_file), "--profile", "prod", "--json"])
    assert exit_code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["suite"] == "check-plan"
    assert payload["ok"] is True
    assert all(c["status"] == "PASS" for c in payload["checks"])


def test_cdn_missing_x_origin_verify_header_fails() -> None:
    plan = make_valid_plan()
    dist = _find_resource(plan, "module.cdn.aws_cloudfront_distribution.this")
    assert isinstance(dist["values"], dict)
    origins = dist["values"]["origin"]
    assert isinstance(origins, list)
    assert isinstance(origins[0], dict)
    origins[0]["custom_header"] = []

    report = check_plan_dict(plan)
    failed_ids = {c.check_id for c in report.checks if c.status == CheckStatus.FAIL}
    assert "plan.cdn.protocols_and_origin_header" in failed_ids


def test_data_sources_in_prior_state_are_indexed() -> None:
    plan = make_valid_plan(profile=ProfileName.PROD)
    planned = plan["planned_values"]
    assert isinstance(planned, dict)
    root = planned["root_module"]
    assert isinstance(root, dict)
    child_modules = root["child_modules"]
    assert isinstance(child_modules, list)
    cdn_mod = child_modules[0]
    assert isinstance(cdn_mod, dict)
    cdn_resources = cdn_mod["resources"]
    assert isinstance(cdn_resources, list)
    data_resources = [r for r in cdn_resources if isinstance(r, dict) and r.get("mode") == "data"]
    cdn_mod["resources"] = [
        r for r in cdn_resources if isinstance(r, dict) and r.get("mode") != "data"
    ]
    plan["prior_state"] = {
        "values": {
            "root_module": {
                "child_modules": [{"address": "module.cdn", "resources": data_resources}]
            }
        }
    }

    report = check_plan_dict(plan, profile=ProfileName.PROD)
    assert report.ok is True


def test_check_plan_without_profile_skips_profile_check_and_passes() -> None:
    report = check_plan_dict(make_valid_plan(profile=ProfileName.DEMO))
    by_id = {c.check_id: c for c in report.checks}
    assert report.ok is True
    assert by_id["plan.profile.protections"].status == CheckStatus.SKIP


def test_check_plan_invalid_json_file_fails_cleanly(tmp_path: Path) -> None:
    bad_file = tmp_path / "broken.json"
    bad_file.write_text("{not valid json", encoding="utf-8")

    report = check_plan_file(bad_file)
    assert report.ok is False
    assert report.checks[0].check_id == "plan.schema"
