// A borrower may file a hardship request for their own loans. Filing creates a pending
// request; it does not change the loan.
permit (
  principal is AgentCore::OAuthUser,
  action == AgentCore::Action::"LoanWrite___request_hardship_plan",
  resource == AgentCore::Gateway::"{{gateway_arn}}"
)
when
{
  principal.hasTag("custom:role") &&
  principal.getTag("custom:role") == "borrower" &&
  principal.hasTag("custom:borrower_id") &&
  context.input.borrower_id == principal.getTag("custom:borrower_id")
};
