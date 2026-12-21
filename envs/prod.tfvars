# Production environment profile.
# Deletion protection is enabled on the ALB and RDS, and deleting the database
# takes a collision-free final snapshot (<name_prefix>-db-final-<hex>).
# Usage: terraform plan -var-file=envs/prod.tfvars

alb_deletion_protection = true # production: prevents accidental ALB deletion
app_subnet_cidrs        = ["10.0.11.0/24", "10.0.12.0/24"]
aws_region              = "ap-southeast-3" # Jakarta: closest to the schools' visitors, and the database, servers and backups stay in Indonesia
azs                     = ["ap-southeast-3a", "ap-southeast-3b"]
db_deletion_protection  = true  # production: prevents accidental RDS deletion
db_skip_final_snapshot  = false # production: takes a collision-free final snapshot when the database is deleted
db_subnet_cidrs         = ["10.0.21.0/24", "10.0.22.0/24"]
domain_name             = "webschool.example" # placeholder: set a domain you control before applying
environment             = "prod"
owner                   = "Example School Group"
project                 = "web-school"
public_subnet_cidrs     = ["10.0.1.0/24", "10.0.2.0/24"]
vpc_cidr                = "10.0.0.0/16"
wordpress_image         = "public.ecr.aws/docker/library/wordpress:7.1.3-php8.3-apache" # Docker's official image, mirrored on ECR Public
