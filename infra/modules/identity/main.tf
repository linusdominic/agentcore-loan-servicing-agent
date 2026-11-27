# Who is calling. A Cognito user pool issues the tokens the runtime and the gateway
# verify. Two custom attributes carry what the Cedar policies read:
#
#   custom:role         borrower, servicing_rep or hardship_specialist
#   custom:borrower_id  the borrower a borrower-role user is
#
# Both are set by an administrator when the user is created. The app client is not
# allowed to write them, so a signed-in user cannot change their own role or
# borrower id. They appear in the ID token, which is the token callers present.

resource "aws_cognito_user_pool" "this" {
  name                = "${var.name_prefix}-users"
  deletion_protection = var.deletion_protection ? "ACTIVE" : "INACTIVE"
  mfa_configuration   = "OPTIONAL"

  software_token_mfa_configuration {
    enabled = true
  }

  admin_create_user_config {
    allow_admin_create_user_only = true
  }

  password_policy {
    minimum_length                   = 14
    require_lowercase                = true
    require_uppercase                = true
    require_numbers                  = true
    require_symbols                  = true
    temporary_password_validity_days = 3
  }

  account_recovery_setting {
    recovery_mechanism {
      name     = "verified_email"
      priority = 1
    }
  }

  schema {
    name                     = "role"
    attribute_data_type      = "String"
    mutable                  = true
    developer_only_attribute = false

    string_attribute_constraints {
      min_length = 1
      max_length = 32
    }
  }

  schema {
    name                     = "borrower_id"
    attribute_data_type      = "String"
    mutable                  = true
    developer_only_attribute = false

    string_attribute_constraints {
      min_length = 1
      max_length = 32
    }
  }

  tags = var.tags
}

resource "aws_cognito_user_pool_client" "agent" {
  name         = "${var.name_prefix}-agent-client"
  user_pool_id = aws_cognito_user_pool.this.id

  generate_secret = false
  explicit_auth_flows = concat(
    ["ALLOW_USER_SRP_AUTH", "ALLOW_REFRESH_TOKEN_AUTH"],
    var.allow_password_auth ? ["ALLOW_USER_PASSWORD_AUTH"] : [],
  )

  id_token_validity      = var.id_token_validity_minutes
  access_token_validity  = var.id_token_validity_minutes
  refresh_token_validity = 1

  token_validity_units {
    id_token      = "minutes"
    access_token  = "minutes"
    refresh_token = "days"
  }

  # Users can read their role and borrower id but cannot write them.
  read_attributes  = ["email", "custom:role", "custom:borrower_id"]
  write_attributes = ["email"]

  enable_token_revocation       = true
  prevent_user_existence_errors = "ENABLED"
}
