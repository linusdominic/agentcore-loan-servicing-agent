terraform {
  required_version = "~> 1.17"

  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 6.74"
    }
  }

  # Remote state with a lock object beside it. Create the bucket once, out of band
  # (versioned, SSE-KMS, public access blocked), then fill in the three names and run
  # `terraform init`.
  #
  # backend "s3" {
  #   bucket       = "<org>-terraform-state-<account-id>"
  #   key          = "loan-servicing-agent/<environment>/terraform.tfstate"
  #   region       = "us-east-1"
  #   encrypt      = true
  #   kms_key_id   = "alias/terraform-state"
  #   use_lockfile = true
  # }
}
