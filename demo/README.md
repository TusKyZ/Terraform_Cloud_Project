# Optional Sydney / SSM demonstration overlay

**Do not apply this package to an existing deployment.** The main Terraform source is unchanged from commit `05a0e303e4a1e896cda14be3604d055dfcf78434`. The optional overlays reproduce the five source files used with the earlier commit `4326fd1`. They have not been executed against the new commit. The prior AWS live demo is evidence for the earlier commit with overlays, not proof that the integrated package has passed tests or deployment.

## 1. Test the main design first (without overlays)
Extract into a NEW directory. Do not overwrite the original deployment directory. Do not transfer state, plan files, or credentials into this package. From the new repository root in PowerShell:

```powershell
terraform init
terraform fmt -check -recursive
terraform validate
terraform test
node --test "tests/functions/*.test.cjs"
```

With Docker Desktop running and Git Bash installed:

```powershell
& "C:\Program Files\Git\bin\bash.exe" tests/integration/run.sh
```

These checks use local/mock infrastructure as described in the main README; do not run a real apply. The expected baseline from the supplied evidence is 132 Terraform tests, 6 Node tests and 52 Docker PASS checks with zero failures. Run these in the unmodified root because the demo intentionally changes assumptions of some production tests.

## 2. Activate the demo overlay only in a separate disposable copy
Make a separate copy of the repository **without** `.terraform`, any state, state backup, or saved plan. From its root, verify that you are not in the existing deployment directory. Copy these files explicitly:

```powershell
Copy-Item demo/overlays/demo_compute_override.tf.example demo_compute_override.tf
Copy-Item demo/overlays/modules/alb/demo_http.tf.example modules/alb/demo_http.tf
Copy-Item demo/overlays/modules/compute/demo_override.tf.example modules/compute/demo_override.tf
Copy-Item demo/overlays/modules/database/free-tier_override.tf.example modules/database/free-tier_override.tf
Copy-Item demo/overlays/webschool-sydney.tfvars.example webschool-sydney.tfvars
terraform init
terraform fmt -recursive
terraform validate
```

The `.example` suffix prevents automatic loading. The copied `_override.tf` files are intentionally loaded by Terraform after normal module configuration. The extra variable file must be selected explicitly; it sets Sydney only, while the default root `terraform.tfvars` supplies the remaining variables. Its contents are not credentials.

## 3. Optional planning only, using your authorized AWS account
This is a fresh configuration copy, NOT a migration of existing AWS resources. A plan may show new resources even if a separate deployment already exists. Do not apply it to an account with colliding names. Confirm credentials and intended region before planning. The example profile was used by the original tester; use your own authorized profile as appropriate.

```powershell
$env:AWS_PROFILE = "webschool"
terraform plan "-var-file=webschool-sydney.tfvars" "-var=db_deletion_protection=false" "-var=db_skip_final_snapshot=true" "-var=alb_deletion_protection=false"
```

A full plan still includes DNS, ACM and CloudFront. The placeholder `webschool.example` cannot be validated as a real domain. Do NOT apply that full plan. The historic demo used staged resource targeting to work around the domain dependency, with the temporary HTTP listener in place before the ASG. Targeting is an exceptional technique, not a normal deployment workflow. This package intentionally provides no automated apply/destroy or state migration. If a new deployment is needed, review a separate staged plan, costs, account limits, and naming collisions first.

## 4. Demo scope and compatibility
- Sydney, two network AZs, RDS Single-AZ / one-day backups, ASG min=max=1.
- The temporary HTTP listener does not add a public HTTP security-group rule. Use an authorized SSM tunnel directly to EC2, not a public ALB endpoint.
- The launch template overlay renders the **current** user_data template and replaces the HTTPS WordPress URL with `http://localhost:8080`. The latest installer guard and static health check remain in the main code. Compatibility is a source-level expectation, not a runtime test result.
- `/license.txt` health checks do not prove PHP or RDS connectivity. Test login and post creation separately.
- No live CloudFront distribution, ACM certificate, public domain, multiple-instance scaling or RDS Multi-AZ failover has been validated by the prior demo.
- The latest root tfvars disable deletion protection and skip the final database snapshot for short-lived deployments. Restore production safeguards for a real production environment.
- Keep the original local state and configuration private on the deploying machine until cleanup. Do not share state, plans, passwords, secret values or AWS credentials. Do not terminate instances or overwrite the original configuration just to test this bundle.

See `../docs/integration-review.md` and `../docs/live-demo/` for the comparison and historical live evidence.
