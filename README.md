# Web School: WordPress on AWS with Terraform

Terraform for a platform that hosts school websites: WordPress on Amazon EC2 behind an Application Load Balancer (ALB) and Amazon CloudFront, with its data in Amazon RDS for MySQL. The stack runs in the Asia Pacific (Jakarta) Region, ap-southeast-3. CloudFront and Route 53 are global, and CloudFront's certificate is in us-east-1, the only Region CloudFront takes certificates from.

![System diagram](docs/web-school-architecture.png)

Visitors reach the site over HTTPS through CloudFront, which caches WordPress's static files at the edge and sends www visitors to the apex. CloudFront connects to the ALB over HTTPS and adds a secret header; the ALB forwards only requests that carry it, over HTTP inside the VPC, to the WordPress instances in private subnets. WordPress keeps its data in a Multi-AZ RDS for MySQL database, in subnets with no route to the internet, and connects to it over TLS. The instances run the official WordPress Docker image in an Auto Scaling group of 1 to 4 instances, which adds an instance when their average CPU stays above 80% for 30 minutes and removes one when it stays below 40% for 30 minutes.

The stack has not been deployed. It is tested with 132 plan-time tests, a plan against a real AWS account with read-only credentials, a Node test of the CloudFront Function and a local Docker test of the instances' startup script. [report.pdf](report.pdf) is a short summary to start with. [docs/full_report.md](docs/full_report.md) covers the design, the security measures, the test plan and results, and the trade-offs and next steps; [docs/evidence/](docs/evidence/) holds the output of every check.

## Project requirements

- Terraform for every resource: repeatable and version-controlled.
- Amazon CloudFront as the CDN for public connections.
- An ALB that spreads traffic across multiple EC2 instances for high availability.
- EC2 instances that run the WordPress image in an Auto Scaling group: 1 to 4 instances, scaling up when CPU is above 80% for 30 minutes and down when it is below 40% for 30 minutes.
- Amazon RDS for MySQL that stores the website data securely.
- Security: HTTPS on CloudFront and the ALB, security groups and network ACLs that restrict traffic to and from the instances and the database, and IAM roles with the minimum permissions.

Section 8 of [docs/full_report.md](docs/full_report.md) traces each one to its resources and tests.

## Repository layout

```text
.
├── report.pdf      short summary report: read this first
├── versions.tf  providers.tf  backend.tf
├── main.tf  variables.tf  outputs.tf  terraform.tfvars
├── modules/
│   ├── network/    VPC, public, app and DB subnets in two AZs, internet and NAT gateways, route tables
│   ├── security/   security groups and network ACLs
│   ├── dns/        Route 53 hosted zone, both ACM certificates and their DNS validation
│   ├── database/   RDS for MySQL, its parameter group, error log group and password rotation schedule
│   ├── alb/        ALB, HTTPS listener and origin secret rule, target group, origin record
│   ├── compute/    instance role, WordPress keys secret, launch template, Auto Scaling group, CPU alarms
│   └── cdn/        CloudFront distribution, static files cache policy, www redirect, apex and www records
├── tests/          plan-time tests, the CloudFront Function test and the local Docker test
├── demo/           overlays from a teammate's partial demo without a domain (demo/README.md)
└── docs/           full design, plan and test report (full_report.md), system diagram, evidence, live-demo report
```

`main.tf` calls the seven modules and passes each module's outputs to the inputs of the same name. `terraform.tfvars` sets every root input; none of them is secret. Each module's README describes what it builds and why, with its inputs and outputs.

## Prerequisites

- Terraform 1.11 or newer. `.terraform.lock.hcl` pins the providers: hashicorp/aws 6.70.0 and hashicorp/random 3.9.1.
- For `terraform plan`, AWS credentials that can read the account. Read-only access is enough: the plan only looks up data that AWS manages, such as the CloudFront prefix list and managed policies, the Session Manager IAM policy and the latest Amazon Linux 2023 AMI.
- To deploy: see [Before the first deploy](#before-the-first-deploy).
- Optional: Node.js 21 or newer for the CloudFront Function test; bash, curl 7.84 or newer and Docker Engine 26 or newer for the local Docker test; TFLint and checkov for the static checks.

## Check and plan

From the repository root:

```bash
terraform init
terraform fmt -check -recursive
terraform validate
terraform test
node --test "tests/functions/*.test.cjs"
terraform plan
```

- `terraform test` plans each module, and the root with `terraform.tfvars`, against a mock AWS provider, so it needs no AWS credentials and creates nothing.
- `node --test` renders the cdn module's CloudFront Function with `terraform console` and runs it against sample requests. It needs `terraform` on the PATH, or `TERRAFORM` set to its path.
- `bash tests/integration/run.sh` runs the pieces of the compute module's user_data with Docker, without AWS. [tests/integration/README.md](tests/integration/README.md) lists what it proves and what it does not.
- TFLint: `tflint --init`, then `tflint --recursive --config "$(pwd)/.tflint.hcl"`. checkov: `checkov -d . --framework terraform`.

## Deploy

The committed `terraform.tfvars` is set for a short-lived deploy, such as a demonstration: deletion protection is off and deleting the database keeps no final snapshot, so one `terraform destroy` removes everything. For production, set `alb_deletion_protection` and `db_deletion_protection` to true and `db_skip_final_snapshot` to false.

The stack is billed by the hour while it runs (NAT gateways, a Multi-AZ database, the ALB and the instances), so destroy it when you are done.

### Before the first deploy

1. **Region.** Asia Pacific (Jakarta), ap-southeast-3, is an opt-in Region. In the AWS console, open the account menu, then **Account**, and under **AWS Regions** enable Jakarta if it is disabled. Enabling can take a few minutes.
2. **Credentials.** `terraform apply` needs credentials that can create every resource in the stack, such as an administrator of a sandbox account. A read-only profile can plan but not apply.
3. **A domain.** ACM issues certificates only for a domain whose DNS you control, so the placeholder `webschool.example` cannot be deployed. If you have none, register one, for example in the Route 53 console under **Registered domains**. The price depends on the top-level domain, and the registrant's email address must be verified. A subdomain of a domain you already have, such as `school.example.com`, works too. Without a domain, only the cut-down demonstration in [demo/README.md](demo/README.md) can run: no CloudFront or HTTPS, and WordPress only through a Session Manager tunnel.
4. **Tools for the WordPress installer.** The AWS CLI v2 and its [Session Manager plugin](https://docs.aws.amazon.com/systems-manager/latest/userguide/session-manager-working-with-install-plugin.html).

### Steps

1. Set `domain_name` in `terraform.tfvars` to your domain.
2. Point the domain at the hosted zone that Terraform manages. ACM validates the certificates through this zone, so the domain must point at it before the full apply.
   - **Registered with Route 53, in the same account.** Route 53 created a hosted zone when you registered the domain, and the domain already uses its name servers. Look up its ID with `aws route53 list-hosted-zones-by-name --dns-name <domain> --query "HostedZones[0].Id" --output text`, then import it: `terraform import module.dns.aws_route53_zone.this <ID>`, with only the part of the ID after `/hostedzone/`.
   - **Any other registrar, or a subdomain.** Create the zone on its own: `terraform apply -target=module.dns.aws_route53_zone.this`. Then set the domain's name servers at the registrar to the four that `terraform output name_servers` prints. For a subdomain, add an NS record with those four in the parent domain's DNS instead.
3. Run `terraform apply`. It can take 30 minutes or more, mostly for the Multi-AZ database and the CloudFront distribution.
   - In an account's first Auto Scaling group, the apply can stop with AccessDenied for `AWSServiceRoleForAutoScaling`, the role that AWS creates for Auto Scaling on first use; a teammate hit this once. Wait a minute and run `terraform apply` again. If the plan then replaces `module.compute.aws_autoscaling_group.this`, marked tainted, while its instance is healthy, first run `terraform untaint module.compute.aws_autoscaling_group.this`, so the instance is not replaced.
4. Run the WordPress installer through Session Manager, as below.
5. Open the site: `terraform output -raw website_url`.

After an apply, `terraform output` shows the site's address, the name servers for the registrar, the CloudFront distribution's ID and domain name, the ALB's DNS name, the Auto Scaling group's name, the database's endpoint and the ARN of its secret. The reference at the end lists them all.

### Install WordPress

WordPress's installer creates the admin account, so whoever finishes it first owns the site, and bots find new sites through the public Certificate Transparency logs within minutes. The instances therefore refuse the installer (HTTP 403) to every request that comes through CloudFront. Run it through a Session Manager tunnel to an instance instead; Session Manager encrypts the tunnel.

1. Find an instance of the group. It appears a few minutes after the apply:

   ```bash
   aws autoscaling describe-auto-scaling-groups --region ap-southeast-3 --auto-scaling-group-names "$(terraform output -raw asg_name)" --query "AutoScalingGroups[0].Instances[0].InstanceId" --output text
   ```

2. Open a tunnel from port 8080 on your machine to port 80 on that instance, and leave it running:

   ```bash
   aws ssm start-session --region ap-southeast-3 --target <instance ID> --document-name AWS-StartPortForwardingSession --parameters portNumber=80,localPortNumber=8080
   ```

3. Open `http://localhost:8080/wp-admin/install.php`, enter the site title, the admin user name, password and email, and select **Install WordPress**.
4. Close the tunnel with Ctrl+C, and log in at `https://<domain>/wp-login.php`.

### Media uploads

Uploaded images and files stay on the disk of the instance that received them; section 9 of [docs/full_report.md](docs/full_report.md) explains why. For a demonstration on one instance they last until that instance is replaced: by scaling in, by a failed health check, or by an apply that changes the launch template, which a new Amazon Linux AMI is enough to do (AWS publishes them every few weeks). Before any later apply, run `terraform plan`: if it changes `module.compute.aws_launch_template.this`, the uploads will be lost.

### Tear down

Run `terraform destroy`. With the committed values it removes everything; deleting the CloudFront distribution takes the longest. Secrets Manager keeps the WordPress keys secret for its 30-day recovery window before it deletes it. The domain registration is not part of the stack: it stays, and renews every year unless you turn off automatic renewal. If you imported the zone that Route 53 created, the domain stops resolving until you point it at a new zone.

## State

State is local, because the plan profile is read-only and cannot write the S3 lock file. For a short-lived deploy by one person, local state is enough: keep `terraform.tfstate` on the machine you deployed from until you have destroyed the stack, because Terraform needs it to delete what it created. For a team or for production, use the S3 backend that `backend.tf` holds, commented out, with encryption and S3-native locking. To switch: create the bucket, uncomment the block, then run `terraform init -migrate-state`.

The state holds the origin secret that CloudFront sends to the ALB, so keep it private: `.gitignore` keeps local state out of git, and the S3 backend encrypts it. The database password and the WordPress keys never reach the state: RDS keeps the password in Secrets Manager, and the keys go in through a write-only argument.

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
