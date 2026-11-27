// A servicing representative may file a hardship request on a borrower's behalf.
permit (
  principal is AgentCore::OAuthUser,
  action == AgentCore::Action::"LoanWrite___request_hardship_plan",
  resource == AgentCore::Gateway::"{{gateway_arn}}"
)
when
{
  principal.hasTag("custom:role") &&
  principal.getTag("custom:role") == "servicing_rep"
};
