# `cloud-verify` — Verification Suite for `wordpress-aws-terraform`

Production-grade Python 3.12+ verification toolkit providing strict Pydantic v2 contracts for:

1. **Static `.tfvars` environment auditing (`check-tfvars`)** — parses HCL2 `.tfvars` files with a dedicated line/column-tracking lexer and recursive-descent parser, validates every input against `EnvironmentTfvars`, and verifies demo vs. production deletion protection, final snapshot, non-overlapping VPC/tier CIDRs, AZ/region alignment, and ECR Public WordPress version pinning.
2. **Real Terraform JSON plan auditing (`check-plan`)** — parses `terraform show -json` output into strict Pydantic models and asserts architectural & security invariants that mock-provider unit tests cannot observe.
   - Explicitly closes the **`tests/cdn.tftest.hcl` mock-provider `null == null` blind spot** by asserting `module.cdn.aws_cloudfront_distribution.this` `default_cache_behavior[0].cache_policy_id` and `origin_request_policy_id` resolve to non-null, non-empty AWS managed UUIDs (`Managed-CachingDisabled` and `Managed-AllViewer`), and that static ordered cache behaviors omit `origin_request_policy_id`.
   - Enforces IMDSv2 (`http_tokens = "required"`, `http_put_response_hop_limit = 1`), RDS encryption/private-only/Multi-AZ/managed-password, collision-free `-final-<suffix>` RDS snapshot naming, ALB invalid-header dropping + TLS 1.3/1.2 PQ policy + default `403` action + `/license.txt` health check (`interval = 15`, `healthy_threshold = 2`), CloudFront HTTPS + `X-Origin-Verify` header injection, zero `0.0.0.0/0` or `::/0` ingress on app/DB security groups, and `--profile demo|prod` protection invariants.
3. **Post-deployment live smoke verification (`smoke`)** — automates all 14 checks (`X1`–`X14`) from `docs/full_report.md` using dependency-injected `Protocol` interfaces (`HttpClient`, `TlsInspector`, `DnsResolver`, `AwsInspector`) backed by `httpx`, `ssl`/`socket`, `dnspython`, and `boto3`.

## Installation & Development

From the repository root (requires [`uv`](https://docs.astral.sh/uv/)):

```bash
uv sync --project tools/verify --group dev
```

Run tests, linting, and strict type checking:

```bash
uv run --project tools/verify pytest -v
uv run --project tools/verify ruff check tools/verify
uv run --project tools/verify mypy --strict tools/verify/src tools/verify/tests
```

## CLI Usage

### 1. Validate Environment `.tfvars` Profiles

```bash
uv run --project tools/verify cloud-verify check-tfvars \
  --demo envs/demo.tfvars \
  --prod envs/prod.tfvars
```

Add `--json` for machine-readable output.

### 2. Audit a Real `terraform show -json` Plan

```bash
terraform plan -var-file=envs/prod.tfvars -out=tfplan
terraform show -json tfplan > tfplan.json
uv run --project tools/verify cloud-verify check-plan tfplan.json --profile prod
```

### 3. Run Post-Deployment Live Smoke Checks (`X1`–`X14`)

```bash
uv run --project tools/verify cloud-verify smoke \
  --domain webschool.example \
  --region ap-southeast-3 \
  --alb-dns "$(terraform output -raw alb_dns_name)" \
  --distribution-id "$(terraform output -raw cloudfront_distribution_id)" \
  --asg-name "$(terraform output -raw asg_name)" \
  --db-id web-school-prod-db \
  --db-secret-arn "$(terraform output -raw db_secret_arn)" \
  --redirect-probe-path /hello-world \
  --json
```

Disruptive checks (`X11` forced Secrets Manager rotation, which waits until the new secret version is `AWSCURRENT` before polling the site and needs `secretsmanager:RotateSecret` plus `secretsmanager:DescribeSecret`; `X14` RDS Multi-AZ failover reboot with multi-interval target health & instance-stability polling) return `SKIP` with an explicit reason unless `--include-disruptive` is passed. `X6` and `X7` only read the scaling alarms and group sizes, so they run by default; the 30-minute load tests in [docs/full_report.md](../../docs/full_report.md) stay manual.

## Smoke Check Matrix (`X1`–`X14`)

| ID | Verification | Disruptive? |
|---|---|---|
| `X1` | HTTP `http://<domain>/` returns `301` to `https://<domain>/` + DNS resolves | No |
| `X2` | `https://www.<domain>/news?page=2` returns `301` to apex preserving path & query | No |
| `X3` | Direct ALB access times out (SG block) or returns `403` without `X-Origin-Verify` | No |
| `X4` | RDS resolves only to private RFC1918 IP, refuses external TCP, `PubliclyAccessible=false` | No |
| `X5` | Zero SSH key pairs, zero public IPs, zero port-22 SG ingress; SSM Session Manager `Online` | No |
| `X6` | High-CPU (>80%, 30m) scale-out alarm & ASG `max_size >= 4` are set (settings only; no load generated) | No |
| `X7` | Low-CPU (<40%, 30m) scale-in alarm & ASG `min_size` are set (settings only; no load generated) | No |
| `X8` | Static files cached (`X-Cache: Hit from cloudfront` on repeat; `Miss` on new `?ver=`) | No |
| `X9` | HSTS, `X-Content-Type-Options`, `X-Frame-Options`, `Referrer-Policy` + TLS 1.2/1.3 | No |
| `X10` | IMDSv2 `required` + hop limit `1` + `docker exec wordpress php -r` IMDSv2 probe blocked on every instance (an inconclusive probe fails) | No |
| `X11` | Trigger RDS master password rotation, wait until the new secret version is `AWSCURRENT`, then poll for HTTP `200` | Yes (`--include-disruptive`) |
| `X12` | `/wp-admin/install.php` and URL-encoded `/wp-admin/%69nstall.php` return `403` | No |
| `X13` | Trailing-slash redirect on `--redirect-probe-path` (default `/hello-world`) stays on `https://<domain>` | No |
| `X14` | RDS Multi-AZ failover reboot keeps `/license.txt` ALB targets healthy with zero instance replacements | Yes (`--include-disruptive`) |
