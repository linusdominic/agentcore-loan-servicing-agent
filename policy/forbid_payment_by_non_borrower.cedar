// Only the borrower can move the borrower's money. Staff roles cannot schedule payments
// through the agent, even if a later permit is written too broadly.
forbid (
  principal,
  action == AgentCore::Action::"LoanWrite___schedule_payment",
  resource == AgentCore::Gateway::"{{gateway_arn}}"
)
unless
{
  principal.hasTag("custom:role") && principal.getTag("custom:role") == "borrower"
};
