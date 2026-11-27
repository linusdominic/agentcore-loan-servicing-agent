# AgentCore Memory. Short-term memory is the events of a session, scoped by actor id
# and session id. Long-term memory is one namespace per borrower, so a retrieval for
# one actor cannot return another actor's records. The runtime derives the actor id
# from the verified token (src/servicing/memory/namespace.py).

resource "aws_bedrockagentcore_memory" "this" {
  name                  = var.name
  description           = "Session events and borrower preferences for the loan-servicing agent"
  event_expiry_duration = var.event_expiry_days
  encryption_key_arn    = var.kms_key_arn
  tags                  = var.tags
}

resource "aws_bedrockagentcore_memory_strategy" "preferences" {
  count = var.enable_preference_strategy ? 1 : 0

  name                = "borrower_preferences"
  description         = "Preferences a borrower states, such as contact channel and payment day"
  memory_id           = aws_bedrockagentcore_memory.this.id
  type                = "USER_PREFERENCE"
  namespace_templates = [var.preferences_namespace_template]
}
