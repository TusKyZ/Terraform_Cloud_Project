"""Unit tests for X1-X14 post-deployment smoke tests using deterministic fakes."""

from __future__ import annotations

import json
from dataclasses import dataclass, field

import boto3
import pytest
from botocore.stub import Stubber
from pydantic import ValidationError

from cloud_verify.cli import main
from cloud_verify.models import CheckStatus, SmokeConfig
from cloud_verify.smoke_test import (
    AsgInfo,
    AwsInspectionError,
    Boto3AwsInspector,
    CloudFrontDistributionInfo,
    Ec2InstanceInfo,
    HttpRequestError,
    HttpResponse,
    RdsInstanceInfo,
    ScalingAlarmInfo,
    SmokeDependencies,
    TargetHealthSummary,
    TlsInfo,
    build_container_imds_probe_command,
    parse_container_imds_probe_output,
    run_smoke_suite,
)


@dataclass
class FakeHttpClient:
    """Deterministic HTTP fake covering X1, X2, X3, X8, X9, X11, X12, X13."""

    alb_times_out: bool = True
    alb_status_code: int = 403
    install_status_code: int = 403
    security_headers: dict[str, str] = field(
        default_factory=lambda: {
            "strict-transport-security": "max-age=31536000",
            "x-content-type-options": "nosniff",
            "x-frame-options": "SAMEORIGIN",
            "referrer-policy": "strict-origin-when-cross-origin",
        }
    )
    redirect_location: str = "https://webschool.example/hello-world/"
    static_cache_hits: bool = True
    home_responses: list[int] = field(default_factory=list)
    events: list[str] | None = None
    _seen_static_urls: set[str] = field(default_factory=set)
    _home_call_index: int = 0

    def request(
        self,
        method: str,
        url: str,
        *,
        follow_redirects: bool = False,
        timeout: float = 5.0,
        headers: dict[str, str] | None = None,
    ) -> HttpResponse:
        _ = (method, follow_redirects, timeout, headers)

        if url == "http://webschool.example/":
            return HttpResponse(
                status_code=301,
                headers={"location": "https://webschool.example/"},
            )

        if url == "https://www.webschool.example/news?page=2":
            return HttpResponse(
                status_code=301,
                headers={"location": "https://webschool.example/news?page=2"},
            )

        if ".elb.amazonaws.com" in url or "origin.webschool.example" in url:
            if self.alb_times_out:
                raise HttpRequestError("Connection timed out reaching ALB directly")
            return HttpResponse(status_code=self.alb_status_code, headers={})

        if "/wp-admin/install.php" in url or "/wp-admin/%69nstall.php" in url:
            return HttpResponse(status_code=self.install_status_code, headers={})

        if url in (
            "https://webschool.example/hello-world",
            "https://webschool.example/custom-post",
        ):
            return HttpResponse(
                status_code=301,
                headers={"location": self.redirect_location},
            )

        if "/wp-includes/" in url:
            already_seen = url in self._seen_static_urls
            self._seen_static_urls.add(url)
            cache_header = (
                "Hit from cloudfront"
                if (already_seen and self.static_cache_hits)
                else "Miss from cloudfront"
            )
            return HttpResponse(
                status_code=200,
                headers={"x-cache": cache_header, **self.security_headers},
            )

        if url == "https://webschool.example/":
            if self.events is not None:
                self.events.append("GET /")
            if self.home_responses:
                idx = min(self._home_call_index, len(self.home_responses) - 1)
                self._home_call_index += 1
                return HttpResponse(
                    status_code=self.home_responses[idx],
                    headers=dict(self.security_headers),
                )
            return HttpResponse(status_code=200, headers=dict(self.security_headers))

        raise AssertionError(f"Unexpected URL in fake HTTP client: {url}")


@dataclass
class FakeTlsInspector:
    """Deterministic TLS and TCP reachability fake."""

    protocol_version: str = "TLSv1.3"
    db_tcp_reachable: bool = False
    alb_tcp_reachable: bool = False

    def inspect_tls(self, host: str, port: int = 443, *, timeout: float = 5.0) -> TlsInfo:
        _ = (port, timeout)
        return TlsInfo(
            protocol_version=self.protocol_version,
            cipher_name="TLS_AES_256_GCM_SHA384",
            subject_common_name=host,
            san_dns_names=[host, f"www.{host}"],
        )

    def is_tcp_reachable(self, host: str, port: int, *, timeout: float = 3.0) -> bool:
        _ = timeout
        if port == 3306 or "rds.amazonaws.com" in host:
            return self.db_tcp_reachable
        return self.alb_tcp_reachable


@dataclass
class FakeDnsResolver:
    """Deterministic DNS fake."""

    db_ips: list[str] = field(default_factory=lambda: ["10.0.21.14"])
    site_ipv4: list[str] = field(default_factory=lambda: ["13.35.12.10"])
    site_ipv6: list[str] = field(default_factory=lambda: ["2600:9000::1"])

    def resolve_a(self, hostname: str) -> list[str]:
        if "rds.amazonaws.com" in hostname:
            return list(self.db_ips)
        return list(self.site_ipv4)

    def resolve_aaaa(self, hostname: str) -> list[str]:
        if "rds.amazonaws.com" in hostname:
            return []
        return list(self.site_ipv6)


@dataclass
class FakeAwsInspector:
    """Deterministic AWS control-plane fake covering RDS, ASG, EC2, SSM, CloudWatch, ELBv2, CF."""

    db_publicly_accessible: bool = False
    ssh_ingress_open: bool = False
    ssm_ping_status: str = "Online"
    imds_hop_limit: int = 1
    container_imds_blocked: bool | None = True
    unhealthy_targets: int = 0
    unhealthy_on_poll: int | None = None
    replace_instance_on_poll: int | None = None
    rotation_called: bool = False
    rotation_completes_on_poll: int | None = 1
    events: list[str] | None = None
    _rotation_polls: int = 0
    failover_called: bool = False
    _target_health_polls: int = 0
    _asg_polls: int = 0

    def describe_db_instance(self, db_id: str) -> RdsInstanceInfo:
        return RdsInstanceInfo(
            db_identifier=db_id,
            endpoint_address=f"{db_id}.abc123.ap-southeast-3.rds.amazonaws.com",
            endpoint_port=3306,
            publicly_accessible=self.db_publicly_accessible,
            multi_az=True,
            storage_encrypted=True,
            status="available",
            master_secret_arn="arn:aws:secretsmanager:ap-southeast-3:111122223333:secret:rds-db",
        )

    def describe_asg(self, asg_name: str) -> AsgInfo:
        self._asg_polls += 1
        instance_id = "i-0123456789abcdef0"
        if (
            self.replace_instance_on_poll is not None
            and self._asg_polls >= self.replace_instance_on_poll
        ):
            instance_id = "i-0replacement99999"
        return AsgInfo(
            asg_name=asg_name,
            min_size=1,
            max_size=4,
            desired_capacity=1,
            target_group_arns=["arn:aws:elasticloadbalancing:ap-southeast-3:111122223333:tg/app/1"],
            instances=[
                Ec2InstanceInfo(
                    instance_id=instance_id,
                    lifecycle_state="InService",
                    key_name=None,
                    public_ip_address=None,
                    http_tokens="required",
                    http_put_response_hop_limit=self.imds_hop_limit,
                    security_group_ids=["sg-app-12345"],
                    ssm_ping_status=self.ssm_ping_status,
                )
            ],
        )

    def has_ssh_ingress(self, security_group_ids: list[str]) -> bool:
        _ = security_group_ids
        return self.ssh_ingress_open

    def describe_scaling_alarms(self, asg_name: str) -> list[ScalingAlarmInfo]:
        return [
            ScalingAlarmInfo(
                alarm_name=f"{asg_name}-cpu-high",
                comparison_operator="GreaterThanThreshold",
                threshold=80.0,
                period=300,
                evaluation_periods=6,
                state_value="OK",
            ),
            ScalingAlarmInfo(
                alarm_name=f"{asg_name}-cpu-low",
                comparison_operator="LessThanThreshold",
                threshold=40.0,
                period=300,
                evaluation_periods=6,
                state_value="OK",
            ),
        ]

    def describe_target_health(self, target_group_arns: list[str]) -> list[TargetHealthSummary]:
        self._target_health_polls += 1
        unhealthy = self.unhealthy_targets
        if (
            self.unhealthy_on_poll is not None
            and self._target_health_polls >= self.unhealthy_on_poll
        ):
            unhealthy = 1
        return [
            TargetHealthSummary(
                target_group_arn=arn,
                health_check_path="/license.txt",
                healthy_count=1 if unhealthy == 0 else 0,
                unhealthy_count=unhealthy,
            )
            for arn in target_group_arns
        ]

    def describe_distribution(self, distribution_id: str) -> CloudFrontDistributionInfo:
        return CloudFrontDistributionInfo(
            distribution_id=distribution_id,
            domain_name="d111111abcdef8.cloudfront.net",
            status="Deployed",
            enabled=True,
            ordered_path_patterns=["/wp-content/*", "/wp-includes/*"],
        )

    def probe_container_imds_blocked(self, instance_id: str) -> bool | None:
        _ = instance_id
        return self.container_imds_blocked

    def trigger_secret_rotation(self, secret_arn: str) -> str:
        self.rotation_called = True
        if self.events is not None:
            self.events.append("rotate")
        return f"version-rotated-{secret_arn[-6:]}"

    def secret_version_is_current(self, secret_arn: str, version_id: str) -> bool:
        _ = (secret_arn, version_id)
        self._rotation_polls += 1
        if self.events is not None:
            self.events.append("rotation-poll")
        return (
            self.rotation_completes_on_poll is not None
            and self._rotation_polls >= self.rotation_completes_on_poll
        )

    def reboot_db_with_failover(self, db_id: str) -> str:
        self.failover_called = True
        return f"rebooting-{db_id}"


def make_config(*, include_disruptive: bool = False) -> SmokeConfig:
    return SmokeConfig(
        domain="webschool.example",
        region="ap-southeast-3",
        alb_dns="web-school-prod-alb-123.ap-southeast-3.elb.amazonaws.com",
        distribution_id="E1234567890ABC",
        asg_name="web-school-prod-app-asg",
        db_id="web-school-prod-db",
        db_secret_arn="arn:aws:secretsmanager:ap-southeast-3:111122223333:secret:rds-db",
        include_disruptive=include_disruptive,
    )


def test_smoke_suite_runs_all_14_checks_and_skips_disruptive_by_default() -> None:
    aws = FakeAwsInspector()
    deps = SmokeDependencies(
        http=FakeHttpClient(),
        tls=FakeTlsInspector(),
        dns=FakeDnsResolver(),
        aws=aws,
    )
    report = run_smoke_suite(make_config(include_disruptive=False), deps)

    by_id = {c.check_id: c for c in report.checks}
    assert set(by_id.keys()) == {f"X{i}" for i in range(1, 15)}
    assert report.ok is True
    assert report.failed == 0

    for check_id in ("X11", "X14"):
        assert by_id[check_id].status == CheckStatus.SKIP
        assert "--include-disruptive" in by_id[check_id].message

    for check_id in ("X1", "X2", "X3", "X4", "X5", "X6", "X7", "X8", "X9", "X10", "X12", "X13"):
        assert by_id[check_id].status == CheckStatus.PASS

    assert aws.rotation_called is False
    assert aws.failover_called is False


def test_smoke_suite_runs_disruptive_checks_when_flag_enabled() -> None:
    aws = FakeAwsInspector()
    sleep_calls: list[float] = []
    deps = SmokeDependencies(
        http=FakeHttpClient(),
        tls=FakeTlsInspector(),
        dns=FakeDnsResolver(),
        aws=aws,
        sleep=sleep_calls.append,
    )
    report = run_smoke_suite(make_config(include_disruptive=True), deps)

    by_id = {c.check_id: c for c in report.checks}
    assert report.ok is True
    assert report.skipped == 0
    assert report.passed == 14
    assert by_id["X6"].status == CheckStatus.PASS
    assert by_id["X7"].status == CheckStatus.PASS
    assert by_id["X11"].status == CheckStatus.PASS
    assert by_id["X14"].status == CheckStatus.PASS
    assert aws.rotation_called is True
    assert aws.failover_called is True
    assert len(sleep_calls) >= 2


def test_x3_fails_when_alb_answers_200_directly() -> None:
    deps = SmokeDependencies(
        http=FakeHttpClient(alb_times_out=False, alb_status_code=200),
        tls=FakeTlsInspector(),
        dns=FakeDnsResolver(),
        aws=FakeAwsInspector(),
    )
    report = run_smoke_suite(make_config(), deps)
    by_id = {c.check_id: c for c in report.checks}
    assert by_id["X3"].status == CheckStatus.FAIL


def test_x3_passes_when_alb_returns_403_without_origin_secret() -> None:
    deps = SmokeDependencies(
        http=FakeHttpClient(alb_times_out=False, alb_status_code=403),
        tls=FakeTlsInspector(),
        dns=FakeDnsResolver(),
        aws=FakeAwsInspector(),
    )
    report = run_smoke_suite(make_config(), deps)
    by_id = {c.check_id: c for c in report.checks}
    assert by_id["X3"].status == CheckStatus.PASS


def test_x8_fails_when_cloudfront_does_not_cache_static_asset() -> None:
    deps = SmokeDependencies(
        http=FakeHttpClient(static_cache_hits=False),
        tls=FakeTlsInspector(),
        dns=FakeDnsResolver(),
        aws=FakeAwsInspector(),
    )
    report = run_smoke_suite(make_config(), deps)
    by_id = {c.check_id: c for c in report.checks}
    assert by_id["X8"].status == CheckStatus.FAIL


def test_optional_aws_checks_skip_cleanly_when_ids_omitted() -> None:
    minimal_cfg = SmokeConfig(domain="webschool.example", region="ap-southeast-3")
    deps = SmokeDependencies(
        http=FakeHttpClient(),
        tls=FakeTlsInspector(),
        dns=FakeDnsResolver(),
        aws=FakeAwsInspector(),
    )
    report = run_smoke_suite(minimal_cfg, deps)
    by_id = {c.check_id: c for c in report.checks}
    assert report.ok is True
    for check_id in ("X4", "X5", "X6", "X7", "X10", "X11", "X14"):
        assert by_id[check_id].status == CheckStatus.SKIP


def test_smoke_config_rejects_url_with_scheme() -> None:
    with pytest.raises(ValidationError):
        SmokeConfig(domain="https://webschool.example", region="ap-southeast-3")


def test_x4_fails_when_rds_resolves_to_public_ip_or_reachable() -> None:
    deps = SmokeDependencies(
        http=FakeHttpClient(),
        tls=FakeTlsInspector(db_tcp_reachable=True),
        dns=FakeDnsResolver(db_ips=["54.179.10.20"]),
        aws=FakeAwsInspector(db_publicly_accessible=True),
    )
    report = run_smoke_suite(make_config(), deps)
    by_id = {c.check_id: c for c in report.checks}
    assert by_id["X4"].status == CheckStatus.FAIL


def test_x5_fails_when_ssh_port_22_is_open() -> None:
    deps = SmokeDependencies(
        http=FakeHttpClient(),
        tls=FakeTlsInspector(),
        dns=FakeDnsResolver(),
        aws=FakeAwsInspector(ssh_ingress_open=True),
    )
    report = run_smoke_suite(make_config(), deps)
    by_id = {c.check_id: c for c in report.checks}
    assert by_id["X5"].status == CheckStatus.FAIL


def test_x9_fails_when_hsts_header_missing() -> None:
    headers = {
        "x-content-type-options": "nosniff",
        "x-frame-options": "SAMEORIGIN",
        "referrer-policy": "strict-origin-when-cross-origin",
    }
    deps = SmokeDependencies(
        http=FakeHttpClient(security_headers=headers),
        tls=FakeTlsInspector(),
        dns=FakeDnsResolver(),
        aws=FakeAwsInspector(),
    )
    report = run_smoke_suite(make_config(), deps)
    by_id = {c.check_id: c for c in report.checks}
    assert by_id["X9"].status == CheckStatus.FAIL


def test_x10_fails_when_container_can_reach_imds() -> None:
    deps = SmokeDependencies(
        http=FakeHttpClient(),
        tls=FakeTlsInspector(),
        dns=FakeDnsResolver(),
        aws=FakeAwsInspector(imds_hop_limit=2, container_imds_blocked=False),
    )
    report = run_smoke_suite(make_config(), deps)
    by_id = {c.check_id: c for c in report.checks}
    assert by_id["X10"].status == CheckStatus.FAIL


def test_x12_fails_when_installer_returns_200() -> None:
    deps = SmokeDependencies(
        http=FakeHttpClient(install_status_code=200),
        tls=FakeTlsInspector(),
        dns=FakeDnsResolver(),
        aws=FakeAwsInspector(),
    )
    report = run_smoke_suite(make_config(), deps)
    by_id = {c.check_id: c for c in report.checks}
    assert by_id["X12"].status == CheckStatus.FAIL


def test_x13_fails_when_redirect_leaks_origin_domain() -> None:
    deps = SmokeDependencies(
        http=FakeHttpClient(redirect_location="https://origin.webschool.example/hello-world/"),
        tls=FakeTlsInspector(),
        dns=FakeDnsResolver(),
        aws=FakeAwsInspector(),
    )
    report = run_smoke_suite(make_config(), deps)
    by_id = {c.check_id: c for c in report.checks}
    assert by_id["X13"].status == CheckStatus.FAIL
    assert "origin.webschool.example" in by_id["X13"].message


def test_x13_default_probe_path_is_wordpress_post_and_cli_override_works(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    cfg = SmokeConfig(domain="webschool.example", region="ap-southeast-3")
    assert cfg.redirect_probe_path == "/hello-world"

    deps = SmokeDependencies(
        http=FakeHttpClient(redirect_location="https://webschool.example/custom-post/"),
        tls=FakeTlsInspector(),
        dns=FakeDnsResolver(),
        aws=FakeAwsInspector(),
    )
    monkeypatch.setattr("cloud_verify.cli.build_smoke_dependencies", lambda _cfg: deps)
    exit_code = main(
        [
            "smoke",
            "--domain",
            "webschool.example",
            "--region",
            "ap-southeast-3",
            "--redirect-probe-path",
            "/custom-post",
            "--json",
        ]
    )
    assert exit_code == 0
    payload = json.loads(capsys.readouterr().out)
    x13 = next(c for c in payload["checks"] if c["check_id"] == "X13")
    assert x13["status"] == "PASS"
    assert x13["details"]["location"] == "https://webschool.example/custom-post/"


def test_x10_imds_probe_command_targets_wordpress_container_and_handles_unknown() -> None:
    cmd = build_container_imds_probe_command()
    assert "docker inspect -f '{{.State.Running}}' wordpress" in cmd
    assert "docker exec wordpress php -r" in cmd
    assert "ancestor=wordpress" not in cmd

    assert parse_container_imds_probe_output("Success", "BLOCKED\n") is True
    assert parse_container_imds_probe_output("Success", "LEAKED\n") is False
    assert parse_container_imds_probe_output("Success", "UNKNOWN:container_not_running\n") is None
    assert parse_container_imds_probe_output("Success", "UNKNOWN:exec_failed\n") is None
    assert parse_container_imds_probe_output("Failed", "BLOCKED\n") is None
    assert parse_container_imds_probe_output("TimedOut", "") is None


def test_x11_polls_across_transient_500_errors_until_site_recovers() -> None:
    sleep_calls: list[float] = []
    # X9 consumes first GET/HEAD on / with 200, then X11 sees 500, 500, 200
    http = FakeHttpClient(home_responses=[200, 500, 500, 200])
    deps = SmokeDependencies(
        http=http,
        tls=FakeTlsInspector(),
        dns=FakeDnsResolver(),
        aws=FakeAwsInspector(),
        sleep=sleep_calls.append,
    )
    cfg = make_config(include_disruptive=True)
    report = run_smoke_suite(cfg, deps)
    by_id = {c.check_id: c for c in report.checks}
    assert by_id["X11"].status == CheckStatus.PASS
    assert by_id["X11"].details["attempts"] == 3
    assert by_id["X11"].details["transient_failures"] == 2
    assert len(sleep_calls) >= 3


def test_x11_fails_when_site_never_recovers_within_poll_budget() -> None:
    sleep_calls: list[float] = []
    http = FakeHttpClient(home_responses=[200, 500, 500, 500])
    deps = SmokeDependencies(
        http=http,
        tls=FakeTlsInspector(),
        dns=FakeDnsResolver(),
        aws=FakeAwsInspector(),
        sleep=sleep_calls.append,
    )
    cfg = SmokeConfig(
        domain="webschool.example",
        region="ap-southeast-3",
        db_secret_arn="arn:aws:secretsmanager:ap-southeast-3:111122223333:secret:rds-db",
        include_disruptive=True,
        rotation_poll_attempts=3,
        rotation_poll_interval_seconds=5.0,
    )
    report = run_smoke_suite(cfg, deps)
    by_id = {c.check_id: c for c in report.checks}
    assert by_id["X11"].status == CheckStatus.FAIL
    assert len(sleep_calls) == 4


def test_x14_fails_when_targets_turn_unhealthy_during_failover() -> None:
    sleep_calls: list[float] = []
    deps = SmokeDependencies(
        http=FakeHttpClient(),
        tls=FakeTlsInspector(),
        dns=FakeDnsResolver(),
        aws=FakeAwsInspector(unhealthy_on_poll=2),
        sleep=sleep_calls.append,
    )
    report = run_smoke_suite(make_config(include_disruptive=True), deps)
    by_id = {c.check_id: c for c in report.checks}
    assert by_id["X14"].status == CheckStatus.FAIL
    assert len(sleep_calls) >= 2


def test_x14_fails_when_instance_is_replaced_during_failover() -> None:
    sleep_calls: list[float] = []
    # ASG polls: X5(1), X6(2), X7(3), X10(4), X14-before(5), X14-poll1(6), X14-poll2(7)
    deps = SmokeDependencies(
        http=FakeHttpClient(),
        tls=FakeTlsInspector(),
        dns=FakeDnsResolver(),
        aws=FakeAwsInspector(replace_instance_on_poll=7),
        sleep=sleep_calls.append,
    )
    report = run_smoke_suite(make_config(include_disruptive=True), deps)
    by_id = {c.check_id: c for c in report.checks}
    assert by_id["X14"].status == CheckStatus.FAIL
    assert "replaced" in by_id["X14"].message.lower()


def test_cli_smoke_uses_injected_dependencies_and_outputs_json(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    deps = SmokeDependencies(
        http=FakeHttpClient(),
        tls=FakeTlsInspector(),
        dns=FakeDnsResolver(),
        aws=FakeAwsInspector(),
    )
    monkeypatch.setattr("cloud_verify.cli.build_smoke_dependencies", lambda _cfg: deps)

    exit_code = main(
        [
            "smoke",
            "--domain",
            "webschool.example",
            "--region",
            "ap-southeast-3",
            "--alb-dns",
            "web-school-prod-alb-123.ap-southeast-3.elb.amazonaws.com",
            "--distribution-id",
            "E1234567890ABC",
            "--asg-name",
            "web-school-prod-app-asg",
            "--db-id",
            "web-school-prod-db",
            "--db-secret-arn",
            "arn:aws:secretsmanager:ap-southeast-3:111122223333:secret:rds-db",
            "--json",
        ]
    )
    assert exit_code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["suite"] == "smoke"
    assert payload["ok"] is True
    assert len(payload["checks"]) == 14


def test_cli_smoke_rejects_invalid_domain_cleanly(capsys: pytest.CaptureFixture[str]) -> None:
    exit_code = main(
        ["smoke", "--domain", "https://bad.example/path", "--region", "ap-southeast-3", "--json"]
    )
    assert exit_code == 1
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is False
    assert payload["checks"][0]["check_id"] == "smoke.config"


def test_x6_and_x7_say_they_check_settings_not_load() -> None:
    deps = SmokeDependencies(
        http=FakeHttpClient(),
        tls=FakeTlsInspector(),
        dns=FakeDnsResolver(),
        aws=FakeAwsInspector(),
    )
    report = run_smoke_suite(make_config(), deps)
    by_id = {c.check_id: c for c in report.checks}
    for check_id in ("X6", "X7"):
        assert by_id[check_id].status == CheckStatus.PASS
        assert "load" not in by_id[check_id].title.lower()
        assert "settings only" in by_id[check_id].message


def test_x10_fails_when_container_probe_is_inconclusive() -> None:
    deps = SmokeDependencies(
        http=FakeHttpClient(),
        tls=FakeTlsInspector(),
        dns=FakeDnsResolver(),
        aws=FakeAwsInspector(container_imds_blocked=None),
    )
    report = run_smoke_suite(make_config(), deps)
    by_id = {c.check_id: c for c in report.checks}
    assert by_id["X10"].status == CheckStatus.FAIL
    assert "inconclusive" in by_id["X10"].message
    assert by_id["X10"].details["inconclusive"] == ["i-0123456789abcdef0"]


def test_x11_waits_until_new_password_is_current_before_polling_site() -> None:
    events: list[str] = []
    aws = FakeAwsInspector(rotation_completes_on_poll=3, events=events)
    deps = SmokeDependencies(
        http=FakeHttpClient(events=events),
        tls=FakeTlsInspector(),
        dns=FakeDnsResolver(),
        aws=aws,
        sleep=lambda _seconds: None,
    )
    report = run_smoke_suite(make_config(include_disruptive=True), deps)
    by_id = {c.check_id: c for c in report.checks}
    after_rotation = events[events.index("rotate") + 1 :]
    assert after_rotation == ["rotation-poll", "rotation-poll", "rotation-poll", "GET /"]
    assert by_id["X11"].status == CheckStatus.PASS
    assert by_id["X11"].details["rotation_polls"] == 3


def test_x11_fails_without_testing_site_when_rotation_never_finishes() -> None:
    events: list[str] = []
    aws = FakeAwsInspector(rotation_completes_on_poll=None, events=events)
    deps = SmokeDependencies(
        http=FakeHttpClient(events=events),
        tls=FakeTlsInspector(),
        dns=FakeDnsResolver(),
        aws=aws,
        sleep=lambda _seconds: None,
    )
    cfg = SmokeConfig(
        domain="webschool.example",
        region="ap-southeast-3",
        db_secret_arn="arn:aws:secretsmanager:ap-southeast-3:111122223333:secret:rds-db",
        include_disruptive=True,
        rotation_poll_attempts=4,
    )
    report = run_smoke_suite(cfg, deps)
    by_id = {c.check_id: c for c in report.checks}
    assert by_id["X11"].status == CheckStatus.FAIL
    assert "did not finish" in by_id["X11"].message
    assert events[events.index("rotate") + 1 :] == ["rotation-poll"] * 4


def test_boto3_secret_version_is_current_needs_awscurrent_on_that_version(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Fake credentials in a throwaway default session: no real account is ever used,
    # and botocore skips its slow EC2 metadata credential lookup.
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "testing")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "testing")
    monkeypatch.delenv("AWS_SESSION_TOKEN", raising=False)
    monkeypatch.delenv("AWS_PROFILE", raising=False)
    monkeypatch.setattr(boto3, "DEFAULT_SESSION", None)
    arn = "arn:aws:secretsmanager:ap-southeast-3:111122223333:secret:rds-db"
    old_version = "a1b2c3d4-5678-90ab-cdef-EXAMPLE11111"
    new_version = "a1b2c3d4-5678-90ab-cdef-EXAMPLE22222"
    inspector = Boto3AwsInspector(region="ap-southeast-3")
    stubber = Stubber(inspector._secrets)
    stubber.add_response(
        "describe_secret",
        {"VersionIdsToStages": {old_version: ["AWSCURRENT"], new_version: ["AWSPENDING"]}},
        {"SecretId": arn},
    )
    stubber.add_response(
        "describe_secret",
        {"VersionIdsToStages": {old_version: ["AWSPREVIOUS"], new_version: ["AWSCURRENT"]}},
        {"SecretId": arn},
    )
    stubber.add_client_error(
        "describe_secret",
        service_error_code="AccessDeniedException",
        expected_params={"SecretId": arn},
    )
    with stubber:
        assert inspector.secret_version_is_current(arn, new_version) is False
        assert inspector.secret_version_is_current(arn, new_version) is True
        with pytest.raises(AwsInspectionError, match="Failed to describe secret"):
            inspector.secret_version_is_current(arn, new_version)
    stubber.assert_no_pending_responses()
