"""Command-line entry point for cloud-verify."""

from __future__ import annotations

import argparse
from collections.abc import Sequence
from pathlib import Path

from pydantic import ValidationError

from cloud_verify.models import (
    CheckResult,
    CheckStatus,
    ProfileName,
    SmokeConfig,
    VerificationReport,
)
from cloud_verify.plan_check import check_plan_file
from cloud_verify.smoke_test import build_smoke_dependencies, run_smoke_suite
from cloud_verify.tfvars_check import check_tfvars_pair


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="cloud-verify",
        description=(
            "Pydantic-typed Terraform configuration, plan, and post-deployment "
            "verification CLI for wordpress-aws-terraform."
        ),
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    tfvars_parser = subparsers.add_parser(
        "check-tfvars",
        help="Validate demo and prod HCL .tfvars environment profiles.",
    )
    tfvars_parser.add_argument("--demo", type=Path, required=True, help="Path to demo .tfvars file")
    tfvars_parser.add_argument("--prod", type=Path, required=True, help="Path to prod .tfvars file")
    tfvars_parser.add_argument("--json", action="store_true", help="Emit JSON verification report")

    plan_parser = subparsers.add_parser(
        "check-plan",
        help="Verify security, HA, and CloudFront policy invariants in terraform show -json output.",
    )
    plan_parser.add_argument("plan_file", type=Path, help="Path to terraform show -json output")
    plan_parser.add_argument(
        "--profile",
        choices=[ProfileName.DEMO.value, ProfileName.PROD.value],
        default=None,
        help="Optional environment profile to verify deletion protection and final snapshots",
    )
    plan_parser.add_argument("--json", action="store_true", help="Emit JSON verification report")

    smoke_parser = subparsers.add_parser(
        "smoke",
        help="Run post-deployment live checks X1-X14 against a deployed stack.",
    )
    smoke_parser.add_argument("--domain", required=True, help="Public site apex domain")
    smoke_parser.add_argument("--region", required=True, help="AWS region (e.g. ap-southeast-3)")
    smoke_parser.add_argument("--alb-dns", default=None, help="ALB DNS name for direct-access probe")
    smoke_parser.add_argument("--distribution-id", default=None, help="CloudFront distribution ID")
    smoke_parser.add_argument("--asg-name", default=None, help="Auto Scaling group name")
    smoke_parser.add_argument("--db-id", default=None, help="RDS DB instance identifier")
    smoke_parser.add_argument("--db-secret-arn", default=None, help="RDS master password secret ARN")
    smoke_parser.add_argument(
        "--redirect-probe-path",
        default="/hello-world",
        help="WordPress post path without trailing slash for X13 redirect verification (default: /hello-world)",
    )
    smoke_parser.add_argument(
        "--include-disruptive",
        action="store_true",
        help="Enable disruptive checks (X11 rotation, X14 failover)",
    )
    smoke_parser.add_argument("--json", action="store_true", help="Emit JSON verification report")

    return parser


def _render_report(report: VerificationReport, *, as_json: bool) -> str:
    if as_json:
        return report.model_dump_json(indent=2)

    lines: list[str] = [f"=== cloud-verify :: {report.suite} ==="]
    for check in report.checks:
        lines.append(f"[{check.status.value:4s}] {check.check_id}: {check.message}")
    lines.append(
        f"Summary: {report.passed} passed, {report.failed} failed, {report.skipped} skipped"
    )
    return "\n".join(lines)


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entry point returning POSIX exit code (0 on pass, 1 on check failure)."""
    parser = _build_parser()
    args = parser.parse_args(argv)
    as_json = bool(args.json)

    report: VerificationReport
    if args.command == "check-tfvars":
        report = check_tfvars_pair(demo_path=args.demo, prod_path=args.prod)
    elif args.command == "check-plan":
        profile = ProfileName(args.profile) if args.profile is not None else None
        report = check_plan_file(args.plan_file, profile=profile)
    elif args.command == "smoke":
        try:
            config = SmokeConfig(
                domain=args.domain,
                region=args.region,
                alb_dns=args.alb_dns,
                distribution_id=args.distribution_id,
                asg_name=args.asg_name,
                db_id=args.db_id,
                db_secret_arn=args.db_secret_arn,
                redirect_probe_path=args.redirect_probe_path,
                include_disruptive=bool(args.include_disruptive),
            )
        except ValidationError as exc:
            report = VerificationReport(
                suite="smoke",
                checks=[
                    CheckResult(
                        check_id="smoke.config",
                        title="Smoke test configuration validation",
                        status=CheckStatus.FAIL,
                        message=f"Invalid smoke configuration: {exc.error_count()} errors",
                        details={"errors": [err["msg"] for err in exc.errors()]},
                    )
                ],
            )
        else:
            deps = build_smoke_dependencies(config)
            report = run_smoke_suite(config, deps)
    else:
        parser.error(f"Unknown command: {args.command}")

    print(_render_report(report, as_json=as_json))
    return report.exit_code


if __name__ == "__main__":
    raise SystemExit(main())
