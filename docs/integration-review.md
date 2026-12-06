# Integration review / สรุปการรวมงาน Web School

วันที่ 5 ธันวาคม 2569 — CI6103 Cloud Computing

## Provenance / ที่มาของไฟล์

| Source | Files | Status |
|---|---:|---|
| Original ZIP, commit 4326fd1 | 73 | Baseline |
| Latest version ZIP, commit 05a0e30 | 73 | 25 modified, 48 unchanged, no added/deleted files |
| Teammate's deployed source ZIP | 78 | Original 73 files byte-identical + 5 demo files |

The merged package keeps all 73 files of the latest version byte-for-byte. The teammate's five demo files are stored as inactive `.example` templates under `demo/overlays/`. The main README and `docs/full_report.md` describe the latest design and its test results; the Thai report in `docs/live-demo/` records the teammate's separate live deployment of the earlier commit. The live deployment does not show that the latest version works on AWS.

## Integration decisions / การตัดสินใจ

- Keep latest ALB `/license.txt` matcher `200` for web-server liveness; test RDS separately.
- Keep latest CloudFront `Managed-AllViewer` origin request policy and installer protection in the latest user_data template. CloudFront and public TLS remain unverified live.
- Preserve all latest test and design files. Keep demo overrides inactive by default.
- Demo differences: Sydney, RDS Single-AZ with one-day backups, one EC2, temporary HTTP listener, WordPress via SSM localhost.
- The current latest root tfvars are for short-lived deployment (deletion protection disabled, final RDS snapshot skipped). These are not production-safe defaults; enable production safeguards where needed.

## Evidence / ผลที่มีหลักฐาน

| Check | Earlier commit 4326fd1 with demo overlays (teammate's live demo) | Latest version, commit 05a0e30 (`docs/evidence/`) |
|---|---|---|
| Terraform tests | 131 passed | 132 passed |
| CloudFront Function tests | 6 passed | 6 passed |
| Docker integration | 0 failures | 52 PASS checks, 0 failures |
| Checkov | 128 pass / 16 fail / 9 skip (original repository) | 126 pass / 18 fail / 9 skip |
| Terraform full plan | 74 add (initial); 23 add, 0 change, 0 destroy (after partial deployment/recovery) | 74 add (recorded plan) |
| AWS application | WordPress login, post publish/read via SSM passed | Not deployed: the domain registration failed |

Every result in this table comes from a real run. On 5 December 2026 the teammate deployed the earlier commit `4326fd1` with the demo overlays to their own AWS account in Sydney, ran the tests and checked WordPress through Session Manager; their Thai report in `docs/live-demo/` has the details. The latest version's results are the saved output in `docs/evidence/`, from runs on 5 December 2026: the Terraform tests, the Node tests, the Docker integration test, Checkov, and `terraform plan` with a read-only AWS profile. The latest version has not been applied to AWS, because applying it needs a domain, so it is planned and tested but not deployed. Do not present it as a production deployment. See `demo/README.md` to repeat the local checks or set up the demo.

## Integration into the repository, 6 December 2026

The demo files were added to the repository unchanged, then adjusted after a review. No Terraform file outside `demo/` changed:

- The Sydney variable file is now copied as `webschool-sydney.auto.tfvars`, which Terraform loads by itself, so a later `terraform destroy` cannot run against Jakarta by mistake.
- `.gitignore` keeps all five copied overlay files out of git, and two templates were aligned for `terraform fmt -check`.
- `demo/README.md` names the three production tests that fail with the overlays active, and covers the HTTP listener, the localhost links and the Session Manager steps for Sydney.

Checked the same day, without AWS: the repository without overlays passes `terraform fmt -check`, `terraform validate` and all 132 Terraform tests; with the overlays active, `terraform validate` passes and exactly those three tests fail.

## Changed files between original and latest

- `README.md`
- `docs/evidence/checkov.txt`
- `docs/evidence/fmt.txt`
- `docs/evidence/integration-test.txt`
- `docs/evidence/node-test.txt`
- `docs/evidence/plan.txt`
- `docs/evidence/terraform-test.txt`
- `docs/evidence/tflint.txt`
- `docs/evidence/validate.txt`
- `docs/evidence/versions.txt`
- `docs/report.md` (now `docs/full_report.md`)
- `modules/alb/README.md`
- `modules/alb/main.tf`
- `modules/cdn/README.md`
- `modules/cdn/main.tf`
- `modules/compute/README.md`
- `modules/compute/templates/user_data.sh.tftpl`
- `terraform.tfvars`
- `tests/alb.tftest.hcl`
- `tests/cdn.tftest.hcl`
- `tests/compute.tftest.hcl`
- `tests/integration/README.md`
- `tests/integration/run.sh`
- `tests/root.tftest.hcl`
- `variables.tf`
