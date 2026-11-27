// A borrower may read loans, payment history and payoff quotes, but only for the
// borrower id in their own token. The id in the tool input comes from the model; this
// rule is what makes it trustworthy.
permit (
  principal is AgentCore::OAuthUser,
  action in
    [AgentCore::Action::"LoanRead___list_loans",
     AgentCore::Action::"LoanRead___get_loan",
     AgentCore::Action::"LoanRead___get_payment_history",
     AgentCore::Action::"LoanRead___quote_payoff"],
  resource == AgentCore::Gateway::"{{gateway_arn}}"
)
when
{
  principal.hasTag("custom:role") &&
  principal.getTag("custom:role") == "borrower" &&
  principal.hasTag("custom:borrower_id") &&
  context.input.borrower_id == principal.getTag("custom:borrower_id")
};
