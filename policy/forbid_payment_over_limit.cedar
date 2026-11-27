// No payment above $5,000.00 through the agent, whoever asks and whatever other rule
// would allow it. A forbid wins over every permit.
forbid (
  principal,
  action == AgentCore::Action::"LoanWrite___schedule_payment",
  resource == AgentCore::Gateway::"{{gateway_arn}}"
)
when { context.input.amount_cents > 500000 };
