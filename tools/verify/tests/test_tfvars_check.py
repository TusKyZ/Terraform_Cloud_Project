"""Unit tests for HCL .tfvars parsing and environment profile verification."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from cloud_verify.cli import main
from cloud_verify.models import CheckStatus, EnvironmentTfvars, ProfileName
from cloud_verify.tfvars_check import (
    HclParseError,
    check_tfvars_pair,
    parse_tfvars_file,
    parse_tfvars_text,
    verify_tfvars_profile,
)

VALID_DEMO_TFVARS = """\
# Demo environment profile for short-lived deploys
alb_deletion_protection = false // allow single terraform destroy
app_subnet_cidrs        = ["10.0.11.0/24", "10.0.12.0/24"]
aws_region              = "ap-southeast-3"
azs                     = [
  "ap-southeast-3a",
  "ap-southeast-3b",
]
db_deletion_protection  = false
db_skip_final_snapshot  = true
db_subnet_cidrs         = ["10.0.21.0/24", "10.0.22.0/24"]
domain_name             = "webschool.example"
environment             = "demo"
owner                   = "Example School Group"
project                 = "web-school"
public_subnet_cidrs     = ["10.0.1.0/24", "10.0.2.0/24"]
vpc_cidr                = "10.0.0.0/16"
/* Pinned ECR Public image tag */
wordpress_image         = "public.ecr.aws/docker/library/wordpress:7.1.3-php8.3-apache"
"""

VALID_PROD_TFVARS = """\
alb_deletion_protection = true
app_subnet_cidrs        = ["10.0.11.0/24", "10.0.12.0/24"]
aws_region              = "ap-southeast-3"
azs                     = ["ap-southeast-3a", "ap-southeast-3b"]
db_deletion_protection  = true
db_skip_final_snapshot  = false
db_subnet_cidrs         = ["10.0.21.0/24", "10.0.22.0/24"]
domain_name             = "webschool.example"
environment             = "prod"
owner                   = "Example School Group"
project                 = "web-school"
public_subnet_cidrs     = ["10.0.1.0/24", "10.0.2.0/24"]
vpc_cidr                = "10.0.0.0/16"
wordpress_image         = "public.ecr.aws/docker/library/wordpress:7.1.3-php8.3-apache"
"""


def test_parse_tfvars_handles_comments_multiline_lists_and_types() -> None:
    parsed = parse_tfvars_text(VALID_DEMO_TFVARS)
    assert parsed["alb_deletion_protection"] is False
    assert parsed["db_skip_final_snapshot"] is True
    assert parsed["azs"] == ["ap-southeast-3a", "ap-southeast-3b"]
    assert parsed["environment"] == "demo"
    assert parsed["wordpress_image"] == (
        "public.ecr.aws/docker/library/wordpress:7.1.3-php8.3-apache"
    )


def test_parse_tfvars_handles_nested_objects_numbers_and_escapes() -> None:
    raw = """\
    count = 3
    ratio = 1.5
    note = "line1\\n\\"quoted\\""
    tags = {
      env = "prod",
      "cost-center" = "edu-01"
    }
    """
    parsed = parse_tfvars_text(raw)
    assert parsed["count"] == 3
    assert parsed["ratio"] == 1.5
    assert parsed["note"] == 'line1\n"quoted"'
    assert parsed["tags"] == {"env": "prod", "cost-center": "edu-01"}


def test_parse_tfvars_rejects_duplicate_keys() -> None:
    raw = 'environment = "demo"\nenvironment = "prod"\n'
    with pytest.raises(HclParseError, match="Duplicate"):
        parse_tfvars_text(raw)


def test_parse_tfvars_rejects_unterminated_string() -> None:
    raw = 'environment = "demo\n'
    with pytest.raises(HclParseError):
        parse_tfvars_text(raw)


def test_environment_tfvars_model_strict_contract_rejects_string_bool() -> None:
    raw = parse_tfvars_text(VALID_PROD_TFVARS)
    raw["alb_deletion_protection"] = "true"
    with pytest.raises(ValidationError):
        EnvironmentTfvars.model_validate(raw)


def test_parse_tfvars_supports_heredocs() -> None:
    raw = """\
    description = <<-EOF
      hello
      world
    EOF
    """
    parsed = parse_tfvars_text(raw)
    assert parsed["description"] == "hello\nworld"


def test_unknown_variable_in_tfvars_fails_schema(tmp_path: Path) -> None:
    extra = VALID_PROD_TFVARS + 'unexpected_flag = "nope"\n'
    prod_path = tmp_path / "prod.tfvars"
    prod_path.write_text(extra, encoding="utf-8")

    results = verify_tfvars_profile(prod_path, ProfileName.PROD)
    assert len(results) == 1
    assert results[0].check_id == "tfvars.prod.schema"
    assert results[0].status == CheckStatus.FAIL


def test_mismatched_az_region_fails_cidr_check(tmp_path: Path) -> None:
    bad_az = VALID_PROD_TFVARS.replace(
        'azs                     = ["ap-southeast-3a", "ap-southeast-3b"]',
        'azs                     = ["ap-southeast-1a", "ap-southeast-1b"]',
    )
    prod_path = tmp_path / "prod.tfvars"
    prod_path.write_text(bad_az, encoding="utf-8")

    results = verify_tfvars_profile(prod_path, ProfileName.PROD)
    failed_ids = {r.check_id for r in results if r.status == CheckStatus.FAIL}
    assert "tfvars.prod.cidrs" in failed_ids


def test_verify_demo_and_prod_profiles_pass(tmp_path: Path) -> None:
    demo_path = tmp_path / "demo.tfvars"
    prod_path = tmp_path / "prod.tfvars"
    demo_path.write_text(VALID_DEMO_TFVARS, encoding="utf-8")
    prod_path.write_text(VALID_PROD_TFVARS, encoding="utf-8")

    report = check_tfvars_pair(demo_path=demo_path, prod_path=prod_path)
    assert report.ok is True
    assert report.failed == 0
    assert report.passed >= 10


def test_prod_profile_fails_when_deletion_protection_disabled(tmp_path: Path) -> None:
    bad_prod = VALID_PROD_TFVARS.replace(
        "db_deletion_protection  = true", "db_deletion_protection  = false"
    )
    prod_path = tmp_path / "prod.tfvars"
    prod_path.write_text(bad_prod, encoding="utf-8")

    results = verify_tfvars_profile(prod_path, ProfileName.PROD)
    failed_ids = {r.check_id for r in results if r.status == CheckStatus.FAIL}
    assert "tfvars.prod.db_deletion_protection" in failed_ids


def test_prod_profile_fails_when_skip_final_snapshot_enabled(tmp_path: Path) -> None:
    bad_prod = VALID_PROD_TFVARS.replace(
        "db_skip_final_snapshot  = false", "db_skip_final_snapshot  = true"
    )
    prod_path = tmp_path / "prod.tfvars"
    prod_path.write_text(bad_prod, encoding="utf-8")

    results = verify_tfvars_profile(prod_path, ProfileName.PROD)
    failed_ids = {r.check_id for r in results if r.status == CheckStatus.FAIL}
    assert "tfvars.prod.db_skip_final_snapshot" in failed_ids


def test_demo_profile_fails_when_environment_is_wrong(tmp_path: Path) -> None:
    bad_demo = VALID_DEMO_TFVARS.replace('environment             = "demo"', 'environment = "prod"')
    demo_path = tmp_path / "demo.tfvars"
    demo_path.write_text(bad_demo, encoding="utf-8")

    results = verify_tfvars_profile(demo_path, ProfileName.DEMO)
    failed_ids = {r.check_id for r in results if r.status == CheckStatus.FAIL}
    assert "tfvars.demo.environment" in failed_ids


def test_fails_on_overlapping_or_out_of_vpc_subnet_cidrs(tmp_path: Path) -> None:
    bad_cidrs = VALID_PROD_TFVARS.replace(
        'app_subnet_cidrs        = ["10.0.11.0/24", "10.0.12.0/24"]',
        'app_subnet_cidrs        = ["10.0.1.0/24", "10.1.12.0/24"]',
    )
    prod_path = tmp_path / "prod.tfvars"
    prod_path.write_text(bad_cidrs, encoding="utf-8")

    results = verify_tfvars_profile(prod_path, ProfileName.PROD)
    failed_ids = {r.check_id for r in results if r.status == CheckStatus.FAIL}
    assert "tfvars.prod.cidrs" in failed_ids


def test_fails_on_unpinned_or_dockerhub_wordpress_image(tmp_path: Path) -> None:
    for bad_image in [
        "public.ecr.aws/docker/library/wordpress:latest",
        "public.ecr.aws/docker/library/wordpress:7.1-php8.3-apache",
        "wordpress:7.1.3-php8.3-apache",
        "public.ecr.aws/docker/library/wordpress:php8.3-apache",
    ]:
        bad_text = VALID_PROD_TFVARS.replace(
            "public.ecr.aws/docker/library/wordpress:7.1.3-php8.3-apache",
            bad_image,
        )
        prod_path = tmp_path / "prod.tfvars"
        prod_path.write_text(bad_text, encoding="utf-8")

        results = verify_tfvars_profile(prod_path, ProfileName.PROD)
        failed_ids = {r.check_id for r in results if r.status == CheckStatus.FAIL}
        assert "tfvars.prod.wordpress_image" in failed_ids


def test_parse_tfvars_file_missing_path_raises(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        parse_tfvars_file(tmp_path / "missing.tfvars")


def test_cli_check_tfvars_json_output(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    demo_path = tmp_path / "demo.tfvars"
    prod_path = tmp_path / "prod.tfvars"
    demo_path.write_text(VALID_DEMO_TFVARS, encoding="utf-8")
    prod_path.write_text(VALID_PROD_TFVARS, encoding="utf-8")

    exit_code = main(
        ["check-tfvars", "--demo", str(demo_path), "--prod", str(prod_path), "--json"]
    )
    assert exit_code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["suite"] == "check-tfvars"
    assert payload["ok"] is True
    assert all(check["status"] == "PASS" for check in payload["checks"])


def test_cli_check_tfvars_returns_nonzero_on_failure(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    demo_path = tmp_path / "demo.tfvars"
    prod_path = tmp_path / "prod.tfvars"
    demo_path.write_text(VALID_DEMO_TFVARS, encoding="utf-8")
    prod_path.write_text(VALID_DEMO_TFVARS, encoding="utf-8")

    exit_code = main(["check-tfvars", "--demo", str(demo_path), "--prod", str(prod_path)])
    assert exit_code == 1
    out = capsys.readouterr().out
    assert "[FAIL]" in out
