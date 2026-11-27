// Servicing representatives and hardship specialists may read any borrower's loans.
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
  (principal.getTag("custom:role") == "servicing_rep" ||
   principal.getTag("custom:role") == "hardship_specialist")
};
