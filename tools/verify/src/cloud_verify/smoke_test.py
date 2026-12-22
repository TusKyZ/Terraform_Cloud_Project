"""Post-deployment live smoke verification suite (X1-X14).

Uses dependency-injected Protocol interfaces (HttpClient, TlsInspector,
DnsResolver, AwsInspector) with production implementations (httpx, ssl/socket,
dnspython, boto3) and deterministic fakes for pytest.
"""

from __future__ import annotations

import ipaddress
import socket
import ssl
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol, cast, runtime_checkable

import boto3
import dns.exception
import dns.rdtypes.IN.A
import dns.rdtypes.IN.AAAA
import dns.resolver
import httpx
from botocore.exceptions import BotoCoreError, ClientError
from pydantic import BaseModel, ConfigDict, Field, field_validator

from cloud_verify.models import CheckResult, CheckStatus, SmokeConfig, VerificationReport


class HttpRequestError(RuntimeError):
    """Raised when an HTTP probe fails at the transport/connection level."""


class AwsInspectionError(RuntimeError):
    """Raised when an AWS control-plane query or operation fails."""


class HttpResponse(BaseModel):
    """Normalized HTTP response DTO."""

    model_config = ConfigDict(strict=True, frozen=True, extra="forbid")

    status_code: int
    headers: dict[str, str] = Field(default_factory=dict)
    body_preview: str = ""

    @field_validator("headers")
    @classmethod
    def _normalize_headers(cls, value: dict[str, str]) -> dict[str, str]:
        return {k.lower(): v for k, v in value.items()}


class TlsInfo(BaseModel):
    """Observed TLS handshake parameters."""

    model_config = ConfigDict(strict=True, frozen=True, extra="forbid")

    protocol_version: str
    cipher_name: str
    subject_common_name: str | None = None
    san_dns_names: list[str] = Field(default_factory=list)


class RdsInstanceInfo(BaseModel):
    """Summary of a live RDS DB instance."""

    model_config = ConfigDict(strict=True, frozen=True, extra="forbid")

    db_identifier: str
    endpoint_address: str
    endpoint_port: int
    publicly_accessible: bool
    multi_az: bool
    storage_encrypted: bool
    status: str
    master_secret_arn: str | None = None


class Ec2InstanceInfo(BaseModel):
    """Summary of an EC2 instance inside the WordPress Auto Scaling group."""

    model_config = ConfigDict(strict=True, frozen=True, extra="forbid")

    instance_id: str
    lifecycle_state: str
    key_name: str | None = None
    public_ip_address: str | None = None
    http_tokens: str = ""
    http_put_response_hop_limit: int = 0
    security_group_ids: list[str] = Field(default_factory=list)
    ssm_ping_status: str | None = None


class ScalingAlarmInfo(BaseModel):
    """Summary of a CloudWatch CPU scaling alarm attached to the ASG."""

    model_config = ConfigDict(strict=True, frozen=True, extra="forbid")

    alarm_name: str
    comparison_operator: str
    threshold: float
    period: int
    evaluation_periods: int
    state_value: str


class AsgInfo(BaseModel):
    """Summary of an Auto Scaling group and its member instances."""

    model_config = ConfigDict(strict=True, frozen=True, extra="forbid")

    asg_name: str
    min_size: int
    max_size: int
    desired_capacity: int
    target_group_arns: list[str] = Field(default_factory=list)
    instances: list[Ec2InstanceInfo] = Field(default_factory=list)


class TargetHealthSummary(BaseModel):
    """Summary of ALB target group health and probe path."""

    model_config = ConfigDict(strict=True, frozen=True, extra="forbid")

    target_group_arn: str
    health_check_path: str
    healthy_count: int
    unhealthy_count: int


class CloudFrontDistributionInfo(BaseModel):
    """Summary of a CloudFront distribution and its ordered path patterns."""

    model_config = ConfigDict(strict=True, frozen=True, extra="forbid")

    distribution_id: str
    domain_name: str
    status: str
    enabled: bool
    ordered_path_patterns: list[str] = Field(default_factory=list)


@runtime_checkable
class HttpClient(Protocol):
    """Protocol for HTTP requests used by smoke checks."""

    def request(
        self,
        method: str,
        url: str,
        *,
        follow_redirects: bool = False,
        timeout: float = 5.0,
        headers: dict[str, str] | None = None,
    ) -> HttpResponse: ...


@runtime_checkable
class TlsInspector(Protocol):
    """Protocol for TLS certificate/version and TCP reachability checks."""

    def inspect_tls(self, host: str, port: int = 443, *, timeout: float = 5.0) -> TlsInfo: ...

    def is_tcp_reachable(self, host: str, port: int, *, timeout: float = 3.0) -> bool: ...


@runtime_checkable
class DnsResolver(Protocol):
    """Protocol for DNS A and AAAA lookups."""

    def resolve_a(self, hostname: str) -> list[str]: ...

    def resolve_aaaa(self, hostname: str) -> list[str]: ...


@runtime_checkable
class AwsInspector(Protocol):
    """Protocol for AWS control-plane inspection and optional disruptive operations."""

    def describe_db_instance(self, db_id: str) -> RdsInstanceInfo: ...

    def describe_asg(self, asg_name: str) -> AsgInfo: ...

    def has_ssh_ingress(self, security_group_ids: list[str]) -> bool: ...

    def describe_scaling_alarms(self, asg_name: str) -> list[ScalingAlarmInfo]: ...

    def describe_target_health(self, target_group_arns: list[str]) -> list[TargetHealthSummary]: ...

    def describe_distribution(self, distribution_id: str) -> CloudFrontDistributionInfo: ...

    def probe_container_imds_blocked(self, instance_id: str) -> bool | None: ...

    def trigger_secret_rotation(self, secret_arn: str) -> str: ...

    def secret_version_is_current(self, secret_arn: str, version_id: str) -> bool:
        """True once version_id carries the AWSCURRENT stage, i.e. the rotation has finished."""
        ...

    def reboot_db_with_failover(self, db_id: str) -> str: ...


@dataclass(frozen=True)
class SmokeDependencies:
    """Dependency container injected into run_smoke_suite."""

    http: HttpClient
    tls: TlsInspector
    dns: DnsResolver
    aws: AwsInspector
    sleep: Callable[[float], None] = time.sleep


def build_container_imds_probe_command(container_name: str = "wordpress") -> str:
    """Build SSM shell command verifying IMDSv2 is unreachable from the named container.

    Uses PHP's built-in socket support inside the WordPress container (no curl
    dependency) and explicitly reports UNKNOWN when the container is stopped or
    docker exec fails so failures never masquerade as BLOCKED.
    """
    php_probe = (
        '$fp = @fsockopen("169.254.169.254", 80, $errno, $errstr, 2); '
        'if (!$fp) { echo "BLOCKED\\n"; exit(0); } '
        'stream_set_timeout($fp, 2); '
        '$req = "PUT /latest/api/token HTTP/1.1\\r\\nHost: 169.254.169.254\\r\\n'
        'X-aws-ec2-metadata-token-ttl-seconds: 60\\r\\nContent-Length: 0\\r\\n'
        'Connection: close\\r\\n\\r\\n"; '
        '@fwrite($fp, $req); '
        '$resp = (string) @fread($fp, 512); '
        '@fclose($fp); '
        'echo (preg_match("/^HTTP\\/1\\.[01] 200/", $resp) === 1) ? "LEAKED\\n" : "BLOCKED\\n";'
    )
    return (
        f'if [ "$(docker inspect -f \'{{{{.State.Running}}}}\' {container_name} 2>/dev/null || echo false)" != "true" ]; then '
        'echo "UNKNOWN:container_not_running"; exit 0; fi; '
        f"docker exec {container_name} php -r '{php_probe}' || echo \"UNKNOWN:exec_failed\""
    )


def parse_container_imds_probe_output(status: str, stdout: str) -> bool | None:
    """Parse SSM command invocation status and stdout into blocked/leaked/unknown.

    Returns True when IMDSv2 is confirmed blocked, False when a token leaked,
    and None when the probe failed or was inconclusive.
    """
    if status != "Success":
        return None
    lines = [line.strip() for line in stdout.splitlines() if line.strip()]
    if any(line.startswith("UNKNOWN") for line in lines):
        return None
    if "LEAKED" in lines:
        return False
    if "BLOCKED" in lines:
        return True
    return None


class HttpxClient:
    """Production HttpClient backed by httpx."""

    def request(
        self,
        method: str,
        url: str,
        *,
        follow_redirects: bool = False,
        timeout: float = 5.0,
        headers: dict[str, str] | None = None,
    ) -> HttpResponse:
        try:
            with httpx.Client(follow_redirects=follow_redirects, timeout=timeout) as client:
                response = client.request(method, url, headers=headers)
        except httpx.HTTPError as exc:
            raise HttpRequestError(str(exc)) from exc

        return HttpResponse(
            status_code=response.status_code,
            headers={k.lower(): v for k, v in response.headers.items()},
            body_preview=response.text[:256],
        )


class SocketTlsInspector:
    """Production TlsInspector backed by stdlib ssl and socket."""

    def inspect_tls(self, host: str, port: int = 443, *, timeout: float = 5.0) -> TlsInfo:
        context = ssl.create_default_context()
        with (
            socket.create_connection((host, port), timeout=timeout) as raw_sock,
            context.wrap_socket(raw_sock, server_hostname=host) as tls_sock,
        ):
            protocol = tls_sock.version() or "unknown"
            cipher_tuple = tls_sock.cipher()
            cipher_name = cipher_tuple[0] if cipher_tuple is not None else "unknown"
            cert = tls_sock.getpeercert() or {}

        common_name: str | None = None
        subject_raw = cert.get("subject", ())
        if isinstance(subject_raw, tuple):
            for rdn in subject_raw:
                if isinstance(rdn, tuple):
                    for pair in rdn:
                        if (
                            isinstance(pair, tuple)
                            and len(pair) == 2
                            and pair[0] == "commonName"
                            and isinstance(pair[1], str)
                        ):
                            common_name = pair[1]

        sans: list[str] = []
        san_raw = cert.get("subjectAltName", ())
        if isinstance(san_raw, tuple):
            for entry in san_raw:
                if (
                    isinstance(entry, tuple)
                    and len(entry) == 2
                    and entry[0] == "DNS"
                    and isinstance(entry[1], str)
                ):
                    sans.append(entry[1])

        return TlsInfo(
            protocol_version=protocol,
            cipher_name=cipher_name,
            subject_common_name=common_name,
            san_dns_names=sans,
        )

    def is_tcp_reachable(self, host: str, port: int, *, timeout: float = 3.0) -> bool:
        try:
            with socket.create_connection((host, port), timeout=timeout):
                return True
        except OSError:
            return False


class DnspythonResolver:
    """Production DnsResolver backed by dnspython."""

    def __init__(self, *, lifetime: float = 5.0) -> None:
        self._resolver = dns.resolver.Resolver()
        self._resolver.lifetime = lifetime

    def resolve_a(self, hostname: str) -> list[str]:
        try:
            answer = self._resolver.resolve(hostname, "A")
        except dns.exception.DNSException:
            return []
        records: list[str] = []
        for rdata in answer:
            a_rec = cast(dns.rdtypes.IN.A.A, rdata)
            records.append(a_rec.address)
        return records

    def resolve_aaaa(self, hostname: str) -> list[str]:
        try:
            answer = self._resolver.resolve(hostname, "AAAA")
        except dns.exception.DNSException:
            return []
        records: list[str] = []
        for rdata in answer:
            aaaa_rec = cast(dns.rdtypes.IN.AAAA.AAAA, rdata)
            records.append(aaaa_rec.address)
        return records


class Boto3AwsInspector:
    """Production AwsInspector backed by typed boto3 regional/global clients."""

    def __init__(self, region: str) -> None:
        self._region = region
        self._rds = boto3.client("rds", region_name=region)
        self._asg = boto3.client("autoscaling", region_name=region)
        self._ec2 = boto3.client("ec2", region_name=region)
        self._ssm = boto3.client("ssm", region_name=region)
        self._cw = boto3.client("cloudwatch", region_name=region)
        self._elbv2 = boto3.client("elbv2", region_name=region)
        self._cf = boto3.client("cloudfront", region_name="us-east-1")
        self._secrets = boto3.client("secretsmanager", region_name=region)

    def describe_db_instance(self, db_id: str) -> RdsInstanceInfo:
        try:
            resp = self._rds.describe_db_instances(DBInstanceIdentifier=db_id)
        except (ClientError, BotoCoreError) as exc:
            raise AwsInspectionError(f"Failed to describe RDS instance {db_id}: {exc}") from exc

        instances = resp.get("DBInstances", [])
        if not instances:
            raise AwsInspectionError(f"RDS instance {db_id!r} not found")
        db = instances[0]
        endpoint = db.get("Endpoint", {})
        master_secret = db.get("MasterUserSecret", {})
        return RdsInstanceInfo(
            db_identifier=db.get("DBInstanceIdentifier", db_id),
            endpoint_address=endpoint.get("Address", ""),
            endpoint_port=endpoint.get("Port", 3306),
            publicly_accessible=bool(db.get("PubliclyAccessible", False)),
            multi_az=bool(db.get("MultiAZ", False)),
            storage_encrypted=bool(db.get("StorageEncrypted", False)),
            status=db.get("DBInstanceStatus", "unknown"),
            master_secret_arn=master_secret.get("SecretArn"),
        )

    def describe_asg(self, asg_name: str) -> AsgInfo:
        try:
            asg_resp = self._asg.describe_auto_scaling_groups(AutoScalingGroupNames=[asg_name])
        except (ClientError, BotoCoreError) as exc:
            raise AwsInspectionError(f"Failed to describe ASG {asg_name}: {exc}") from exc

        groups = asg_resp.get("AutoScalingGroups", [])
        if not groups:
            raise AwsInspectionError(f"Auto Scaling group {asg_name!r} not found")
        group = groups[0]

        lifecycle_by_id: dict[str, str] = {}
        instance_ids: list[str] = []
        for inst in group.get("Instances", []):
            iid = inst.get("InstanceId")
            if iid:
                instance_ids.append(iid)
                lifecycle_by_id[iid] = inst.get("LifecycleState", "Unknown")

        ec2_details: dict[str, Ec2InstanceInfo] = {}
        ssm_status_by_id: dict[str, str] = {}

        if instance_ids:
            try:
                ssm_resp = self._ssm.describe_instance_information(
                    Filters=[{"Key": "InstanceIds", "Values": instance_ids}]
                )
                for info in ssm_resp.get("InstanceInformationList", []):
                    ssm_id = info.get("InstanceId")
                    if ssm_id:
                        ssm_status_by_id[ssm_id] = info.get("PingStatus", "Unknown")
            except (ClientError, BotoCoreError):
                ssm_status_by_id = {}

            try:
                ec2_resp = self._ec2.describe_instances(InstanceIds=instance_ids)
            except (ClientError, BotoCoreError) as exc:
                raise AwsInspectionError(f"Failed to describe EC2 instances: {exc}") from exc

            for reservation in ec2_resp.get("Reservations", []):
                for ec2_inst in reservation.get("Instances", []):
                    iid = ec2_inst.get("InstanceId", "")
                    if not iid:
                        continue
                    meta = ec2_inst.get("MetadataOptions", {})
                    sg_ids = [
                        sg["GroupId"]
                        for sg in ec2_inst.get("SecurityGroups", [])
                        if "GroupId" in sg
                    ]
                    ec2_details[iid] = Ec2InstanceInfo(
                        instance_id=iid,
                        lifecycle_state=lifecycle_by_id.get(iid, "Unknown"),
                        key_name=ec2_inst.get("KeyName") or None,
                        public_ip_address=ec2_inst.get("PublicIpAddress") or None,
                        http_tokens=meta.get("HttpTokens", ""),
                        http_put_response_hop_limit=meta.get("HttpPutResponseHopLimit", 0),
                        security_group_ids=sg_ids,
                        ssm_ping_status=ssm_status_by_id.get(iid),
                    )

        return AsgInfo(
            asg_name=group.get("AutoScalingGroupName", asg_name),
            min_size=group.get("MinSize", 0),
            max_size=group.get("MaxSize", 0),
            desired_capacity=group.get("DesiredCapacity", 0),
            target_group_arns=list(group.get("TargetGroupARNs", [])),
            instances=list(ec2_details.values()),
        )

    def has_ssh_ingress(self, security_group_ids: list[str]) -> bool:
        if not security_group_ids:
            return False
        try:
            resp = self._ec2.describe_security_groups(GroupIds=security_group_ids)
        except (ClientError, BotoCoreError) as exc:
            raise AwsInspectionError(f"Failed to describe security groups: {exc}") from exc

        for sg in resp.get("SecurityGroups", []):
            for perm in sg.get("IpPermissions", []):
                proto = perm.get("IpProtocol", "")
                from_port = perm.get("FromPort")
                to_port = perm.get("ToPort")
                if proto == "-1":
                    return True
                if from_port is not None and to_port is not None and from_port <= 22 <= to_port:
                    return True
        return False

    def describe_scaling_alarms(self, asg_name: str) -> list[ScalingAlarmInfo]:
        try:
            resp = self._cw.describe_alarms()
        except (ClientError, BotoCoreError) as exc:
            raise AwsInspectionError(f"Failed to describe CloudWatch alarms: {exc}") from exc

        matched: list[ScalingAlarmInfo] = []
        for alarm in resp.get("MetricAlarms", []):
            dims = alarm.get("Dimensions", [])
            if any(
                d.get("Name") == "AutoScalingGroupName" and d.get("Value") == asg_name for d in dims
            ):
                matched.append(
                    ScalingAlarmInfo(
                        alarm_name=alarm.get("AlarmName", ""),
                        comparison_operator=alarm.get("ComparisonOperator", ""),
                        threshold=float(alarm.get("Threshold", 0.0)),
                        period=int(alarm.get("Period", 0)),
                        evaluation_periods=int(alarm.get("EvaluationPeriods", 0)),
                        state_value=alarm.get("StateValue", "UNKNOWN"),
                    )
                )
        return matched

    def describe_target_health(self, target_group_arns: list[str]) -> list[TargetHealthSummary]:
        if not target_group_arns:
            return []
        try:
            tgs_resp = self._elbv2.describe_target_groups(TargetGroupArns=target_group_arns)
        except (ClientError, BotoCoreError) as exc:
            raise AwsInspectionError(f"Failed to describe target groups: {exc}") from exc

        path_by_arn: dict[str, str] = {
            tg["TargetGroupArn"]: tg.get("HealthCheckPath", "")
            for tg in tgs_resp.get("TargetGroups", [])
            if "TargetGroupArn" in tg
        }

        summaries: list[TargetHealthSummary] = []
        for arn in target_group_arns:
            try:
                health_resp = self._elbv2.describe_target_health(TargetGroupArn=arn)
            except (ClientError, BotoCoreError) as exc:
                raise AwsInspectionError(f"Failed to describe target health for {arn}: {exc}") from exc

            healthy = 0
            unhealthy = 0
            for desc in health_resp.get("TargetHealthDescriptions", []):
                state = desc.get("TargetHealth", {}).get("State", "")
                if state == "healthy":
                    healthy += 1
                else:
                    unhealthy += 1
            summaries.append(
                TargetHealthSummary(
                    target_group_arn=arn,
                    health_check_path=path_by_arn.get(arn, ""),
                    healthy_count=healthy,
                    unhealthy_count=unhealthy,
                )
            )
        return summaries

    def describe_distribution(self, distribution_id: str) -> CloudFrontDistributionInfo:
        try:
            resp = self._cf.get_distribution(Id=distribution_id)
        except (ClientError, BotoCoreError) as exc:
            raise AwsInspectionError(
                f"Failed to describe CloudFront distribution {distribution_id}: {exc}"
            ) from exc

        dist = resp["Distribution"]
        dist_cfg = dist["DistributionConfig"]
        behaviors = dist_cfg.get("CacheBehaviors", {}).get("Items", [])
        patterns = [b["PathPattern"] for b in behaviors if "PathPattern" in b]
        return CloudFrontDistributionInfo(
            distribution_id=dist["Id"],
            domain_name=dist["DomainName"],
            status=dist["Status"],
            enabled=bool(dist_cfg["Enabled"]),
            ordered_path_patterns=patterns,
        )

    def probe_container_imds_blocked(self, instance_id: str) -> bool | None:
        command = build_container_imds_probe_command("wordpress")
        try:
            sent = self._ssm.send_command(
                InstanceIds=[instance_id],
                DocumentName="AWS-RunShellScript",
                Parameters={"commands": [command]},
                TimeoutSeconds=30,
            )
            command_id = sent.get("Command", {}).get("CommandId", "")
            if not command_id:
                return None
            for _ in range(10):
                time.sleep(1.0)
                inv = self._ssm.get_command_invocation(
                    CommandId=command_id, InstanceId=instance_id
                )
                status = inv.get("Status", "")
                if status in ("Success", "Failed", "Cancelled", "TimedOut"):
                    stdout = inv.get("StandardOutputContent", "")
                    return parse_container_imds_probe_output(status, stdout)
        except (ClientError, BotoCoreError):
            return None
        return None

    def trigger_secret_rotation(self, secret_arn: str) -> str:
        try:
            resp = self._secrets.rotate_secret(SecretId=secret_arn)
        except (ClientError, BotoCoreError) as exc:
            raise AwsInspectionError(f"Failed to rotate secret {secret_arn}: {exc}") from exc
        return resp.get("VersionId", "unknown")

    def secret_version_is_current(self, secret_arn: str, version_id: str) -> bool:
        try:
            resp = self._secrets.describe_secret(SecretId=secret_arn)
        except (ClientError, BotoCoreError) as exc:
            raise AwsInspectionError(f"Failed to describe secret {secret_arn}: {exc}") from exc
        stages: list[str] = resp.get("VersionIdsToStages", {}).get(version_id, [])
        return "AWSCURRENT" in stages

    def reboot_db_with_failover(self, db_id: str) -> str:
        try:
            resp = self._rds.reboot_db_instance(DBInstanceIdentifier=db_id, ForceFailover=True)
        except (ClientError, BotoCoreError) as exc:
            raise AwsInspectionError(
                f"Failed to trigger Multi-AZ failover reboot for {db_id}: {exc}"
            ) from exc
        return resp.get("DBInstance", {}).get("DBInstanceStatus", "rebooting")


def build_smoke_dependencies(config: SmokeConfig) -> SmokeDependencies:
    """Create production network and AWS inspector implementations."""
    return SmokeDependencies(
        http=HttpxClient(),
        tls=SocketTlsInspector(),
        dns=DnspythonResolver(lifetime=config.timeout_seconds),
        aws=Boto3AwsInspector(region=config.region),
    )


def _check_x1_http_redirect(config: SmokeConfig, deps: SmokeDependencies) -> CheckResult:
    title = "HTTP is redirected to HTTPS (301)"
    url = f"http://{config.domain}/"
    expected_location = f"https://{config.domain}/"
    try:
        resp = deps.http.request("HEAD", url, follow_redirects=False, timeout=config.timeout_seconds)
    except HttpRequestError as exc:
        return CheckResult(
            check_id="X1",
            title=title,
            status=CheckStatus.FAIL,
            message=f"HTTP probe to {url} failed: {exc}",
        )

    location = resp.headers.get("location", "")
    a_records = deps.dns.resolve_a(config.domain)
    aaaa_records = deps.dns.resolve_aaaa(config.domain)
    if resp.status_code == 301 and location == expected_location and (a_records or aaaa_records):
        return CheckResult(
            check_id="X1",
            title=title,
            status=CheckStatus.PASS,
            message=f"HTTP 301 -> {location} (A={len(a_records)}, AAAA={len(aaaa_records)})",
            details={"status_code": resp.status_code, "location": location},
        )
    return CheckResult(
        check_id="X1",
        title=title,
        status=CheckStatus.FAIL,
        message=(
            f"Expected 301 to {expected_location} with valid DNS, "
            f"got status={resp.status_code}, location={location!r}, A={a_records}, AAAA={aaaa_records}"
        ),
    )


def _check_x2_www_redirect(config: SmokeConfig, deps: SmokeDependencies) -> CheckResult:
    title = "www is redirected to apex preserving path and query"
    url = f"https://www.{config.domain}/news?page=2"
    expected_location = f"https://{config.domain}/news?page=2"
    try:
        resp = deps.http.request("HEAD", url, follow_redirects=False, timeout=config.timeout_seconds)
    except HttpRequestError as exc:
        return CheckResult(
            check_id="X2",
            title=title,
            status=CheckStatus.FAIL,
            message=f"HTTPS probe to {url} failed: {exc}",
        )

    location = resp.headers.get("location", "")
    if resp.status_code == 301 and location == expected_location:
        return CheckResult(
            check_id="X2",
            title=title,
            status=CheckStatus.PASS,
            message=f"301 -> {location}",
            details={"status_code": resp.status_code, "location": location},
        )
    return CheckResult(
        check_id="X2",
        title=title,
        status=CheckStatus.FAIL,
        message=f"Expected 301 to {expected_location}, got status={resp.status_code}, location={location!r}",
    )


def _check_x3_alb_cloaking(config: SmokeConfig, deps: SmokeDependencies) -> CheckResult:
    title = "ALB cannot be reached directly from the internet or without X-Origin-Verify"
    target_host = config.alb_dns or f"origin.{config.domain}"
    url = f"https://{target_host}/"
    try:
        resp = deps.http.request("HEAD", url, follow_redirects=False, timeout=config.timeout_seconds)
    except HttpRequestError as exc:
        return CheckResult(
            check_id="X3",
            title=title,
            status=CheckStatus.PASS,
            message=f"Direct request to {target_host} blocked/timed out at network layer: {exc}",
            details={"target": target_host},
        )

    if resp.status_code == 403:
        return CheckResult(
            check_id="X3",
            title=title,
            status=CheckStatus.PASS,
            message=f"Direct request to {target_host} without X-Origin-Verify rejected with HTTP 403",
            details={"target": target_host, "status_code": 403},
        )

    return CheckResult(
        check_id="X3",
        title=title,
        status=CheckStatus.FAIL,
        message=f"Origin cloaking breached: {url} answered with HTTP {resp.status_code}",
        details={"target": target_host, "status_code": resp.status_code},
    )


def _check_x4_rds_private(config: SmokeConfig, deps: SmokeDependencies) -> CheckResult:
    title = "RDS resolves to private IP only and is unreachable from the internet"
    if not config.db_id:
        return CheckResult(
            check_id="X4",
            title=title,
            status=CheckStatus.SKIP,
            message="--db-id not provided; skipping RDS reachability check",
        )

    try:
        db = deps.aws.describe_db_instance(config.db_id)
    except AwsInspectionError as exc:
        return CheckResult(
            check_id="X4",
            title=title,
            status=CheckStatus.FAIL,
            message=str(exc),
        )

    errors: list[str] = []
    if db.publicly_accessible:
        errors.append("RDS publicly_accessible is True")

    ips = deps.dns.resolve_a(db.endpoint_address)
    if not ips:
        errors.append(f"No A records resolved for {db.endpoint_address}")
    else:
        for ip_str in ips:
            if not ipaddress.ip_address(ip_str).is_private:
                errors.append(f"RDS endpoint resolved to non-private IP {ip_str}")

    if deps.tls.is_tcp_reachable(
        db.endpoint_address, db.endpoint_port, timeout=config.timeout_seconds
    ):
        errors.append(f"TCP connection to {db.endpoint_address}:{db.endpoint_port} succeeded")

    if errors:
        return CheckResult(
            check_id="X4",
            title=title,
            status=CheckStatus.FAIL,
            message="; ".join(errors),
            details={"endpoint": db.endpoint_address, "resolved_ips": ips},
        )

    return CheckResult(
        check_id="X4",
        title=title,
        status=CheckStatus.PASS,
        message=f"RDS {db.endpoint_address} resolves privately ({ips}) and refuses external TCP",
        details={"endpoint": db.endpoint_address, "resolved_ips": ips},
    )


def _check_x5_no_ssh_ssm_online(config: SmokeConfig, deps: SmokeDependencies) -> CheckResult:
    title = "No SSH key/port 22; AWS Systems Manager Session Manager is online"
    if not config.asg_name:
        return CheckResult(
            check_id="X5",
            title=title,
            status=CheckStatus.SKIP,
            message="--asg-name not provided; skipping SSH/SSM verification",
        )

    try:
        asg = deps.aws.describe_asg(config.asg_name)
        in_service = [i for i in asg.instances if i.lifecycle_state == "InService"]
        if not in_service:
            return CheckResult(
                check_id="X5",
                title=title,
                status=CheckStatus.FAIL,
                message=f"ASG {config.asg_name} has zero InService instances",
            )
        sg_ids = sorted({sg for inst in in_service for sg in inst.security_group_ids})
        ssh_open = deps.aws.has_ssh_ingress(sg_ids)
    except AwsInspectionError as exc:
        return CheckResult(check_id="X5", title=title, status=CheckStatus.FAIL, message=str(exc))

    errors: list[str] = []
    if ssh_open:
        errors.append(f"Security groups {sg_ids} permit port 22 (SSH) ingress")
    for inst in in_service:
        if inst.key_name:
            errors.append(f"Instance {inst.instance_id} has SSH key pair {inst.key_name!r}")
        if inst.public_ip_address:
            errors.append(f"Instance {inst.instance_id} has public IP {inst.public_ip_address}")
        if inst.ssm_ping_status != "Online":
            errors.append(
                f"Instance {inst.instance_id} SSM PingStatus is {inst.ssm_ping_status!r} (expected 'Online')"
            )

    if errors:
        return CheckResult(
            check_id="X5",
            title=title,
            status=CheckStatus.FAIL,
            message="; ".join(errors),
            details={"errors": errors},
        )

    return CheckResult(
        check_id="X5",
        title=title,
        status=CheckStatus.PASS,
        message=f"All {len(in_service)} ASG instances have no SSH/public IP and are SSM Online",
    )


def _check_x6_scale_up(config: SmokeConfig, deps: SmokeDependencies) -> CheckResult:
    title = "Scale-out alarm (CPU > 80% for 30 min) and max size are set"
    if not config.asg_name:
        return CheckResult(
            check_id="X6",
            title=title,
            status=CheckStatus.SKIP,
            message="--asg-name not provided; skipping scale-out verification",
        )

    try:
        asg = deps.aws.describe_asg(config.asg_name)
        alarms = deps.aws.describe_scaling_alarms(config.asg_name)
    except AwsInspectionError as exc:
        return CheckResult(check_id="X6", title=title, status=CheckStatus.FAIL, message=str(exc))

    high_alarms = [
        a
        for a in alarms
        if a.comparison_operator == "GreaterThanThreshold"
        and a.threshold == 80.0
        and a.period == 300
        and a.evaluation_periods == 6
    ]
    if asg.max_size < 4 or not high_alarms:
        return CheckResult(
            check_id="X6",
            title=title,
            status=CheckStatus.FAIL,
            message=(
                f"Scale-out invariant failed: max_size={asg.max_size} (expected >=4), "
                f"matching 80%/30m alarms={len(high_alarms)}"
            ),
        )

    return CheckResult(
        check_id="X6",
        title=title,
        status=CheckStatus.PASS,
        message=(
            f"Scale-out alarm {high_alarms[0].alarm_name!r} is set and ASG max_size={asg.max_size} "
            "(settings only; the 30-minute load test is manual)"
        ),
    )


def _check_x7_scale_down(config: SmokeConfig, deps: SmokeDependencies) -> CheckResult:
    title = "Scale-in alarm (CPU < 40% for 30 min) and min size are set"
    if not config.asg_name:
        return CheckResult(
            check_id="X7",
            title=title,
            status=CheckStatus.SKIP,
            message="--asg-name not provided; skipping scale-in verification",
        )

    try:
        asg = deps.aws.describe_asg(config.asg_name)
        alarms = deps.aws.describe_scaling_alarms(config.asg_name)
    except AwsInspectionError as exc:
        return CheckResult(check_id="X7", title=title, status=CheckStatus.FAIL, message=str(exc))

    low_alarms = [
        a
        for a in alarms
        if a.comparison_operator == "LessThanThreshold"
        and a.threshold == 40.0
        and a.period == 300
        and a.evaluation_periods == 6
    ]
    if asg.min_size < 1 or asg.min_size >= asg.max_size or not low_alarms:
        return CheckResult(
            check_id="X7",
            title=title,
            status=CheckStatus.FAIL,
            message=(
                f"Scale-in invariant failed: min_size={asg.min_size}, max_size={asg.max_size}, "
                f"matching 40%/30m alarms={len(low_alarms)}"
            ),
        )

    return CheckResult(
        check_id="X7",
        title=title,
        status=CheckStatus.PASS,
        message=(
            f"Scale-in alarm {low_alarms[0].alarm_name!r} is set and ASG min_size={asg.min_size} "
            "(settings only; the 30-minute load test is manual)"
        ),
    )


def _check_x8_static_caching(config: SmokeConfig, deps: SmokeDependencies) -> CheckResult:
    title = "Static files are cached by CloudFront and vary by ?ver="
    url_v1 = f"https://{config.domain}{config.static_asset_path}?ver=smoke-v1"
    url_v2 = f"https://{config.domain}{config.static_asset_path}?ver=smoke-v2"

    try:
        first = deps.http.request("GET", url_v1, follow_redirects=False, timeout=config.timeout_seconds)
        second = deps.http.request("GET", url_v1, follow_redirects=False, timeout=config.timeout_seconds)
        bust = deps.http.request("GET", url_v2, follow_redirects=False, timeout=config.timeout_seconds)
    except HttpRequestError as exc:
        return CheckResult(
            check_id="X8",
            title=title,
            status=CheckStatus.FAIL,
            message=f"Static asset request failed: {exc}",
        )

    errors: list[str] = []
    if first.status_code != 200 or second.status_code != 200 or bust.status_code != 200:
        errors.append(
            f"Expected HTTP 200 on static asset fetches, got {first.status_code}/{second.status_code}/{bust.status_code}"
        )
    second_cache = second.headers.get("x-cache", "")
    bust_cache = bust.headers.get("x-cache", "")
    if "hit from cloudfront" not in second_cache.lower():
        errors.append(f"Second request expected Hit from cloudfront, got x-cache={second_cache!r}")
    if "miss from cloudfront" not in bust_cache.lower():
        errors.append(f"Changed ?ver= expected Miss from cloudfront, got x-cache={bust_cache!r}")

    if config.distribution_id:
        try:
            dist = deps.aws.describe_distribution(config.distribution_id)
            if not dist.enabled:
                errors.append(f"CloudFront distribution {config.distribution_id} is disabled")
            for required_pattern in ("/wp-content/*", "/wp-includes/*"):
                if required_pattern not in dist.ordered_path_patterns:
                    errors.append(f"Distribution missing ordered cache behavior {required_pattern}")
        except AwsInspectionError as exc:
            errors.append(str(exc))

    if errors:
        return CheckResult(
            check_id="X8",
            title=title,
            status=CheckStatus.FAIL,
            message="; ".join(errors),
            details={"second_x_cache": second_cache, "bust_x_cache": bust_cache},
        )

    return CheckResult(
        check_id="X8",
        title=title,
        status=CheckStatus.PASS,
        message=f"Static caching verified (repeat={second_cache!r}, new ?ver={bust_cache!r})",
    )


def _check_x9_security_headers(config: SmokeConfig, deps: SmokeDependencies) -> CheckResult:
    title = "Security response headers and modern TLS are present on HTTPS apex"
    url = f"https://{config.domain}/"
    try:
        resp = deps.http.request("HEAD", url, follow_redirects=False, timeout=config.timeout_seconds)
        tls = deps.tls.inspect_tls(config.domain, 443, timeout=config.timeout_seconds)
    except (HttpRequestError, OSError, ssl.SSLError) as exc:
        return CheckResult(
            check_id="X9",
            title=title,
            status=CheckStatus.FAIL,
            message=f"HTTPS/TLS inspection of {url} failed: {exc}",
        )

    errors: list[str] = []
    hsts = resp.headers.get("strict-transport-security", "")
    if "max-age=" not in hsts.lower():
        errors.append("Missing or invalid strict-transport-security header")
    if resp.headers.get("x-content-type-options", "").lower() != "nosniff":
        errors.append("Missing or invalid x-content-type-options header (expected nosniff)")
    xfo = resp.headers.get("x-frame-options", "").upper()
    if xfo not in ("SAMEORIGIN", "DENY"):
        errors.append(f"Missing or invalid x-frame-options header (got {xfo!r})")
    if not resp.headers.get("referrer-policy", ""):
        errors.append("Missing referrer-policy header")
    if tls.protocol_version not in ("TLSv1.2", "TLSv1.3"):
        errors.append(f"Weak TLS protocol negotiated: {tls.protocol_version}")

    if errors:
        return CheckResult(
            check_id="X9",
            title=title,
            status=CheckStatus.FAIL,
            message="; ".join(errors),
            details={"tls_protocol": tls.protocol_version, "errors": errors},
        )

    return CheckResult(
        check_id="X9",
        title=title,
        status=CheckStatus.PASS,
        message=f"All 4 security headers present over {tls.protocol_version} ({tls.cipher_name})",
    )


def _check_x10_imds_container_isolation(config: SmokeConfig, deps: SmokeDependencies) -> CheckResult:
    title = "WordPress container cannot obtain IMDSv2 credentials (hop limit 1)"
    if not config.asg_name:
        return CheckResult(
            check_id="X10",
            title=title,
            status=CheckStatus.SKIP,
            message="--asg-name not provided; skipping IMDSv2 isolation check",
        )

    try:
        asg = deps.aws.describe_asg(config.asg_name)
    except AwsInspectionError as exc:
        return CheckResult(check_id="X10", title=title, status=CheckStatus.FAIL, message=str(exc))

    in_service = [i for i in asg.instances if i.lifecycle_state == "InService"]
    if not in_service:
        return CheckResult(
            check_id="X10",
            title=title,
            status=CheckStatus.FAIL,
            message=f"ASG {config.asg_name} has zero InService instances",
        )

    errors: list[str] = []
    inconclusive: list[str] = []
    probed = 0
    for inst in in_service:
        if inst.http_tokens != "required":
            errors.append(f"{inst.instance_id} http_tokens={inst.http_tokens!r} (expected 'required')")
        if inst.http_put_response_hop_limit != 1:
            errors.append(
                f"{inst.instance_id} http_put_response_hop_limit={inst.http_put_response_hop_limit} (expected 1)"
            )
        probe_result = deps.aws.probe_container_imds_blocked(inst.instance_id)
        if probe_result is False:
            errors.append(f"Container on {inst.instance_id} successfully retrieved an IMDSv2 token")
        elif probe_result is None:
            inconclusive.append(inst.instance_id)
        else:
            probed += 1

    if inconclusive:
        errors.append(
            "Container IMDS probe inconclusive (SSM command or docker exec failed) on "
            + ", ".join(inconclusive)
        )

    if errors:
        return CheckResult(
            check_id="X10",
            title=title,
            status=CheckStatus.FAIL,
            message="; ".join(errors),
            details={"errors": errors, "inconclusive": inconclusive},
        )

    return CheckResult(
        check_id="X10",
        title=title,
        status=CheckStatus.PASS,
        message=(
            f"All {len(in_service)} instances enforce IMDSv2 hop limit 1 "
            f"and the container probe was blocked on all {probed}"
        ),
    )


def _check_x11_password_rotation(config: SmokeConfig, deps: SmokeDependencies) -> CheckResult:
    title = "Site serves pages after the RDS master password rotation finishes"
    if not config.include_disruptive:
        return CheckResult(
            check_id="X11",
            title=title,
            status=CheckStatus.SKIP,
            message="Disruptive check (forces Secrets Manager rotation); re-run with --include-disruptive",
        )

    secret_arn = config.db_secret_arn
    if not secret_arn and config.db_id:
        try:
            secret_arn = deps.aws.describe_db_instance(config.db_id).master_secret_arn
        except AwsInspectionError as exc:
            return CheckResult(check_id="X11", title=title, status=CheckStatus.FAIL, message=str(exc))

    if not secret_arn:
        return CheckResult(
            check_id="X11",
            title=title,
            status=CheckStatus.SKIP,
            message="--db-secret-arn (or --db-id) not provided; skipping secret rotation test",
        )

    try:
        version_id = deps.aws.trigger_secret_rotation(secret_arn)
    except AwsInspectionError as exc:
        return CheckResult(check_id="X11", title=title, status=CheckStatus.FAIL, message=str(exc))

    rotation_polls = 0
    rotation_finished = False
    while not rotation_finished and rotation_polls < config.rotation_poll_attempts:
        rotation_polls += 1
        deps.sleep(config.rotation_poll_interval_seconds)
        try:
            rotation_finished = deps.aws.secret_version_is_current(secret_arn, version_id)
        except AwsInspectionError as exc:
            return CheckResult(
                check_id="X11",
                title=title,
                status=CheckStatus.FAIL,
                message=str(exc),
                details={"version_id": version_id, "rotation_polls": rotation_polls},
            )

    if not rotation_finished:
        return CheckResult(
            check_id="X11",
            title=title,
            status=CheckStatus.FAIL,
            message=(
                f"Rotation {version_id} did not finish (new version not AWSCURRENT) "
                f"within {config.rotation_poll_attempts} polls; the site was not tested"
            ),
            details={"version_id": version_id, "rotation_polls": rotation_polls},
        )

    transient_failures = 0
    last_error = "no response observed"
    url = f"https://{config.domain}/"

    for attempt in range(1, config.rotation_poll_attempts + 1):
        deps.sleep(config.rotation_poll_interval_seconds)
        try:
            resp = deps.http.request(
                "GET",
                url,
                follow_redirects=False,
                timeout=config.timeout_seconds,
            )
        except HttpRequestError as exc:
            transient_failures += 1
            last_error = str(exc)
            continue

        if resp.status_code == 200:
            return CheckResult(
                check_id="X11",
                title=title,
                status=CheckStatus.PASS,
                message=(
                    f"Rotation {version_id} finished after {rotation_polls} poll(s); site returned HTTP 200 "
                    f"on poll {attempt}/{config.rotation_poll_attempts}"
                ),
                details={
                    "version_id": version_id,
                    "rotation_polls": rotation_polls,
                    "attempts": attempt,
                    "transient_failures": transient_failures,
                },
            )
        transient_failures += 1
        last_error = f"HTTP {resp.status_code}"

    return CheckResult(
        check_id="X11",
        title=title,
        status=CheckStatus.FAIL,
        message=(
            f"Site did not recover to HTTP 200 within {config.rotation_poll_attempts} polls "
            f"after rotation {version_id} (last error: {last_error})"
        ),
        details={
            "version_id": version_id,
            "rotation_polls": rotation_polls,
            "attempts": config.rotation_poll_attempts,
            "transient_failures": transient_failures,
        },
    )


def _check_x12_installer_blocked(config: SmokeConfig, deps: SmokeDependencies) -> CheckResult:
    title = "WordPress installer (/wp-admin/install.php) is refused through CloudFront (403)"
    paths = ("/wp-admin/install.php", "/wp-admin/%69nstall.php")
    errors: list[str] = []

    for path in paths:
        url = f"https://{config.domain}{path}"
        try:
            resp = deps.http.request("HEAD", url, follow_redirects=False, timeout=config.timeout_seconds)
        except HttpRequestError as exc:
            errors.append(f"Probe to {path} failed: {exc}")
            continue
        if resp.status_code != 403:
            errors.append(f"{path} returned HTTP {resp.status_code} (expected 403)")

    if errors:
        return CheckResult(
            check_id="X12",
            title=title,
            status=CheckStatus.FAIL,
            message="; ".join(errors),
            details={"errors": errors},
        )

    return CheckResult(
        check_id="X12",
        title=title,
        status=CheckStatus.PASS,
        message="Both direct and URL-encoded /wp-admin/install.php probes returned HTTP 403",
    )


def _check_x13_redirects_stay_on_site(config: SmokeConfig, deps: SmokeDependencies) -> CheckResult:
    title = "Trailing-slash redirects stay on https://<domain> and never leak origin.<domain>"
    probe_path = config.redirect_probe_path.rstrip("/") or "/hello-world"
    url = f"https://{config.domain}{probe_path}"
    expected_location = f"https://{config.domain}{probe_path}/"
    origin_host = f"origin.{config.domain}"

    try:
        resp = deps.http.request("HEAD", url, follow_redirects=False, timeout=config.timeout_seconds)
    except HttpRequestError as exc:
        return CheckResult(
            check_id="X13",
            title=title,
            status=CheckStatus.FAIL,
            message=f"Redirect probe to {url} failed: {exc}",
        )

    location = resp.headers.get("location", "")
    if origin_host in location.lower():
        return CheckResult(
            check_id="X13",
            title=title,
            status=CheckStatus.FAIL,
            message=(
                f"Redirect leaked internal origin hostname {origin_host!r}: "
                f"status={resp.status_code}, location={location!r}"
            ),
            details={"status_code": resp.status_code, "location": location},
        )
    if location.lower().startswith("http://"):
        return CheckResult(
            check_id="X13",
            title=title,
            status=CheckStatus.FAIL,
            message=(
                f"Redirect downgraded scheme to plain HTTP: "
                f"status={resp.status_code}, location={location!r}"
            ),
            details={"status_code": resp.status_code, "location": location},
        )
    if resp.status_code == 301 and location == expected_location:
        return CheckResult(
            check_id="X13",
            title=title,
            status=CheckStatus.PASS,
            message=f"301 -> {location} (viewer Host preserved)",
            details={"location": location},
        )

    return CheckResult(
        check_id="X13",
        title=title,
        status=CheckStatus.FAIL,
        message=(
            f"Expected 301 to {expected_location}, got status={resp.status_code}, "
            f"location={location!r}"
        ),
        details={"status_code": resp.status_code, "location": location},
    )


def _check_x14_health_check_skips_db(config: SmokeConfig, deps: SmokeDependencies) -> CheckResult:
    title = "ALB /license.txt health check stays healthy during RDS Multi-AZ failover"
    if not config.include_disruptive:
        return CheckResult(
            check_id="X14",
            title=title,
            status=CheckStatus.SKIP,
            message="Disruptive check (triggers RDS Multi-AZ failover reboot); re-run with --include-disruptive",
        )
    if not config.db_id or not config.asg_name:
        return CheckResult(
            check_id="X14",
            title=title,
            status=CheckStatus.SKIP,
            message="--db-id and --asg-name are required for failover health-check verification",
        )

    try:
        initial_asg = deps.aws.describe_asg(config.asg_name)
        initial_in_service = {
            inst.instance_id
            for inst in initial_asg.instances
            if inst.lifecycle_state == "InService"
        }
        reboot_status = deps.aws.reboot_db_with_failover(config.db_id)
    except AwsInspectionError as exc:
        return CheckResult(check_id="X14", title=title, status=CheckStatus.FAIL, message=str(exc))

    for poll_idx in range(1, config.failover_poll_attempts + 1):
        deps.sleep(config.failover_poll_interval_seconds)
        try:
            asg = deps.aws.describe_asg(config.asg_name)
            health_summaries = deps.aws.describe_target_health(asg.target_group_arns)
        except AwsInspectionError as exc:
            return CheckResult(
                check_id="X14",
                title=title,
                status=CheckStatus.FAIL,
                message=f"Poll {poll_idx}/{config.failover_poll_attempts} failed: {exc}",
            )

        if not health_summaries:
            return CheckResult(
                check_id="X14",
                title=title,
                status=CheckStatus.FAIL,
                message=f"No ALB target groups attached to ASG {config.asg_name}",
            )

        errors: list[str] = []
        current_in_service = {
            inst.instance_id for inst in asg.instances if inst.lifecycle_state == "InService"
        }
        missing_instances = sorted(initial_in_service - current_in_service)
        if missing_instances:
            errors.append(
                f"Poll {poll_idx}: ASG instances replaced or removed during failover: {missing_instances}"
            )

        for summary in health_summaries:
            if summary.health_check_path != "/license.txt":
                errors.append(
                    f"Poll {poll_idx}: Target group {summary.target_group_arn} uses "
                    f"{summary.health_check_path!r} (expected '/license.txt')"
                )
            if summary.healthy_count < 1 or summary.unhealthy_count > 0:
                errors.append(
                    f"Poll {poll_idx}: Target group {summary.target_group_arn} "
                    f"healthy={summary.healthy_count}, unhealthy={summary.unhealthy_count}"
                )

        if errors:
            return CheckResult(
                check_id="X14",
                title=title,
                status=CheckStatus.FAIL,
                message="; ".join(errors),
                details={
                    "reboot_status": reboot_status,
                    "failed_poll": poll_idx,
                    "errors": errors,
                },
            )

    return CheckResult(
        check_id="X14",
        title=title,
        status=CheckStatus.PASS,
        message=(
            f"Triggered RDS Multi-AZ failover ({reboot_status}); all targets remained healthy on "
            f"/license.txt across {config.failover_poll_attempts} poll intervals with zero instance replacements"
        ),
        details={
            "reboot_status": reboot_status,
            "polls_verified": config.failover_poll_attempts,
        },
    )


def run_smoke_suite(config: SmokeConfig, deps: SmokeDependencies) -> VerificationReport:
    """Execute all 14 post-deployment smoke checks (X1-X14) in order."""
    checks: list[CheckResult] = [
        _check_x1_http_redirect(config, deps),
        _check_x2_www_redirect(config, deps),
        _check_x3_alb_cloaking(config, deps),
        _check_x4_rds_private(config, deps),
        _check_x5_no_ssh_ssm_online(config, deps),
        _check_x6_scale_up(config, deps),
        _check_x7_scale_down(config, deps),
        _check_x8_static_caching(config, deps),
        _check_x9_security_headers(config, deps),
        _check_x10_imds_container_isolation(config, deps),
        _check_x11_password_rotation(config, deps),
        _check_x12_installer_blocked(config, deps),
        _check_x13_redirects_stay_on_site(config, deps),
        _check_x14_health_check_skips_db(config, deps),
    ]
    return VerificationReport(suite="smoke", checks=checks)
