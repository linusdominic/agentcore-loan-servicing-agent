# The Bedrock guardrail, generated from guardrail/guardrail.json. Nothing about what is
# masked or refused is written in this file: change the definition and both this
# guardrail and the local engine (src/servicing/guardrails/local.py) change with it.

locals {
  definition = jsondecode(file(var.definition_path))
}

resource "aws_bedrock_guardrail" "this" {
  name                      = "${var.name_prefix}-${local.definition.name}"
  description               = local.definition.description
  blocked_input_messaging   = local.definition.blocked_input_message
  blocked_outputs_messaging = local.definition.blocked_output_message
  kms_key_arn               = var.kms_key_arn

  sensitive_information_policy_config {
    dynamic "pii_entities_config" {
      for_each = local.definition.pii_entities

      content {
        type   = pii_entities_config.value.type
        action = pii_entities_config.value.action
      }
    }

    dynamic "regexes_config" {
      for_each = local.definition.regexes

      content {
        name        = regexes_config.value.name
        description = regexes_config.value.description
        pattern     = regexes_config.value.pattern
        action      = regexes_config.value.action
      }
    }
  }

  topic_policy_config {
    dynamic "topics_config" {
      for_each = local.definition.denied_topics

      content {
        name       = topics_config.value.name
        definition = topics_config.value.definition
        examples   = topics_config.value.examples
        type       = "DENY"
      }
    }
  }

  word_policy_config {
    dynamic "words_config" {
      for_each = local.definition.blocked_words

      content {
        text = words_config.value
      }
    }
  }

  tags = var.tags
}

# The runtime calls a numbered version, never DRAFT, so a change to the definition
# reaches production only through a new version and a new apply.
resource "aws_bedrock_guardrail_version" "this" {
  guardrail_arn = aws_bedrock_guardrail.this.guardrail_arn
  description   = "Built from guardrail/guardrail.json (sha256 ${substr(filesha256(var.definition_path), 0, 12)})"
}
