// Only a hardship specialist may approve a hardship request, and the approver recorded
// on the request must be the caller's own token subject.
permit (
  principal is AgentCore::OAuthUser,
  action == AgentCore::Action::"LoanWrite___approve_hardship_plan",
  resource == AgentCore::Gateway::"{{gateway_arn}}"
)
when
{
  principal.hasTag("custom:role") &&
  principal.getTag("custom:role") == "hardship_specialist" &&
  principal.hasTag("sub") &&
  context.input.approver_id == principal.getTag("sub")
};
