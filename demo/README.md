# Optional Sydney / SSM demonstration overlay

**Never apply these overlays to an existing deployment.** A teammate used them on 5 December 2026 to deploy part of the earlier commit `4326fd1` without a domain: Sydney, one instance, a Single-AZ database and WordPress through a Session Manager tunnel. Their report, in Thai, is in `../docs/live-demo/`, and `../docs/integration-review.md` compares the two versions. That live demo is evidence for the earlier commit with overlays only. The Terraform code outside `demo/` is unchanged from commit `05a0e303e4a1e896cda14be3604d055dfcf78434`, which has not been deployed, with or without the overlays.

## 1. Test the main design first (without overlays)
Work in a fresh clone or copy, not in a directory that holds a deployment's state, and do not copy state, plan files or credentials into it. From the repository root in PowerShell:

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

These checks use local/mock infrastructure as described in the main README; do not run a real apply. The expected baseline from the supplied evidence is 132 Terraform tests, 6 Node tests and 52 Docker PASS checks with zero failures. Run these without the overlays: with them, three production tests fail by design (section 4).

## 2. Activate the demo overlay only in a separate disposable copy
Make a separate copy of the repository **without** `.terraform`, any state, state backup, or saved plan. From its root, verify that you are not in the existing deployment directory. Copy these files explicitly:

```powershell
Copy-Item demo/overlays/demo_compute_override.tf.example demo_compute_override.tf
Copy-Item demo/overlays/modules/alb/demo_http.tf.example modules/alb/demo_http.tf
Copy-Item demo/overlays/modules/compute/demo_override.tf.example modules/compute/demo_override.tf
Copy-Item demo/overlays/modules/database/free-tier_override.tf.example modules/database/free-tier_override.tf
Copy-Item demo/overlays/webschool-sydney.auto.tfvars.example webschool-sydney.auto.tfvars
terraform init
terraform fmt -check -recursive
terraform validate
```

The `.example` suffix prevents automatic loading. Terraform loads the copied `_override.tf` files after the normal configuration, and `webschool-sydney.auto.tfvars` after `terraform.tfvars`, so every plan, apply and destroy in the copy uses Sydney without a `-var-file`, while `terraform.tfvars` supplies the other values. `.gitignore` keeps the five copied files out of git. Their contents are not credentials.

## 3. Optional planning only, using your authorized AWS account
This is a fresh configuration copy, NOT a migration of existing AWS resources. A plan may show new resources even if a separate deployment already exists. Do not apply it to an account with colliding names. Confirm credentials and intended region before planning. The example profile was used by the original tester; use your own authorized profile as appropriate.

```powershell
$env:AWS_PROFILE = "webschool"
terraform plan
```

A full plan still includes DNS, ACM and CloudFront. The placeholder `webschool.example` cannot be validated as a real domain. Do NOT apply that full plan. The historic demo used staged resource targeting to work around the domain dependency, with the temporary HTTP listener in place before the ASG. Targeting is an exceptional technique, not a normal deployment workflow. The repository intentionally provides no automated apply/destroy or state migration for the demo. If a new deployment is needed, review a separate staged plan, costs, account limits, and naming collisions first.

## 4. Demo scope and compatibility
- Sydney, two network AZs, RDS Single-AZ / one-day backups, ASG min=max=1. The teammate's account was on the AWS Free plan, which refused the design's 7-day backups.
- With the overlays active, `terraform validate` passes and `terraform test` fails exactly the three production tests that check what the demo changes: `wordpress_uses_the_site_domain_and_tls_to_the_database` (compute), `database_is_multi_az_with_encrypted_gp3_storage` and `backups_are_kept_for_7_days` (database). Checked on 6 December 2026 against this code, without AWS.
- The temporary HTTP listener does not add a public HTTP security-group rule. It forwards to WordPress without the `X-Origin-Verify` check of the HTTPS listener, so only the ALB's security group and network ACL, which admit port 443 alone, keep it private: never open port 80 while it exists. Use an authorized SSM tunnel directly to EC2, not a public ALB endpoint.
- The launch template overlay renders the **current** user_data template and replaces the HTTPS WordPress URL with `http://localhost:8080`. It copies the module's `templatefile()` call and replaces an exact text, so after a change to the template or to `modules/compute/main.tf`, check that the rendered user_data still sets `http://localhost:8080`. The latest installer guard and static health check remain in the main code.
- WordPress writes `http://localhost:8080` into the links of every post and upload made in the demo. Before moving the same database to a real domain, rewrite those links in the database or start from a new one.
- `/license.txt` health checks do not prove PHP or RDS connectivity. Test login and post creation separately.
- No live CloudFront distribution, ACM certificate, public domain, multiple-instance scaling or RDS Multi-AZ failover has been validated by the prior demo.
- The latest root tfvars disable deletion protection and skip the final database snapshot for short-lived deployments. Restore production safeguards for a real production environment.
- Keep the original local state and configuration private on the deploying machine until cleanup. Do not share state, plans, passwords, secret values or AWS credentials. Do not terminate instances or overwrite the original configuration just to test the overlays.

## 5. Install and open WordPress through Session Manager
Follow the main README's [Install WordPress](../README.md#install-wordpress) steps 1 to 3 with Sydney's Region. The Auto Scaling group is named `web-school-prod-app-asg`:

```powershell
aws autoscaling describe-auto-scaling-groups --region ap-southeast-2 --auto-scaling-group-names web-school-prod-app-asg --query "AutoScalingGroups[0].Instances[0].InstanceId" --output text
aws ssm start-session --region ap-southeast-2 --target <instance ID> --document-name AWS-StartPortForwardingSession --parameters portNumber=80,localPortNumber=8080
```

WordPress's address in the demo is `http://localhost:8080`, so keep the tunnel open after installing and log in at `http://localhost:8080/wp-login.php`; there is no `https://<domain>` site.

See `../docs/integration-review.md` and `../docs/live-demo/` for the comparison and historical live evidence.
