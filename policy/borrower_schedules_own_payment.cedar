// A borrower may schedule a payment on their own loans, up to $5,000.00 per payment.
permit (
  principal is AgentCore::OAuthUser,
  action == AgentCore::Action::"LoanWrite___schedule_payment",
  resource == AgentCore::Gateway::"{{gateway_arn}}"
)
when
{
  principal.hasTag("custom:role") &&
  principal.getTag("custom:role") == "borrower" &&
  principal.hasTag("custom:borrower_id") &&
  context.input.borrower_id == principal.getTag("custom:borrower_id") &&
  context.input.amount_cents > 0 &&
  context.input.amount_cents <= 500000
};
