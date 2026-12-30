"""Permission catalog and role matrix (research auth spec)."""


class Permission:
    """Colon-style permission strings from the identity research spec."""

    ORGANISATIONS_READ = "organisations:read"
    ORGANISATIONS_MANAGE = "organisations:manage"
    WORKFORCE_READ = "workforce:read"
    WORKFORCE_MANAGE = "workforce:manage"
    PRESENCE_OVERRIDE = "presence:override"
    ROUTING_READ = "routing:read"
    ROUTING_MANAGE = "routing:manage"
    # Live supervisor floor: queues, people and conversations (S19).
    FLOOR_READ = "floor:read"
    # Server-side analytics (S27): fleet, reports, agent performance.
    ANALYTICS_READ = "analytics:read"
    INTERACTIONS_READ = "interactions:read"
    INTERACTIONS_ACTION = "interactions:action"
    INTERACTIONS_RECORD = "interactions:record"
    WORKFLOWS_READ = "workflows:read"
    WORKFLOWS_PUBLISH = "workflows:publish"
    WORKFLOWS_ARCHIVE = "workflows:archive"
    TOOLS_EXECUTE_READONLY = "tools:execute_readonly"
    TOOLS_EXECUTE_MUTATION = "tools:execute_mutation"
    APPROVALS_CREATE = "approvals:create"
    APPROVALS_DECIDE = "approvals:decide"
    AUDIT_READ = "audit:read"
    DEVELOPER_KEYS_MANAGE = "developer:keys:manage"
    WEBHOOKS_MANAGE = "webhooks:manage"

    # Domain extensions for existing control-plane surfaces
    CAMPAIGNS_READ = "campaigns:read"
    CAMPAIGNS_EDIT = "campaigns:edit"
    CAMPAIGNS_APPROVE = "campaigns:approve"
    CAMPAIGNS_RUN = "campaigns:run"
    SUPPRESSION_MAINTAIN = "suppression:maintain"
    CALLBACKS_READ = "callbacks:read"
    CALLBACKS_CREATE = "callbacks:create"
    VOICE_AGENTS_READ = "voice_agents:read"
    VOICE_AGENTS_EDIT = "voice_agents:edit"
    VOICE_AGENTS_PUBLISH = "voice_agents:publish"
    INTERACTIONS_DISPOSITION = "interactions:disposition"
    INTERACTIONS_TRANSFER = "interactions:transfer"
    SUMMARIES_REVIEW = "summaries:review"
    BILLING_READ = "billing:read"
    BILLING_TOP_UP = "billing:top_up"
    BILLING_MANAGE = "billing:manage"
    # Ask Kora: the AG-UI endpoint and assistant routes (ASK-SEC-15).
    ASSISTANT_USE = "assistant:use"
    # Daily AI insights: their settings, owner and admin only (AK10).
    INSIGHTS_CONFIGURE = "insights:configure"

    # Compatibility aliases used by older call sites during cutover
    INTERACTIONS_READ_ASSIGNED = INTERACTIONS_ACTION
    INTERACTIONS_READ_QUEUE = INTERACTIONS_READ
    INTERACTIONS_END = INTERACTIONS_ACTION
    RECORDINGS_READ = INTERACTIONS_RECORD
    TRANSCRIPTS_READ = INTERACTIONS_RECORD
    QUEUES_CONFIGURE = ROUTING_MANAGE
    WORKFLOWS_EDIT = WORKFLOWS_READ
    TOOLS_EXECUTE_READ = TOOLS_EXECUTE_READONLY
    TOOLS_EXECUTE_WRITE = TOOLS_EXECUTE_MUTATION
    TOOLS_APPROVE_SENSITIVE = APPROVALS_DECIDE
    REPORTS_EXPORT = AUDIT_READ


ROLE_PERMISSIONS: dict[str, frozenset[str]] = {
    "owner": frozenset(
        {
            Permission.ANALYTICS_READ,
            Permission.FLOOR_READ,
            Permission.ORGANISATIONS_READ,
            Permission.ORGANISATIONS_MANAGE,
            Permission.WORKFORCE_READ,
            Permission.WORKFORCE_MANAGE,
            Permission.PRESENCE_OVERRIDE,
            Permission.ROUTING_READ,
            Permission.ROUTING_MANAGE,
            Permission.INTERACTIONS_READ,
            Permission.INTERACTIONS_ACTION,
            Permission.INTERACTIONS_RECORD,
            Permission.INTERACTIONS_DISPOSITION,
            Permission.INTERACTIONS_TRANSFER,
            Permission.WORKFLOWS_READ,
            Permission.WORKFLOWS_PUBLISH,
            Permission.WORKFLOWS_ARCHIVE,
            Permission.TOOLS_EXECUTE_READONLY,
            Permission.TOOLS_EXECUTE_MUTATION,
            Permission.APPROVALS_CREATE,
            Permission.APPROVALS_DECIDE,
            Permission.AUDIT_READ,
            Permission.DEVELOPER_KEYS_MANAGE,
            Permission.WEBHOOKS_MANAGE,
            Permission.CAMPAIGNS_READ,
            Permission.CAMPAIGNS_EDIT,
            Permission.CAMPAIGNS_APPROVE,
            Permission.CAMPAIGNS_RUN,
            Permission.SUPPRESSION_MAINTAIN,
            Permission.CALLBACKS_READ,
            Permission.CALLBACKS_CREATE,
            Permission.VOICE_AGENTS_READ,
            Permission.VOICE_AGENTS_EDIT,
            Permission.VOICE_AGENTS_PUBLISH,
            Permission.SUMMARIES_REVIEW,
            Permission.BILLING_READ,
            Permission.BILLING_TOP_UP,
            Permission.BILLING_MANAGE,
            Permission.INSIGHTS_CONFIGURE,
        }
    ),
    "admin": frozenset(
        {
            Permission.ANALYTICS_READ,
            Permission.ORGANISATIONS_READ,
            Permission.WORKFORCE_READ,
            Permission.WORKFORCE_MANAGE,
            Permission.PRESENCE_OVERRIDE,
            Permission.ROUTING_READ,
            Permission.ROUTING_MANAGE,
            Permission.INTERACTIONS_READ,
            Permission.INTERACTIONS_ACTION,
            Permission.INTERACTIONS_RECORD,
            Permission.INTERACTIONS_DISPOSITION,
            Permission.INTERACTIONS_TRANSFER,
            Permission.WORKFLOWS_READ,
            Permission.WORKFLOWS_PUBLISH,
            Permission.WORKFLOWS_ARCHIVE,
            Permission.TOOLS_EXECUTE_READONLY,
            Permission.TOOLS_EXECUTE_MUTATION,
            Permission.APPROVALS_CREATE,
            Permission.AUDIT_READ,
            Permission.DEVELOPER_KEYS_MANAGE,
            Permission.WEBHOOKS_MANAGE,
            Permission.CAMPAIGNS_READ,
            Permission.CAMPAIGNS_EDIT,
            Permission.CAMPAIGNS_APPROVE,
            Permission.CAMPAIGNS_RUN,
            Permission.SUPPRESSION_MAINTAIN,
            Permission.CALLBACKS_READ,
            Permission.CALLBACKS_CREATE,
            Permission.VOICE_AGENTS_READ,
            Permission.VOICE_AGENTS_EDIT,
            Permission.VOICE_AGENTS_PUBLISH,
            Permission.SUMMARIES_REVIEW,
            Permission.BILLING_READ,
            Permission.INSIGHTS_CONFIGURE,
        }
    ),
    "supervisor": frozenset(
        {
            Permission.ANALYTICS_READ,
            Permission.FLOOR_READ,
            Permission.ORGANISATIONS_READ,
            Permission.WORKFORCE_READ,
            Permission.PRESENCE_OVERRIDE,
            Permission.ROUTING_READ,
            Permission.INTERACTIONS_READ,
            Permission.INTERACTIONS_ACTION,
            Permission.INTERACTIONS_RECORD,
            Permission.INTERACTIONS_DISPOSITION,
            Permission.INTERACTIONS_TRANSFER,
            Permission.WORKFLOWS_READ,
            Permission.TOOLS_EXECUTE_READONLY,
            Permission.TOOLS_EXECUTE_MUTATION,
            Permission.APPROVALS_CREATE,
            Permission.APPROVALS_DECIDE,
            Permission.AUDIT_READ,
            Permission.CAMPAIGNS_READ,
            Permission.CAMPAIGNS_RUN,
            Permission.CALLBACKS_READ,
            Permission.CALLBACKS_CREATE,
            Permission.VOICE_AGENTS_READ,
            Permission.SUMMARIES_REVIEW,
        }
    ),
    "agent": frozenset(
        {
            Permission.ORGANISATIONS_READ,
            Permission.WORKFORCE_READ,
            Permission.ROUTING_READ,
            Permission.INTERACTIONS_READ,
            Permission.INTERACTIONS_ACTION,
            Permission.INTERACTIONS_DISPOSITION,
            Permission.INTERACTIONS_TRANSFER,
            Permission.TOOLS_EXECUTE_READONLY,
            Permission.CALLBACKS_READ,
            Permission.CALLBACKS_CREATE,
        }
    ),
    "qa": frozenset(
        {
            Permission.ANALYTICS_READ,
            Permission.FLOOR_READ,
            Permission.ORGANISATIONS_READ,
            Permission.WORKFORCE_READ,
            Permission.INTERACTIONS_READ,
            Permission.INTERACTIONS_RECORD,
            Permission.AUDIT_READ,
            Permission.CAMPAIGNS_READ,
            Permission.SUPPRESSION_MAINTAIN,
            Permission.CALLBACKS_READ,
            Permission.SUMMARIES_REVIEW,
        }
    ),
    "finance": frozenset(
        {
            Permission.ORGANISATIONS_READ,
            Permission.APPROVALS_DECIDE,
            Permission.AUDIT_READ,
            Permission.BILLING_READ,
            Permission.BILLING_TOP_UP,
            Permission.BILLING_MANAGE,
        }
    ),
}

# Every role may use Ask Kora (ASK-SEC-15). What it can see still follows the
# role's other permissions.
ROLE_PERMISSIONS = {
    role: permissions | {Permission.ASSISTANT_USE}
    for role, permissions in ROLE_PERMISSIONS.items()
}


def permissions_for_role(role: str | None) -> frozenset[str]:
    if not role:
        return frozenset()
    return ROLE_PERMISSIONS.get(str(role), frozenset())
