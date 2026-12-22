# Web School: WordPress on AWS with Terraform

[![CI](https://github.com/TusKyZ/Terraform_Cloud_Project/actions/workflows/ci.yml/badge.svg)](https://github.com/TusKyZ/Terraform_Cloud_Project/actions/workflows/ci.yml)
[![Terraform >= 1.11](https://img.shields.io/badge/Terraform-%3E%3D1.11-844FBA?logo=terraform&logoColor=white)](versions.tf)
[![AWS ap-southeast-3](https://img.shields.io/badge/AWS-ap--southeast--3%20%28Jakarta%29-FF9900?logo=amazonwebservices&logoColor=white)](#estimated-monthly-aws-cost)

Modular, security-hardened Terraform architecture for hosting school WordPress platforms on AWS in **Asia Pacific (Jakarta), `ap-southeast-3`**. Built across 7 composable modules (`network`, `security`, `dns`, `database`, `alb`, `compute`, `cdn`), validated by a 5-level verification pyramid, automated GitHub Actions CI, and a strictly typed Python/Pydantic verification CLI (`tools/verify/`).

![System architecture diagram](docs/web-school-architecture.png)

## Architecture Overview

Visitors reach the platform over HTTPS (`TLSv1.2_2021`, HTTP/2 & HTTP/3, HSTS) via **Amazon CloudFront**, which caches versioned WordPress static assets (`/wp-content/*`, `/wp-includes/*`) at the edge and redirects `www` to the apex domain with a `cloudfront-js-2.0` CloudFront Function. CloudFront connects over HTTPS to an **Application Load Balancer (ALB)** in public subnets across two Availability Zones, injecting a shared `X-Origin-Verify` header. The ALB forwards verified requests inside the VPC to an **Auto Scaling group** (1–4 `t3.small` EC2 instances in private app subnets, scaling out above 80% CPU and in below 40% CPU over 30-minute windows) running the pinned official WordPress container from **ECR Public**. Persistent state lives in a **Multi-AZ Amazon RDS for MySQL 8.4** instance inside isolated DB subnets with no route to the internet, enforced over TLS.

## Engineering Highlights

- **Origin Cloaking (Defense-in-Depth):** The ALB security group restricts inbound port `443` strictly to the AWS-managed CloudFront prefix list (`com.amazonaws.global.cloudfront.origin-facing`), while the sole HTTPS listener (`ELBSecurityPolicy-TLS13-1-2-Res-PQ-2025-09`, `drop_invalid_header_fields = true`) defaults to a fixed HTTP `403` and forwards only requests matching a 32-character alphanumeric `X-Origin-Verify` secret. The VPC's default security group and default NACL are explicitly emptied; per-tier stateless NACLs and stateful SGs enforce least-privilege flows.
- **Container & Secret Isolation:** EC2 instances enforce **IMDSv2 with `http_put_response_hop_limit = 1`**, preventing a compromised WordPress container on Docker's bridge network from reaching EC2 IAM credentials. A host-side `systemd` timer syncs secrets every minute into memory-backed tmpfs (`/run/wordpress`, mode `0400`, mounted read-only into the container) using atomic staged replacement so a transient AWS API error never overwrites working credentials. **Terraform 1.11 ephemeral `random_password` + write-only `secret_string_wo`** keeps all eight WordPress keys/salts completely out of Terraform plans and state, while RDS manages and rotates the MySQL master password weekly (`manage_master_user_password = true`, Sunday 02:00–04:00 WIB) with zero container restart.
- **Operational Resilience:** The ALB target group health check polls static `/license.txt` (`interval = 15s`, `healthy_threshold = 2` — 30-second registration vs. AWS's 150-second default) so an RDS Multi-AZ failover never triggers an Auto Scaling replacement storm. `/wp-admin/install.php` returns HTTP `403` whenever `X-Forwarded-Proto` is present (mitigating Certificate Transparency log hijack bots; first-time setup runs over an encrypted SSM Session Manager tunnel with no SSH, key pairs, or bastion hosts). RDS final snapshots append a 4-byte `random_id` hex suffix (`<prefix>-db-final-<hex>`) to prevent naming collisions across recreate cycles, and pinned WordPress images pull from ECR Public (`public.ecr.aws`) with `DISALLOW_FILE_MODS` to avoid Docker Hub NAT-IP rate limits and runtime code drift.
- **5-Level Verification Pyramid, CI & Python CLI (`tools/verify/`):**
  1. **Static & Policy:** `terraform fmt`, `terraform validate`, TFLint (`--recursive` + AWS ruleset), and Checkov (`.checkov.yml` baselining only documented architectural deferrals).
  2. **Unit & Edge Tests:** Native `terraform test` suite (133 plan-time runs including 33 negative `expect_failures` input-validation checks covering both `demo` and `prod` profiles) + zero-dependency Node.js tests (`node:test`) rendering and executing the `cloudfront-js-2.0` redirect function.
  3. **Real AWS Plan & Plan-JSON Policy Checks:** Verified `terraform plan` against a live AWS account with read-only credentials (`74` resources in the Dec 5 captured baseline [docs/evidence/plan.txt](docs/evidence/plan.txt); `75` resources currently with `random_id.final_snapshot`, zero leaked secrets) plus typed Python/Pydantic `cloud-verify check-tfvars` and `cloud-verify check-plan` (`tools/verify/`) closing the mock-provider `null == null` blind spot on CloudFront managed policies.
  4. **Local Runtime Integration:** 52-check Docker harness (`tests/integration/run.sh`) testing rendered `user_data.sh.tftpl` on Amazon Linux 2023 + MySQL 8.4 (`require_secure_transport=ON`): live zero-restart password rotation, 7 secret-fetch fault-injection modes, installer CT-log guard (including URL-encoded paths), and `Host` redirect behavior.
  5. **Post-Deploy Live Smoke CLI:** Executable Python CLI (`cloud-verify smoke`) implementing the 14 live verification checks (`X1`–`X14`; `X6`/`X7` verify the scaling alarms and group sizes, while the 30-minute load tests stay manual) with opt-in `--include-disruptive` gating for the rotation and failover tests.
  - **GitHub Actions CI (`.github/workflows/ci.yml`):** Runs static checks, Terraform & edge tests, the 52-check Docker integration suite, and Python `ruff` / `mypy --strict` / `pytest` / `cloud-verify check-tfvars` on every push and pull request with zero AWS credentials required.

## Verification & Deployment Status

- **Full Jakarta stack (`ap-southeast-3`):** Verified end-to-end across Levels 1–4 — automated CI static/security checks, native `terraform test` + CloudFront Function JS tests, the 52-check Docker runtime suite, and a live read-only `terraform plan` against AWS resolving real prefix lists, AMIs, and managed policies. The full stack has **not yet been applied live** because Route 53 domain registration encountered an AWS account support hold; once a controlled domain is pointed at the hosted zone, the [Deploy](#deploy) runbook and `cloud-verify smoke` (`X1`–`X14`) are ready to execute without code changes.
- **Partial AWS proof-of-concept (`ap-southeast-2`):** A cut-down single-AZ Sydney subset of earlier commit `4326fd1` (no domain, ACM, or CloudFront) was deployed on AWS Free Plan using the overlays in [demo/README.md](demo/README.md), confirming VPC/NAT/SG/NACL wiring, RDS MySQL over TLS, EC2 Docker startup, and WordPress post persistence over Session Manager.
- **Documentation & Evidence:** Captured baseline command outputs live in [docs/evidence/](docs/evidence/), and full architectural rationale, Checkov justifications, and production next steps (AWS WAF, EFS/S3 media uploads, access/flow logs, remote state) are detailed in [docs/full_report.md](docs/full_report.md).

## Authorship & Ownership

- **Tut Srikanlayanabuth** designed and authored the 7-module Terraform codebase, VPC/security/secret-isolation architecture, native Terraform and Docker integration test suites, GitHub Actions CI pipeline, and the typed Python (`cloud-verify`) verification CLI.
- **Nonthapan Pattanathorn** executed the cut-down AWS Free Plan Sydney (`ap-southeast-2`) demonstration on commit `4326fd1`; the inactive overlays are documented in [demo/README.md](demo/README.md) and the original Thai deployment report is preserved in [docs/archive/](docs/archive/README.md).

## Estimated Monthly AWS Cost

Baseline On-Demand estimate in **Asia Pacific (Jakarta), `ap-southeast-3`** at steady state (`min_size = 1`, low traffic, excluding variable bandwidth and LCU spikes):

| Component | Configuration | Est. Monthly Cost (USD) |
| --- | --- | ---: |
| NAT Gateways | 2× per-AZ NAT Gateways (hourly base, excl. data processing) | ~$66 |
| Amazon RDS for MySQL | Multi-AZ `db.t3.micro`, 20 GB encrypted `gp3` | ~$40 |
| Application Load Balancer | 1× internet-facing ALB (hourly base + low LCU) | ~$18–20 |
| Amazon EC2 | 1× `t3.small` (`min_size = 1`), 20 GB encrypted `gp3` | ~$19 |
| Edge, DNS & Secrets | CloudFront (`PriceClass_200`), Route 53 zone, 2× Secrets Manager secrets | ~$2–5 |
| **Steady-State Total** | **Multi-AZ network + Multi-AZ DB + 1 app node** | **~$145/mo** |

**Cost-reduction options:** Switching EC2 and RDS to Graviton2 (`t4g.small` / `db.t4g.micro`, both supported in `ap-southeast-3` with multi-arch official WordPress images) reduces compute and database spend by ~20%. Using a single NAT Gateway for non-production environments saves ~$33/mo (trading off cross-AZ egress resilience). Because resources bill hourly while running, tear down disposable environments with `terraform destroy -var-file=envs/demo.tfvars`.

## Repository Layout

```text
.
├── .github/workflows/ci.yml   GitHub Actions CI (static, TF/JS tests, Docker integration, Python CLI)
├── .checkov.yml               Checkov policy config (documents intentional architectural deferrals)
├── .tflint.hcl  .gitattributes  .gitignore  LICENSE
├── versions.tf  providers.tf  backend.tf
├── main.tf  variables.tf  outputs.tf  terraform.tfvars.example
├── envs/
│   ├── demo.tfvars            short-lived deploy profile (protections off, skip final snapshot)
│   └── prod.tfvars            production profile (ALB/RDS deletion protection on, final snapshot on)
├── modules/
│   ├── network/               VPC, public/app/DB subnets in 2 AZs, IGW, per-AZ NAT GWs, route tables
│   ├── security/              ALB/app/DB security groups and per-tier stateless network ACLs
│   ├── dns/                   Route 53 hosted zone, us-east-1 + regional ACM certs, DNS validation
│   ├── database/              Multi-AZ RDS MySQL 8.4, TLS parameter group, error logs, weekly rotation, random final snapshot
│   ├── alb/                   ALB, HTTPS listener + X-Origin-Verify 403 default, 15s×2 /license.txt health check, origin record
│   ├── compute/               least-privilege IAM role, ephemeral WP keys, launch template (IMDSv2 hop=1), ASG (1–4), CPU alarms
│   └── cdn/                   CloudFront distribution, static cache policy, www-to-apex CloudFront Function, apex/www records
├── tests/                     native Terraform tests (*.tftest.hcl), CloudFront Function JS tests, Docker integration harness
├── tools/verify/              Python 3.12+ / Pydantic v2 CLI (cloud-verify: check-tfvars, check-plan, smoke X1–X14)
├── demo/                      inactive Sydney / SSM Free Plan demo overlays (demo/README.md)
└── docs/
    ├── full_report.md         deep-dive architecture, security, test plan & trade-offs report
    ├── web-school-architecture.png  system architecture diagram (+ editable .drawio source)
    ├── evidence/              captured static, test, Docker, and real read-only plan outputs
    └── archive/               archived CI6103 university capstone deliverables
```

`main.tf` composes the seven modules with strict matching input/output names (`vpc_id = module.network.vpc_id`). Root `terraform.tfvars` is intentionally absent; select an explicit profile under `envs/` (`envs/demo.tfvars` or `envs/prod.tfvars`) or copy `terraform.tfvars.example`. Each module's `README.md` documents its internals and generated interface tables.

## Prerequisites

- **Terraform `>= 1.11`** — `.terraform.lock.hcl` pins `hashicorp/aws 6.70.0` and `hashicorp/random 3.9.1`.
- **AWS credentials (for `terraform plan` / `apply`)** — `ReadOnlyAccess` is sufficient for `terraform plan` (resolves AWS-managed CloudFront prefix lists/policies, SSM policy, and latest Amazon Linux 2023 AMI).
- **Optional local verification tools:** Node.js 21+ (CloudFront Function tests), Docker Engine 26+ with `bash` and `curl` 7.84+ (Docker integration suite), TFLint, Checkov, and `uv` (Python 3.12+ for `tools/verify/`).

## Check, Test & Plan

From the repository root (zero AWS credentials needed for static, unit, integration, and Python checks):

```bash
# 1. Terraform formatting, validation, and mock-provider unit tests (demo + prod profiles)
terraform init -backend=false
terraform fmt -check -recursive
terraform validate
terraform test

# 2. CloudFront Function unit tests (renders www_redirect.js.tftpl via terraform console)
node --test "tests/functions/*.test.cjs"

# 3. Local Docker integration suite (52 checks: AL2023, MySQL 8.4 TLS, secret rotation, fault injection)
bash tests/integration/run.sh

# 4. Static lint & security policy scan
tflint --init && tflint --recursive --config "$(pwd)/.tflint.hcl"
checkov --config-file .checkov.yml -d .

# 5. Typed Python verification CLI (unit tests + tfvars contract validation)
uv run --project tools/verify pytest
uv run --project tools/verify cloud-verify check-tfvars --demo envs/demo.tfvars --prod envs/prod.tfvars
```

See [tests/integration/README.md](tests/integration/README.md) for the exact scope of the Docker integration suite.

### Plan & Plan-JSON Policy Verification (AWS Read-Only Credentials)

```bash
# Plan the disposable demo profile or the hardened production profile
terraform plan -var-file=envs/demo.tfvars
terraform plan -var-file=envs/prod.tfvars

# Export plan JSON and run Pydantic plan-invariant checks (closes mock-provider blind spots)
terraform plan -var-file=envs/prod.tfvars -out=tfplan
terraform show -json tfplan > tfplan.json
uv run --project tools/verify cloud-verify check-plan tfplan.json --profile prod
```

### Live Post-Deployment Smoke Suite (`X1`–`X14`)

After deploying to a real domain, verify all 14 live checks (`X1`–`X14` in [docs/full_report.md](docs/full_report.md)) with `cloud-verify smoke` (disruptive tests such as RDS failover and rotation stay skipped unless `--include-disruptive` is explicitly passed):

```bash
uv run --project tools/verify cloud-verify smoke \
  --domain <domain> \
  --region ap-southeast-3 \
  --alb-dns "$(terraform output -raw alb_dns_name)" \
  --distribution-id "$(terraform output -raw cloudfront_distribution_id)" \
  --asg-name "$(terraform output -raw asg_name)" \
  --db-id web-school-prod-db \
  --db-secret-arn "$(terraform output -raw db_secret_arn)"
```

## Deploy

Use `envs/demo.tfvars` for short-lived deployments (ALB/RDS deletion protection off and final snapshot skipped so one `terraform destroy` cleans everything up) and `envs/prod.tfvars` for production (deletion protection enabled on both ALB and RDS, collision-free random-suffixed final snapshot retained).

### Before the first deploy

1. **Region.** Asia Pacific (Jakarta), `ap-southeast-3`, is an opt-in Region. In the AWS console, open the account menu -> **Account** -> **AWS Regions** and enable Jakarta if disabled.
2. **Credentials.** `terraform apply` requires permissions to create every resource in the stack (e.g., administrator of a sandbox account). Read-only credentials can plan but not apply.
3. **A domain.** ACM validates certificates through DNS, so the placeholder `webschool.example` cannot be deployed. Register a domain (e.g., Route 53 or an external registrar) or use a delegated subdomain (`school.example.com`). Without a domain, only the cut-down Sydney/SSM overlay in [demo/README.md](demo/README.md) can run (no CloudFront or HTTPS).
4. **Tools for the WordPress installer.** AWS CLI v2 and the [Session Manager plugin](https://docs.aws.amazon.com/systems-manager/latest/userguide/session-manager-working-with-install-plugin.html).

### Steps

1. Set `domain_name` in your chosen profile (`envs/demo.tfvars`, `envs/prod.tfvars`, or a local copy of `terraform.tfvars.example`) to a domain you control.
2. Point the domain at the Route 53 hosted zone Terraform manages so ACM DNS validation can succeed before the full apply:
   - **Registered with Route 53 in the same account:** Look up the existing zone ID with `aws route53 list-hosted-zones-by-name --dns-name <domain> --query "HostedZones[0].Id" --output text`, then import it: `terraform import -var-file=envs/demo.tfvars module.dns.aws_route53_zone.this <ID>` (only the ID after `/hostedzone/`).
   - **External registrar or delegated subdomain:** Create the zone first: `terraform apply -var-file=envs/demo.tfvars -target=module.dns.aws_route53_zone.this`. Delegate the four name servers from `terraform output name_servers` at your registrar (or via an NS record in the parent zone).
3. Run `terraform apply -var-file=envs/demo.tfvars` (or `envs/prod.tfvars` for production). Expect ~30 minutes, mostly for Multi-AZ RDS and CloudFront distribution propagation.
   - On an AWS account's very first Auto Scaling group, apply can fail once with `AccessDenied` while AWS creates the service-linked role `AWSServiceRoleForAutoScaling`. Wait ~1 minute and re-run apply; if the ASG is marked tainted while its instance is healthy, run `terraform untaint module.compute.aws_autoscaling_group.this` first.
4. Complete the WordPress installer through Session Manager (below).
5. Verify the live site at `terraform output -raw website_url` and run `cloud-verify smoke`.

### Install WordPress

Because bots scan public Certificate Transparency logs within minutes to hijack uninitialized WordPress sites, the instances reject `/wp-admin/install.php` (HTTP `403`) on any request carrying `X-Forwarded-Proto` from the ALB. Run initial setup over an encrypted Session Manager tunnel instead:

1. Find a running instance in the Auto Scaling group:

   ```bash
   aws autoscaling describe-auto-scaling-groups \
     --region ap-southeast-3 \
     --auto-scaling-group-names "$(terraform output -raw asg_name)" \
     --query "AutoScalingGroups[0].Instances[0].InstanceId" \
     --output text
   ```

2. Forward local port `8080` to port `80` on that instance and keep the tunnel open:

   ```bash
   aws ssm start-session \
     --region ap-southeast-3 \
     --target <instance ID> \
     --document-name AWS-StartPortForwardingSession \
     --parameters portNumber=80,localPortNumber=8080
   ```

3. Open `http://localhost:8080/wp-admin/install.php`, configure the site title and admin credentials, and select **Install WordPress**.
4. Close the tunnel (`Ctrl+C`) and sign in over HTTPS at `https://<domain>/wp-login.php`.

### Media uploads

Uploaded media stays on the local EBS volume of the instance that received it; section 9 of [docs/full_report.md](docs/full_report.md) details the trade-off (EFS/S3 offload is the first multi-instance production upgrade). On a single-instance demo, uploads persist until the instance is replaced by scaling in, an unhealthy check, or a launch-template update (such as a new Amazon Linux 2023 AMI). Inspect `terraform plan` before later applies—if `module.compute.aws_launch_template.this` updates, uploads on local disk will be replaced.

### Tear down

Run `terraform destroy -var-file=envs/demo.tfvars` (with `envs/prod.tfvars`, disable ALB/RDS deletion protection first; the database writes a collision-free final snapshot named `<prefix>-db-final-<hex>`). Deleting the CloudFront distribution takes the longest, and Secrets Manager retains the WordPress keys secret for its 30-day recovery window. Domain registrations are managed outside Terraform.

## State

State defaults to local so read-only AWS credentials can run `terraform plan` without write permissions for a remote lock file. For team or production usage, [backend.tf](backend.tf) includes an encrypted S3 backend with Terraform 1.11+ S3-native locking (`use_lockfile = true`, no DynamoDB table required): create the bucket, uncomment the block in [backend.tf](backend.tf), and run `terraform init -migrate-state`.

Keep Terraform state strictly private: `random_password.origin_verify` is stored in state (`.gitignore` excludes local state files, and the S3 backend encrypts at rest). Neither the RDS master password (RDS-managed in Secrets Manager) nor the WordPress keys/salts (Terraform 1.11 ephemeral + write-only) ever enter state or plans.

## Reference

The reference below is generated with `terraform-docs markdown table --output-file README.md --output-mode inject .`.

<!-- BEGIN_TF_DOCS -->
## Requirements

| Name | Version |
| ---- | ------- |
| <a name="requirement_terraform"></a> [terraform](#requirement\_terraform) | >= 1.11 |
| <a name="requirement_aws"></a> [aws](#requirement\_aws) | ~> 6.0 |
| <a name="requirement_random"></a> [random](#requirement\_random) | ~> 3.7 |

## Providers

| Name | Version |
| ---- | ------- |
| <a name="provider_random"></a> [random](#provider\_random) | 3.9.1 |

## Modules

| Name | Source | Version |
| ---- | ------ | ------- |
| <a name="module_alb"></a> [alb](#module\_alb) | ./modules/alb | n/a |
| <a name="module_cdn"></a> [cdn](#module\_cdn) | ./modules/cdn | n/a |
| <a name="module_compute"></a> [compute](#module\_compute) | ./modules/compute | n/a |
| <a name="module_database"></a> [database](#module\_database) | ./modules/database | n/a |
| <a name="module_dns"></a> [dns](#module\_dns) | ./modules/dns | n/a |
| <a name="module_network"></a> [network](#module\_network) | ./modules/network | n/a |
| <a name="module_security"></a> [security](#module\_security) | ./modules/security | n/a |

## Resources

| Name | Type |
| ---- | ---- |
| [random_password.origin_verify](https://registry.terraform.io/providers/hashicorp/random/latest/docs/resources/password) | resource |

## Inputs

| Name | Description | Type | Default | Required |
| ---- | ----------- | ---- | ------- | :------: |
| <a name="input_alb_deletion_protection"></a> [alb\_deletion\_protection](#input\_alb\_deletion\_protection) | Whether AWS refuses to delete the ALB. true for production; false for a short-lived deploy, so that one terraform destroy removes everything. | `bool` | n/a | yes |
| <a name="input_app_subnet_cidrs"></a> [app\_subnet\_cidrs](#input\_app\_subnet\_cidrs) | IPv4 CIDR blocks for the app subnets (WordPress instances), one per AZ in the same order as azs. | `list(string)` | n/a | yes |
| <a name="input_aws_region"></a> [aws\_region](#input\_aws\_region) | AWS Region for the stack. CloudFront and Route 53 are global, and the CloudFront certificate is in us-east-1. | `string` | n/a | yes |
| <a name="input_azs"></a> [azs](#input\_azs) | Availability Zones to use, at least two, such as ["ap-southeast-3a", "ap-southeast-3b"]. | `list(string)` | n/a | yes |
| <a name="input_db_deletion_protection"></a> [db\_deletion\_protection](#input\_db\_deletion\_protection) | Whether RDS refuses to delete the database. true for production; false for a short-lived deploy, so that one terraform destroy removes everything. | `bool` | n/a | yes |
| <a name="input_db_skip_final_snapshot"></a> [db\_skip\_final\_snapshot](#input\_db\_skip\_final\_snapshot) | Whether deleting the database skips the final snapshot. false for production; true for a short-lived deploy, so that no snapshot is left behind. | `bool` | n/a | yes |
| <a name="input_db_subnet_cidrs"></a> [db\_subnet\_cidrs](#input\_db\_subnet\_cidrs) | IPv4 CIDR blocks for the DB subnets (RDS), one per AZ in the same order as azs. | `list(string)` | n/a | yes |
| <a name="input_domain_name"></a> [domain\_name](#input\_domain\_name) | Domain name of the site, such as webschool.example. Terraform creates a public hosted zone for it, and the domain's registrar must point at that zone's name servers. | `string` | n/a | yes |
| <a name="input_environment"></a> [environment](#input\_environment) | Environment name such as prod, used in resource names and the Environment tag. | `string` | n/a | yes |
| <a name="input_owner"></a> [owner](#input\_owner) | Company or team that owns the stack, used in the Owner tag. | `string` | n/a | yes |
| <a name="input_project"></a> [project](#input\_project) | Project name, used in resource names and the Project tag. | `string` | n/a | yes |
| <a name="input_public_subnet_cidrs"></a> [public\_subnet\_cidrs](#input\_public\_subnet\_cidrs) | IPv4 CIDR blocks for the public subnets (ALB and NAT gateways), one per AZ in the same order as azs. | `list(string)` | n/a | yes |
| <a name="input_vpc_cidr"></a> [vpc\_cidr](#input\_vpc\_cidr) | IPv4 CIDR block for the VPC, such as 10.0.0.0/16. | `string` | n/a | yes |
| <a name="input_wordpress_image"></a> [wordpress\_image](#input\_wordpress\_image) | The official WordPress image, Apache variant, with a full version tag such as 7.1.3-php8.3-apache, never latest. Change the tag to roll out a new WordPress version. | `string` | n/a | yes |

## Outputs

| Name | Description |
| ---- | ----------- |
| <a name="output_alb_dns_name"></a> [alb\_dns\_name](#output\_alb\_dns\_name) | DNS name of the ALB, for troubleshooting. Its security group admits only CloudFront, so a request from anywhere else times out. CloudFront connects through the origin name, such as origin.webschool.example. |
| <a name="output_asg_name"></a> [asg\_name](#output\_asg\_name) | Name of the Auto Scaling group that runs the WordPress instances. |
| <a name="output_cloudfront_distribution_id"></a> [cloudfront\_distribution\_id](#output\_cloudfront\_distribution\_id) | ID of the CloudFront distribution, for cache invalidations. |
| <a name="output_cloudfront_domain_name"></a> [cloudfront\_domain\_name](#output\_cloudfront\_domain\_name) | Domain name of the CloudFront distribution, such as d111111abcdef8.cloudfront.net. The apex and www records point at it. |
| <a name="output_db_endpoint"></a> [db\_endpoint](#output\_db\_endpoint) | Host name and port of the database, in the form WordPress connects to. Only the app instances can reach it. |
| <a name="output_db_secret_arn"></a> [db\_secret\_arn](#output\_db\_secret\_arn) | ARN of the Secrets Manager secret that holds the database's master user name and password. The password itself stays in Secrets Manager. |
| <a name="output_name_servers"></a> [name\_servers](#output\_name\_servers) | Name servers of the hosted zone. The domain's registrar must list them before ACM can validate the certificates and visitors can reach the site. |
| <a name="output_website_url"></a> [website\_url](#output\_website\_url) | Address of the site. It answers once the registrar lists the name servers and the full apply has finished. |
<!-- END_TF_DOCS -->
