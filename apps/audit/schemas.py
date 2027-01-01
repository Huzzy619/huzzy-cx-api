"""Read schemas for organisation audit trails."""

from ninja import Field, Schema


class SecurityAuditEventRead(Schema):
    id: str
    action: str
    action_label: str
    actor_id: str
    actor_label: str
    resource_type: str
    resource_id: str
    ip_address: str | None = None
    created_at: str
    payload: dict = Field(default_factory=dict)

    @staticmethod
    def resolve_id(obj) -> str:
        return str(obj.id)

    @staticmethod
    def resolve_action_label(obj) -> str:
        try:
            return obj.get_action_display()
        except Exception:  # noqa: BLE001
            return str(obj.action).replace(".", " ").replace("_", " ").title()

    @staticmethod
    def resolve_actor_label(obj) -> str:
        label = getattr(obj, "_actor_label", None)
        if label:
            return label

        return obj.actor_id or "System"

    @staticmethod
    def resolve_ip_address(obj) -> str | None:
        return str(obj.ip_address) if obj.ip_address else None

    @staticmethod
    def resolve_created_at(obj) -> str:
        return obj.created_at.isoformat()

    @staticmethod
    def resolve_payload(obj) -> dict:
        return obj.payload or {}

    @staticmethod
    def resolve_resource_type(obj) -> str:
        return obj.resource_type or ""

    @staticmethod
    def resolve_resource_id(obj) -> str:
        return obj.resource_id or ""


class AuditEventRead(Schema):
    id: str
    action: str
    actor_type: str
    actor_id: str
    actor_label: str
    resource_type: str
    resource_id: str
    occurred_at: str
    metadata: dict = Field(default_factory=dict)

    @staticmethod
    def resolve_id(obj) -> str:
        return str(obj.id)

    @staticmethod
    def resolve_actor_label(obj) -> str:
        label = getattr(obj, "_actor_label", None)
        if label:
            return label
        if obj.actor_id:
            return obj.actor_id

        return obj.actor_type.replace("_", " ").title()

    @staticmethod
    def resolve_occurred_at(obj) -> str:
        return obj.occurred_at.isoformat()

    @staticmethod
    def resolve_metadata(obj) -> dict:
        return obj.metadata or {}

    @staticmethod
    def resolve_resource_id(obj) -> str:
        return obj.resource_id or ""


class SecurityAuditPage(Schema):
    items: list[SecurityAuditEventRead]
    count: int
    page: int
    page_size: int


class AuditEventPage(Schema):
    items: list[AuditEventRead]
    count: int
    page: int
    page_size: int
