# The production environment. It applies the same data, tools, identity and memory
# modules as envs/local and adds what only AWS hosts: the Bedrock guardrail and the
# AgentCore runtime, gateway and policy engine.
#
# Three directories at the repository root are read here and by the local stack, so
# each rule exists once: policy/ (Cedar), toolspec/ (tool schemas) and
# guardrail/guardrail.json. tests/unit/test_single_source.py holds that property.

locals {
  name_prefix = "loan-servicing-${var.environment}"
}

module "data" {
  source = "../../modules/data"

  name_prefix = local.name_prefix
}

module "tools" {
  source = "../../modules/tools"

  name_prefix  = local.name_prefix
  package_path = "${var.build_dir}/tools.zip"
  architecture = var.lambda_architecture
  table_names  = module.data.table_names
  table_arns   = module.data.table_arns
  kms_key_arn  = module.data.kms_key_arn
}

module "identity" {
  source = "../../modules/identity"

  name_prefix = local.name_prefix
}

module "memory" {
  source = "../../modules/memory"

  name        = "loan_servicing_${var.environment}"
  kms_key_arn = module.data.kms_key_arn
}

module "guardrail" {
  source = "../../modules/guardrail"

  name_prefix     = local.name_prefix
  definition_path = "${path.root}/../../../guardrail/guardrail.json"
  kms_key_arn     = module.data.kms_key_arn
}

module "agentcore" {
  source = "../../modules/agentcore"

  name_prefix = local.name_prefix
  image_tag   = var.image_tag
  kms_key_arn = module.data.kms_key_arn

  # One identity provider for the runtime and the gateway. A token the runtime accepts
  # is the token the gateway sees.
  oidc_discovery_url     = module.identity.discovery_url
  oidc_allowed_audiences = [module.identity.client_id]

  policy_dir         = "${path.root}/../../../policy"
  toolspec_dir       = "${path.root}/../../../toolspec"
  policy_engine_mode = var.policy_engine_mode

  # Target name => function. The names are the file names in toolspec/ and the prefix of
  # every tool name the policies mention.
  target_function_arns = {
    LoanRead  = module.tools.function_arns["read"]
    LoanWrite = module.tools.function_arns["write"]
  }

  bedrock_model_id   = var.bedrock_model_id
  bedrock_model_arns = var.bedrock_model_arns
  guardrail_id       = module.guardrail.guardrail_id
  guardrail_arn      = module.guardrail.guardrail_arn
  guardrail_version  = module.guardrail.guardrail_version
  memory_id          = module.memory.memory_id
  memory_arn         = module.memory.memory_arn
  audit_table_name   = module.data.table_names["audit"]
  audit_table_arn    = module.data.table_arns["audit"]
  otlp_endpoint      = var.otlp_endpoint
}

module "observability" {
  source = "../../modules/observability"

  name_prefix           = local.name_prefix
  function_names        = module.tools.function_names
  table_names           = module.data.table_names
  kms_key_arn           = module.data.kms_key_arn
  alert_email_addresses = var.alert_email_addresses
}
