"""Real Terraform JSON plan verification (terraform show -json).

Explicitly closes the mock-provider ``null == null`` blind spot documented in
``tests/cdn.tftest.hcl`` and verifies all security, HA, health-check, and
environment-profile invariants across the planned infrastructure.
"""

from __future__ import annotations

import json
import uuid
from pathlib import Path

from pydantic import ValidationError

from cloud_verify.models import (
    CheckResult,
    CheckStatus,
    ProfileName,
    TerraformPlan,
    TerraformPlanResource,
    TerraformResourceChange,
    VerificationReport,
)

MANAGED_CACHING_DISABLED_POLICY_ID = "4135ea2d-6df8-44a3-9df3-4b5a84be39ad"
MANAGED_ALL_VIEWER_POLICY_ID = "216adef6-5c7f-47e4-b989-5492eafa07d3"
MANAGED_SECURITY_HEADERS_POLICY_ID = "67f7725c-6f97-4210-82d7-5512b31e9d03"
EXPECTED_ALB_SSL_POLICY = "ELBSecurityPolicy-TLS13-1-2-Res-PQ-2025-09"


def _as_dict(value: object) -> dict[str, object]:
    if isinstance(value, dict):
        return {str(k): v for k, v in value.items()}
    return {}


def _as_list(value: object) -> list[object]:
    if isinstance(value, list):
        return list(value)
    return []


def _first_dict(value: object) -> dict[str, object]:
    items = _as_list(value)
    if items and isinstance(items[0], dict):
        return {str(k): v for k, v in items[0].items()}
    return {}


def _as_str(value: object) -> str | None:
    return value if isinstance(value, str) else None


def _as_bool(value: object) -> bool | None:
    return value if isinstance(value, bool) else None


def _as_int(value: object) -> int | None:
    if isinstance(value, bool):
        return None
    return value if isinstance(value, int) else None


def _is_valid_uuid(value: str | None) -> bool:
    if not value:
        return False
    try:
        parsed = uuid.UUID(value)
    except ValueError:
        return False
    return str(parsed) == value.lower()


def _check_cdn_policy_id(
    *,
    check_id: str,
    title: str,
    field_name: str,
    data_source_address: str,
    expected_managed_id: str,
    expected_policy_name: str,
    resources: dict[str, TerraformPlanResource],
) -> CheckResult:
    dist = resources.get("module.cdn.aws_cloudfront_distribution.this")
    if dist is None:
        return CheckResult(
            check_id=check_id,
            title=title,
            status=CheckStatus.FAIL,
            message="Missing resource module.cdn.aws_cloudfront_distribution.this in plan",
        )

    default_behavior = _first_dict(dist.values.get("default_cache_behavior"))
    actual_id = _as_str(default_behavior.get(field_name))

    if not _is_valid_uuid(actual_id):
        return CheckResult(
            check_id=check_id,
            title=title,
            status=CheckStatus.FAIL,
            message=(
                f"default_cache_behavior[0].{field_name} must be a non-null UUID "
                f"(got {actual_id!r}); mock-provider null == null blind spot triggered"
            ),
            details={"field": field_name, "actual": actual_id},
        )

    assert actual_id is not None  # narrowed by _is_valid_uuid
    data_res = resources.get(data_source_address)
    if data_res is not None:
        ds_id = _as_str(data_res.values.get("id"))
        ds_name = _as_str(data_res.values.get("name"))
        if not _is_valid_uuid(ds_id):
            return CheckResult(
                check_id=check_id,
                title=title,
                status=CheckStatus.FAIL,
                message=(
                    f"Planned data source {data_source_address}.id must be a non-null UUID, "
                    f"got {ds_id!r}"
                ),
                details={"data_source": data_source_address, "data_source_id": ds_id},
            )
        if actual_id != ds_id:
            return CheckResult(
                check_id=check_id,
                title=title,
                status=CheckStatus.FAIL,
                message=(
                    f"default_cache_behavior[0].{field_name} ({actual_id}) does not match "
                    f"{data_source_address}.id ({ds_id})"
                ),
                details={"actual": actual_id, "data_source_id": ds_id},
            )
        if ds_name == expected_policy_name and actual_id.lower() != expected_managed_id:
            return CheckResult(
                check_id=check_id,
                title=title,
                status=CheckStatus.FAIL,
                message=(
                    f"{expected_policy_name} resolved to {actual_id}, expected AWS managed UUID "
                    f"{expected_managed_id}"
                ),
                details={"actual": actual_id, "expected": expected_managed_id},
            )
    elif actual_id.lower() != expected_managed_id:
        return CheckResult(
            check_id=check_id,
            title=title,
            status=CheckStatus.FAIL,
            message=(
                f"default_cache_behavior[0].{field_name} ({actual_id}) does not match "
                f"{expected_policy_name} UUID ({expected_managed_id})"
            ),
            details={"actual": actual_id, "expected": expected_managed_id},
        )

    return CheckResult(
        check_id=check_id,
        title=title,
        status=CheckStatus.PASS,
        message=f"default_cache_behavior[0].{field_name} == {actual_id} ({expected_policy_name})",
        details={"policy_id": actual_id},
    )


def _check_cdn_static_behaviors(resources: dict[str, TerraformPlanResource]) -> CheckResult:
    check_id = "plan.cdn.static_behaviors_no_origin_request_policy"
    title = "CloudFront static behaviors omit origin_request_policy_id"
    dist = resources.get("module.cdn.aws_cloudfront_distribution.this")
    if dist is None:
        return CheckResult(
            check_id=check_id,
            title=title,
            status=CheckStatus.FAIL,
            message="Missing module.cdn.aws_cloudfront_distribution.this",
        )

    ordered = [_as_dict(item) for item in _as_list(dist.values.get("ordered_cache_behavior"))]
    if not ordered:
        return CheckResult(
            check_id=check_id,
            title=title,
            status=CheckStatus.FAIL,
            message="Expected ordered_cache_behavior blocks for static assets, found none",
        )

    offenders: list[str] = []
    for behavior in ordered:
        pattern = _as_str(behavior.get("path_pattern")) or "<unknown>"
        orp = _as_str(behavior.get("origin_request_policy_id"))
        if orp:
            offenders.append(f"{pattern}={orp}")

    if offenders:
        return CheckResult(
            check_id=check_id,
            title=title,
            status=CheckStatus.FAIL,
            message=f"Static cache behaviors unexpectedly set origin_request_policy_id: {offenders}",
            details={"offenders": offenders},
        )

    return CheckResult(
        check_id=check_id,
        title=title,
        status=CheckStatus.PASS,
        message=f"All {len(ordered)} static cache behaviors omit origin_request_policy_id",
    )


def _check_cdn_protocols_and_origin_header(
    resources: dict[str, TerraformPlanResource],
) -> CheckResult:
    check_id = "plan.cdn.protocols_and_origin_header"
    title = "CloudFront enforces HTTPS and injects X-Origin-Verify header"
    dist = resources.get("module.cdn.aws_cloudfront_distribution.this")
    if dist is None:
        return CheckResult(
            check_id=check_id,
            title=title,
            status=CheckStatus.FAIL,
            message="Missing module.cdn.aws_cloudfront_distribution.this",
        )

    errors: list[str] = []
    default_behavior = _first_dict(dist.values.get("default_cache_behavior"))
    if default_behavior.get("viewer_protocol_policy") != "redirect-to-https":
        errors.append(
            "default_cache_behavior viewer_protocol_policy is "
            f"{default_behavior.get('viewer_protocol_policy')!r}, expected 'redirect-to-https'"
        )

    for behavior_raw in _as_list(dist.values.get("ordered_cache_behavior")):
        behavior = _as_dict(behavior_raw)
        if behavior.get("viewer_protocol_policy") != "redirect-to-https":
            errors.append(
                f"ordered_cache_behavior {behavior.get('path_pattern')!r} "
                f"viewer_protocol_policy is {behavior.get('viewer_protocol_policy')!r}"
            )

    origins = [_as_dict(item) for item in _as_list(dist.values.get("origin"))]
    if len(origins) != 1:
        errors.append(f"Expected exactly 1 CloudFront origin, found {len(origins)}")
    else:
        origin = origins[0]
        origin_cfg = _first_dict(origin.get("custom_origin_config"))
        if origin_cfg.get("origin_protocol_policy") != "https-only":
            errors.append(
                "origin_protocol_policy is "
                f"{origin_cfg.get('origin_protocol_policy')!r}, expected 'https-only'"
            )
        headers = [_as_dict(h) for h in _as_list(origin.get("custom_header"))]
        verify_headers = [h for h in headers if h.get("name") == "X-Origin-Verify"]
        if not verify_headers:
            errors.append("Origin custom_header missing X-Origin-Verify")
        elif verify_headers[0].get("value") == "":
            errors.append("Origin custom_header X-Origin-Verify has empty value")

    if errors:
        return CheckResult(
            check_id=check_id,
            title=title,
            status=CheckStatus.FAIL,
            message="; ".join(errors),
            details={"errors": errors},
        )

    return CheckResult(
        check_id=check_id,
        title=title,
        status=CheckStatus.PASS,
        message="CloudFront redirects viewers to HTTPS, uses https-only origin, and sends X-Origin-Verify",
    )


def _check_compute_imdsv2(resources: dict[str, TerraformPlanResource]) -> CheckResult:
    check_id = "plan.compute.imdsv2"
    title = "EC2 launch template enforces IMDSv2 with hop limit 1"
    lt = resources.get("module.compute.aws_launch_template.this")
    if lt is None:
        return CheckResult(
            check_id=check_id,
            title=title,
            status=CheckStatus.FAIL,
            message="Missing module.compute.aws_launch_template.this",
        )

    meta = _first_dict(lt.values.get("metadata_options"))
    http_endpoint = _as_str(meta.get("http_endpoint"))
    http_tokens = _as_str(meta.get("http_tokens"))
    hop_limit = _as_int(meta.get("http_put_response_hop_limit"))

    errors: list[str] = []
    if http_endpoint != "enabled":
        errors.append(f"http_endpoint={http_endpoint!r} (expected 'enabled')")
    if http_tokens != "required":
        errors.append(f"http_tokens={http_tokens!r} (expected 'required')")
    if hop_limit != 1:
        errors.append(f"http_put_response_hop_limit={hop_limit!r} (expected 1)")

    if errors:
        return CheckResult(
            check_id=check_id,
            title=title,
            status=CheckStatus.FAIL,
            message="; ".join(errors),
            details={
                "http_endpoint": http_endpoint,
                "http_tokens": http_tokens,
                "http_put_response_hop_limit": hop_limit,
            },
        )

    return CheckResult(
        check_id=check_id,
        title=title,
        status=CheckStatus.PASS,
        message="IMDSv2 required with http_put_response_hop_limit == 1",
    )


def _check_database_security_ha(resources: dict[str, TerraformPlanResource]) -> CheckResult:
    check_id = "plan.database.security_ha"
    title = "RDS enforces encryption, private access, Multi-AZ, and managed password"
    db = resources.get("module.database.aws_db_instance.this")
    if db is None:
        return CheckResult(
            check_id=check_id,
            title=title,
            status=CheckStatus.FAIL,
            message="Missing module.database.aws_db_instance.this",
        )

    expected_flags: list[tuple[str, bool]] = [
        ("storage_encrypted", True),
        ("publicly_accessible", False),
        ("multi_az", True),
        ("manage_master_user_password", True),
    ]
    errors: list[str] = []
    for key, expected in expected_flags:
        actual = _as_bool(db.values.get(key))
        if actual is not expected:
            errors.append(f"{key}={actual!r} (expected {expected!r})")

    if errors:
        return CheckResult(
            check_id=check_id,
            title=title,
            status=CheckStatus.FAIL,
            message="; ".join(errors),
            details={"errors": errors},
        )

    return CheckResult(
        check_id=check_id,
        title=title,
        status=CheckStatus.PASS,
        message="RDS storage_encrypted=True, publicly_accessible=False, multi_az=True, manage_master_user_password=True",
    )


def _check_database_final_snapshot_suffix(
    resources: dict[str, TerraformPlanResource],
    changes: dict[str, TerraformResourceChange],
) -> CheckResult:
    check_id = "plan.database.final_snapshot_suffix"
    title = "RDS final_snapshot_identifier uses collision-free -final-<suffix> naming"
    db = resources.get("module.database.aws_db_instance.this")
    if db is None:
        return CheckResult(
            check_id=check_id,
            title=title,
            status=CheckStatus.FAIL,
            message="Missing module.database.aws_db_instance.this",
        )

    snap_id = _as_str(db.values.get("final_snapshot_identifier"))
    if snap_id is not None:
        if "-final-" in snap_id:
            suffix = snap_id.split("-final-", 1)[1]
            if suffix:
                return CheckResult(
                    check_id=check_id,
                    title=title,
                    status=CheckStatus.PASS,
                    message=f"final_snapshot_identifier has non-empty suffix: {snap_id}",
                    details={"final_snapshot_identifier": snap_id},
                )
        return CheckResult(
            check_id=check_id,
            title=title,
            status=CheckStatus.FAIL,
            message=(
                f"final_snapshot_identifier {snap_id!r} lacks a '-final-<suffix>' random suffix"
            ),
            details={"final_snapshot_identifier": snap_id},
        )

    # On first-time plans, random_id.final_snapshot.hex is unknown until apply.
    db_change = changes.get("module.database.aws_db_instance.this")
    is_after_unknown = (
        db_change is not None and db_change.change.after_unknown.get("final_snapshot_identifier") is True
    )
    has_random_id = "module.database.random_id.final_snapshot" in resources
    if is_after_unknown and has_random_id:
        return CheckResult(
            check_id=check_id,
            title=title,
            status=CheckStatus.PASS,
            message=(
                "final_snapshot_identifier is computed at apply time from "
                "module.database.random_id.final_snapshot"
            ),
        )

    return CheckResult(
        check_id=check_id,
        title=title,
        status=CheckStatus.FAIL,
        message=(
            "final_snapshot_identifier is null/missing and not backed by "
            "module.database.random_id.final_snapshot"
        ),
    )


def _check_alb_security(resources: dict[str, TerraformPlanResource]) -> CheckResult:
    check_id = "plan.alb.security"
    title = "ALB drops invalid headers, enforces TLS 1.3/1.2 PQ policy, and defaults to 403"
    alb = resources.get("module.alb.aws_lb.this")
    listener = resources.get("module.alb.aws_lb_listener.https")
    rule = resources.get("module.alb.aws_lb_listener_rule.origin_verify")

    errors: list[str] = []
    if alb is None:
        errors.append("Missing module.alb.aws_lb.this")
    elif _as_bool(alb.values.get("drop_invalid_header_fields")) is not True:
        errors.append(
            f"drop_invalid_header_fields={alb.values.get('drop_invalid_header_fields')!r} (expected True)"
        )

    if listener is None:
        errors.append("Missing module.alb.aws_lb_listener.https")
    else:
        ssl_policy = _as_str(listener.values.get("ssl_policy"))
        if ssl_policy != EXPECTED_ALB_SSL_POLICY:
            errors.append(f"ssl_policy={ssl_policy!r} (expected {EXPECTED_ALB_SSL_POLICY!r})")
        default_action = _first_dict(listener.values.get("default_action"))
        fixed = _first_dict(default_action.get("fixed_response"))
        if default_action.get("type") != "fixed-response" or fixed.get("status_code") != "403":
            errors.append(
                f"default_action must be fixed-response 403, got type={default_action.get('type')!r}, "
                f"status_code={fixed.get('status_code')!r}"
            )

    if rule is not None:
        conditions = [_as_dict(c) for c in _as_list(rule.values.get("condition"))]
        header_names = [
            _as_str(_first_dict(c.get("http_header")).get("http_header_name"))
            for c in conditions
        ]
        if "X-Origin-Verify" not in header_names:
            errors.append("origin_verify listener rule does not match X-Origin-Verify header")

    if errors:
        return CheckResult(
            check_id=check_id,
            title=title,
            status=CheckStatus.FAIL,
            message="; ".join(errors),
            details={"errors": errors},
        )

    return CheckResult(
        check_id=check_id,
        title=title,
        status=CheckStatus.PASS,
        message=f"ALB drop_invalid_header_fields=True, {EXPECTED_ALB_SSL_POLICY}, default 403 action",
    )


def _check_alb_health_check(resources: dict[str, TerraformPlanResource]) -> CheckResult:
    check_id = "plan.alb.health_check"
    title = "ALB target group uses static /license.txt health check (interval=15, healthy_threshold=2)"
    tg = resources.get("module.alb.aws_lb_target_group.app")
    if tg is None:
        return CheckResult(
            check_id=check_id,
            title=title,
            status=CheckStatus.FAIL,
            message="Missing module.alb.aws_lb_target_group.app",
        )

    hc = _first_dict(tg.values.get("health_check"))
    path = _as_str(hc.get("path"))
    interval = _as_int(hc.get("interval"))
    healthy_threshold = _as_int(hc.get("healthy_threshold"))

    errors: list[str] = []
    if path != "/license.txt":
        errors.append(f"path={path!r} (expected '/license.txt')")
    if interval != 15:
        errors.append(f"interval={interval!r} (expected 15)")
    if healthy_threshold != 2:
        errors.append(f"healthy_threshold={healthy_threshold!r} (expected 2)")

    if errors:
        return CheckResult(
            check_id=check_id,
            title=title,
            status=CheckStatus.FAIL,
            message="; ".join(errors),
            details={"path": path, "interval": interval, "healthy_threshold": healthy_threshold},
        )

    return CheckResult(
        check_id=check_id,
        title=title,
        status=CheckStatus.PASS,
        message="Target group health_check: path=/license.txt, interval=15, healthy_threshold=2",
    )


def _check_security_groups_no_world_ingress(
    resources: dict[str, TerraformPlanResource],
) -> CheckResult:
    check_id = "plan.security.no_world_ingress"
    title = "No 0.0.0.0/0 or ::/0 ingress rules on app/DB security groups"
    offenders: list[str] = []

    app_sg = resources.get("module.security.aws_security_group.app")
    db_sg = resources.get("module.security.aws_security_group.db")
    tracked_sg_ids: set[str] = set()
    for sg_res in (app_sg, db_sg):
        if sg_res is not None:
            sg_id = _as_str(sg_res.values.get("id"))
            if sg_id:
                tracked_sg_ids.add(sg_id)
            for inline_rule_raw in _as_list(sg_res.values.get("ingress")):
                inline_rule = _as_dict(inline_rule_raw)
                cidrs = [_as_str(c) for c in _as_list(inline_rule.get("cidr_blocks"))]
                ipv6_cidrs = [_as_str(c) for c in _as_list(inline_rule.get("ipv6_cidr_blocks"))]
                if "0.0.0.0/0" in cidrs or "::/0" in ipv6_cidrs:
                    offenders.append(f"{sg_res.address} inline ingress opens world CIDR")

    ingress_rules = [
        res
        for res in resources.values()
        if res.mode == "managed" and res.type == "aws_vpc_security_group_ingress_rule"
    ]
    app_or_db_rules_checked = 0
    for rule in ingress_rules:
        sg_id = _as_str(rule.values.get("security_group_id"))
        is_app_or_db = (
            rule.name.startswith(("app_", "db_"))
            or (sg_id is not None and sg_id in tracked_sg_ids)
            or rule.address.startswith("module.security.")
        )
        if not is_app_or_db:
            continue
        if rule.name.startswith(("app_", "db_")) or (sg_id is not None and sg_id in tracked_sg_ids):
            app_or_db_rules_checked += 1
        cidr_v4 = _as_str(rule.values.get("cidr_ipv4"))
        cidr_v6 = _as_str(rule.values.get("cidr_ipv6"))
        if cidr_v4 == "0.0.0.0/0" or cidr_v6 == "::/0":
            offenders.append(
                f"{rule.address} allows world ingress (cidr_ipv4={cidr_v4!r}, cidr_ipv6={cidr_v6!r})"
            )

    if app_or_db_rules_checked == 0:
        return CheckResult(
            check_id=check_id,
            title=title,
            status=CheckStatus.FAIL,
            message="No app or DB aws_vpc_security_group_ingress_rule resources found in plan",
        )

    if offenders:
        return CheckResult(
            check_id=check_id,
            title=title,
            status=CheckStatus.FAIL,
            message="; ".join(offenders),
            details={"offenders": offenders},
        )

    return CheckResult(
        check_id=check_id,
        title=title,
        status=CheckStatus.PASS,
        message=f"Verified {len(ingress_rules)} SG ingress rules with zero 0.0.0.0/0 or ::/0 entries",
    )


def _check_profile_protections(
    resources: dict[str, TerraformPlanResource],
    profile: ProfileName | None,
) -> CheckResult:
    check_id = "plan.profile.protections"
    title = "Deletion protection and final snapshot settings match environment profile"
    if profile is None:
        return CheckResult(
            check_id=check_id,
            title=title,
            status=CheckStatus.SKIP,
            message="--profile not specified; skipping environment-specific protection checks",
        )

    is_prod = profile == ProfileName.PROD
    alb = resources.get("module.alb.aws_lb.this")
    db = resources.get("module.database.aws_db_instance.this")
    errors: list[str] = []

    if alb is None:
        errors.append("Missing module.alb.aws_lb.this")
    else:
        actual_alb_dp = _as_bool(alb.values.get("enable_deletion_protection"))
        if actual_alb_dp is not is_prod:
            errors.append(
                f"ALB enable_deletion_protection={actual_alb_dp!r} (expected {is_prod!r} for {profile.value})"
            )

    if db is None:
        errors.append("Missing module.database.aws_db_instance.this")
    else:
        actual_db_dp = _as_bool(db.values.get("deletion_protection"))
        actual_skip = _as_bool(db.values.get("skip_final_snapshot"))
        if actual_db_dp is not is_prod:
            errors.append(
                f"RDS deletion_protection={actual_db_dp!r} (expected {is_prod!r} for {profile.value})"
            )
        if actual_skip is not (not is_prod):
            errors.append(
                f"RDS skip_final_snapshot={actual_skip!r} (expected {not is_prod!r} for {profile.value})"
            )

    if errors:
        return CheckResult(
            check_id=check_id,
            title=title,
            status=CheckStatus.FAIL,
            message="; ".join(errors),
            details={"profile": profile.value, "errors": errors},
        )

    return CheckResult(
        check_id=check_id,
        title=title,
        status=CheckStatus.PASS,
        message=f"ALB and RDS protection/snapshot settings match the {profile.value!r} profile",
        details={"profile": profile.value},
    )


def check_plan_model(
    plan: TerraformPlan,
    *,
    profile: ProfileName | None = None,
) -> VerificationReport:
    """Run all plan invariants against a validated TerraformPlan model."""
    resources = plan.index_resources()
    changes = plan.index_changes()

    checks: list[CheckResult] = [
        _check_cdn_policy_id(
            check_id="plan.cdn.cache_policy_id",
            title="CloudFront default cache_policy_id is a non-null Managed-CachingDisabled UUID",
            field_name="cache_policy_id",
            data_source_address="module.cdn.data.aws_cloudfront_cache_policy.caching_disabled",
            expected_managed_id=MANAGED_CACHING_DISABLED_POLICY_ID,
            expected_policy_name="Managed-CachingDisabled",
            resources=resources,
        ),
        _check_cdn_policy_id(
            check_id="plan.cdn.origin_request_policy_id",
            title="CloudFront default origin_request_policy_id is a non-null Managed-AllViewer UUID",
            field_name="origin_request_policy_id",
            data_source_address="module.cdn.data.aws_cloudfront_origin_request_policy.all_viewer",
            expected_managed_id=MANAGED_ALL_VIEWER_POLICY_ID,
            expected_policy_name="Managed-AllViewer",
            resources=resources,
        ),
        _check_cdn_static_behaviors(resources),
        _check_cdn_protocols_and_origin_header(resources),
        _check_compute_imdsv2(resources),
        _check_database_security_ha(resources),
        _check_database_final_snapshot_suffix(resources, changes),
        _check_alb_security(resources),
        _check_alb_health_check(resources),
        _check_security_groups_no_world_ingress(resources),
        _check_profile_protections(resources, profile),
    ]
    return VerificationReport(suite="check-plan", checks=checks)


def check_plan_dict(
    raw_plan: dict[str, object],
    *,
    profile: ProfileName | None = None,
) -> VerificationReport:
    """Validate raw plan JSON dictionary and run all plan invariants."""
    try:
        plan = TerraformPlan.model_validate(raw_plan)
    except ValidationError as exc:
        return VerificationReport(
            suite="check-plan",
            checks=[
                CheckResult(
                    check_id="plan.schema",
                    title="Terraform JSON plan schema validation",
                    status=CheckStatus.FAIL,
                    message=f"Invalid Terraform JSON plan: {exc.error_count()} validation errors",
                    details={"errors": [err["msg"] for err in exc.errors()]},
                )
            ],
        )
    return check_plan_model(plan, profile=profile)


def check_plan_file(
    path: Path,
    *,
    profile: ProfileName | None = None,
) -> VerificationReport:
    """Load a terraform show -json file from disk and evaluate all invariants."""
    try:
        raw_text = path.read_text(encoding="utf-8")
        decoded: object = json.loads(raw_text)
    except (OSError, json.JSONDecodeError) as exc:
        return VerificationReport(
            suite="check-plan",
            checks=[
                CheckResult(
                    check_id="plan.schema",
                    title="Load Terraform JSON plan file",
                    status=CheckStatus.FAIL,
                    message=f"Failed to read/parse {path}: {exc}",
                )
            ],
        )

    if not isinstance(decoded, dict):
        return VerificationReport(
            suite="check-plan",
            checks=[
                CheckResult(
                    check_id="plan.schema",
                    title="Load Terraform JSON plan file",
                    status=CheckStatus.FAIL,
                    message=f"Expected top-level JSON object in {path}",
                )
            ],
        )

    return check_plan_dict({str(k): v for k, v in decoded.items()}, profile=profile)
