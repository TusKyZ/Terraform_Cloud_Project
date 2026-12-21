"""Strict Pydantic v2 data contracts for cloud-verify."""

from __future__ import annotations

from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_serializer

type DetailValue = str | int | float | bool | list[str] | None


class CheckStatus(StrEnum):
    """Outcome of a single verification check."""

    PASS = "PASS"
    FAIL = "FAIL"
    SKIP = "SKIP"


class ProfileName(StrEnum):
    """Supported deployment environment profiles."""

    DEMO = "demo"
    PROD = "prod"


class CheckResult(BaseModel):
    """Immutable result record for an individual verification check."""

    model_config = ConfigDict(strict=True, frozen=True, extra="forbid")

    check_id: str = Field(min_length=1)
    title: str = Field(min_length=1)
    status: CheckStatus
    message: str = Field(min_length=1)
    details: dict[str, DetailValue] = Field(default_factory=dict)


class VerificationReport(BaseModel):
    """Aggregated verification report across a suite of checks."""

    model_config = ConfigDict(strict=True, frozen=True, extra="forbid")

    suite: str = Field(min_length=1)
    checks: list[CheckResult]

    @property
    def passed(self) -> int:
        """Number of passing checks."""
        return sum(1 for c in self.checks if c.status == CheckStatus.PASS)

    @property
    def failed(self) -> int:
        """Number of failing checks."""
        return sum(1 for c in self.checks if c.status == CheckStatus.FAIL)

    @property
    def skipped(self) -> int:
        """Number of skipped checks."""
        return sum(1 for c in self.checks if c.status == CheckStatus.SKIP)

    @property
    def ok(self) -> bool:
        """True when zero checks failed."""
        return self.failed == 0

    @property
    def exit_code(self) -> int:
        """Process exit code (0 on success, 1 when any check fails)."""
        return 0 if self.ok else 1

    @model_serializer(mode="plain")
    def _serialize_report(self) -> dict[str, object]:
        return {
            "suite": self.suite,
            "ok": self.ok,
            "passed": self.passed,
            "failed": self.failed,
            "skipped": self.skipped,
            "checks": [check.model_dump(mode="json") for check in self.checks],
        }


class EnvironmentTfvars(BaseModel):
    """Strict schema matching all root input variables in variables.tf."""

    model_config = ConfigDict(strict=True, frozen=True, extra="forbid")

    alb_deletion_protection: bool
    app_subnet_cidrs: list[str] = Field(min_length=1)
    aws_region: str = Field(min_length=1)
    azs: list[str] = Field(min_length=1)
    db_deletion_protection: bool
    db_skip_final_snapshot: bool
    db_subnet_cidrs: list[str] = Field(min_length=1)
    domain_name: str = Field(min_length=1)
    environment: str = Field(min_length=1)
    owner: str = Field(min_length=1)
    project: str = Field(min_length=1)
    public_subnet_cidrs: list[str] = Field(min_length=1)
    vpc_cidr: str = Field(min_length=1)
    wordpress_image: str = Field(min_length=1)


class SmokeConfig(BaseModel):
    """Configuration for live post-deployment smoke tests (X1-X14)."""

    model_config = ConfigDict(strict=True, frozen=True, extra="forbid")

    domain: str = Field(min_length=1)
    region: str = Field(min_length=1)
    alb_dns: str | None = None
    distribution_id: str | None = None
    asg_name: str | None = None
    db_id: str | None = None
    db_secret_arn: str | None = None
    include_disruptive: bool = False
    timeout_seconds: float = Field(default=5.0, gt=0.0)
    static_asset_path: str = "/wp-includes/css/dist/block-library/style.min.css"
    redirect_probe_path: str = "/hello-world"
    rotation_poll_attempts: int = Field(default=12, ge=1)
    rotation_poll_interval_seconds: float = Field(default=10.0, ge=0.0)
    failover_poll_attempts: int = Field(default=6, ge=1)
    failover_poll_interval_seconds: float = Field(default=15.0, ge=0.0)

    @field_validator("domain")
    @classmethod
    def _validate_domain(cls, value: str) -> str:
        cleaned = value.strip().rstrip(".")
        if "://" in cleaned or "/" in cleaned or "." not in cleaned:
            msg = f"domain must be a bare DNS hostname without scheme or path, got {value!r}"
            raise ValueError(msg)
        return cleaned

    @field_validator("static_asset_path", "redirect_probe_path")
    @classmethod
    def _validate_leading_slash(cls, value: str) -> str:
        if not value.startswith("/"):
            msg = f"path must start with '/', got {value!r}"
            raise ValueError(msg)
        return value


class TerraformPlanResource(BaseModel):
    """A single managed or data resource entry inside terraform show -json."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    address: str = Field(min_length=1)
    mode: Literal["managed", "data"]
    type: str = Field(min_length=1)
    name: str = Field(min_length=1)
    provider_name: str = ""
    values: dict[str, object] = Field(default_factory=dict)


class TerraformPlanModule(BaseModel):
    """Recursive module node inside planned_values or prior_state."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    address: str = ""
    resources: list[TerraformPlanResource] = Field(default_factory=list)
    child_modules: list[TerraformPlanModule] = Field(default_factory=list)

    def iter_resources(self) -> list[TerraformPlanResource]:
        """Flatten all resources in this module and every nested child module."""
        collected = list(self.resources)
        for child in self.child_modules:
            collected.extend(child.iter_resources())
        return collected


class TerraformPlannedValues(BaseModel):
    """The planned_values root section of terraform show -json."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    root_module: TerraformPlanModule


class TerraformPriorStateValues(BaseModel):
    """The prior_state.values wrapper inside terraform show -json."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    root_module: TerraformPlanModule


class TerraformPriorState(BaseModel):
    """The prior_state section of terraform show -json."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    values: TerraformPriorStateValues | None = None


class TerraformResourceChangeDetail(BaseModel):
    """The change payload for an individual resource_changes item."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    actions: list[str] = Field(default_factory=list)
    before: dict[str, object] | None = None
    after: dict[str, object] | None = None
    after_unknown: dict[str, object] = Field(default_factory=dict)


class TerraformResourceChange(BaseModel):
    """A single entry in resource_changes of terraform show -json."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    address: str = Field(min_length=1)
    mode: Literal["managed", "data"]
    type: str = Field(min_length=1)
    name: str = Field(min_length=1)
    change: TerraformResourceChangeDetail


class TerraformPlan(BaseModel):
    """Top-level Pydantic contract for terraform show -json output."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    format_version: str = Field(min_length=1)
    terraform_version: str = ""
    planned_values: TerraformPlannedValues
    resource_changes: list[TerraformResourceChange] = Field(default_factory=list)
    prior_state: TerraformPriorState | None = None
    configuration: dict[str, object] | None = None

    def index_resources(self) -> dict[str, TerraformPlanResource]:
        """Build an address -> TerraformPlanResource index across planned values and prior data."""
        indexed: dict[str, TerraformPlanResource] = {}

        if self.prior_state is not None and self.prior_state.values is not None:
            for res in self.prior_state.values.root_module.iter_resources():
                if res.mode == "data":
                    indexed[res.address] = res

        for res in self.planned_values.root_module.iter_resources():
            indexed[res.address] = res

        for change in self.resource_changes:
            if change.address not in indexed and change.change.after is not None:
                indexed[change.address] = TerraformPlanResource(
                    address=change.address,
                    mode=change.mode,
                    type=change.type,
                    name=change.name,
                    values=change.change.after,
                )

        return indexed

    def index_changes(self) -> dict[str, TerraformResourceChange]:
        """Build an address -> TerraformResourceChange index."""
        return {rc.address: rc for rc in self.resource_changes}
