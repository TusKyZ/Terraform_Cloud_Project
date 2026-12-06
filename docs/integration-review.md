# Integration review / สรุปการรวมงาน Web School

วันที่ 5 ธันวาคม 2569 — CI6103 Cloud Computing

## Provenance / ที่มาของไฟล์

| Source | Files | Status |
|---|---:|---|
| Original ZIP, commit 4326fd1 | 73 | Baseline |
| Latest teammate ZIP, commit 05a0e30 | 73 | 25 modified, 48 unchanged, no added/deleted files |
| Local deployed source ZIP | 78 | Original 73 files byte-identical + 5 demo files |

The merged review package retains every one of the 73 files from the latest teammate ZIP byte-for-byte. Five local demo files are stored as inactive `.example` templates under `demo/overlays/`. The main README and `docs/full_report.md` describe the teammate's latest design and its own test history; the Thai report in `docs/live-demo/` records the separate earlier live deployment. Read them together, not as evidence that the new combined package has been deployed.

## Integration decisions / การตัดสินใจ

- Keep latest ALB `/license.txt` matcher `200` for web-server liveness; test RDS separately.
- Keep latest CloudFront `Managed-AllViewer` origin request policy and installer protection in the latest user_data template. CloudFront and public TLS remain unverified live.
- Preserve all latest test and design files. Keep demo overrides inactive by default.
- Demo differences: Sydney, RDS Single-AZ with one-day backups, one EC2, temporary HTTP listener, WordPress via SSM localhost.
- The current latest root tfvars are for short-lived deployment (deletion protection disabled, final RDS snapshot skipped). These are not production-safe defaults; enable production safeguards where needed.

## Evidence / ผลที่มีหลักฐาน

| Check | Earlier live-demo baseline | Latest teammate evidence |
|---|---|---|
| Terraform tests | 131 passed | 132 passed |
| CloudFront Function tests | 6 passed | 6 passed |
| Docker integration | 0 failures | 52 PASS checks, 0 failures |
| Checkov | 128 pass / 16 fail / 9 skip (original repository) | 126 pass / 18 fail / 9 skip |
| Terraform full plan | 74 add (initial); 23 add, 0 change, 0 destroy (after partial deployment/recovery) | 74 add (recorded plan) |
| AWS application | WordPress login, post publish/read via SSM passed | Not demonstrated by supplied latest test evidence |

The test evidence in the latest repository is recorded output, not a fresh execution in this review. No AWS changes were made. The integrated package has only been checked for file integrity and source-level compatibility; Terraform/Docker runtime checks still need to be run on the user's machine. Do not claim a full production deployment. See `demo/README.md` for safe local verification and optional demo setup.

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
