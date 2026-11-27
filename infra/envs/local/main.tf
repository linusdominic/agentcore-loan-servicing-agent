# Emulator root. It applies the same data, tools, identity and memory modules as
# envs/aws. The services the emulator does not host (AgentCore Runtime, Gateway and
# Policy, Bedrock Guardrails) run from this repository instead, started by
# docker-compose.yml with the outputs of this root; see the README.

locals {
  name_prefix = "loan-servicing-local"
}

module "data" {
  source = "../../modules/data"

  name_prefix = local.name_prefix

  # Throwaway environment: everything can be destroyed at once.
  deletion_protection      = false
  kms_deletion_window_days = 7
}

module "tools" {
  source = "../../modules/tools"

  name_prefix  = local.name_prefix
  package_path = "${var.build_dir}/tools.zip"
  architecture = var.lambda_architecture
  table_names  = module.data.table_names
  table_arns   = module.data.table_arns
  kms_key_arn  = module.data.kms_key_arn

  log_retention_days = 7
  # The emulator has no X-Ray.
  tracing_mode = "PassThrough"
}

module "identity" {
  source = "../../modules/identity"

  name_prefix         = local.name_prefix
  deletion_protection = false

  # The shortest lifetime Cognito allows, so the evaluation suite can present a token
  # that has really expired. envs/aws uses the module default.
  id_token_validity_minutes = 5
  # The seed and evaluation tools sign test users in with a password.
  allow_password_auth = true
}

# A second app client on the same pool. Its tokens are signed by the right issuer but
# carry an audience the stack does not accept. Exists only in this root, for the
# wrong-audience evaluation case.
resource "aws_cognito_user_pool_client" "other_application" {
  name                = "${local.name_prefix}-other-application"
  user_pool_id        = module.identity.user_pool_id
  explicit_auth_flows = ["ALLOW_USER_PASSWORD_AUTH", "ALLOW_REFRESH_TOKEN_AUTH"]
  read_attributes     = ["email", "custom:role", "custom:borrower_id"]
  write_attributes    = ["email"]
}

module "memory" {
  source = "../../modules/memory"

  name              = "loan_servicing_local"
  event_expiry_days = 7

  # The emulator stores memory events but does not run extraction strategies, so
  # long-term preferences use the DynamoDB records table here.
  enable_preference_strategy = false
}
