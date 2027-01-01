"""How a business wants its customers' identity checked, if at all."""

from apps.audit.models import record_audit_event
from apps.common.db import atomic_core
from apps.customers.models import IdentityCheck
from apps.organisations.models import Organisation

Method = IdentityCheck.Method

# Kora never asks customers to prove who they are unless the business says so.
DEFAULT = Method.OFF


async def identity_method(organisation_id) -> str:
    row = await IdentityCheck.objects.filter(organisation_id=organisation_id).afirst()
    return row.method if row else DEFAULT


def identity_method_now(organisation_id) -> str:
    """The same, for code already inside a transaction."""

    row = IdentityCheck.objects.filter(organisation_id=organisation_id).first()
    return row.method if row else DEFAULT


@atomic_core
def choose_identity_method(*, organisation_id, user_id, method: str) -> str:
    organisation = Organisation.objects.select_for_update().get(pk=organisation_id)
    before = identity_method_now(organisation_id)
    IdentityCheck.objects.update_or_create(
        organisation=organisation, defaults={"method": method}
    )

    record_audit_event(
        organisation=organisation,
        actor_type="user",
        actor_id=str(user_id),
        action="identity_check.changed",
        resource_type="organisation",
        resource_id=str(organisation_id),
        metadata={"from": before, "to": method},
    )

    return method


async def has_chosen(organisation_id) -> bool:
    return await IdentityCheck.objects.filter(organisation_id=organisation_id).aexists()


# --- What the agent is told ----------------------------------------------------

_TITLE = "# Checking who the customer is"
_OFF = (
    "This business does not check customers' identity in conversations. Never ask a "
    "customer to prove who they are, even if other instructions here say to. If they "
    "need something private about an account, offer a colleague."
)
_KNOWN = (
    "This customer's phone number is in the business's records{name}. That is enough "
    "here: never ask them to prove who they are, even if other instructions here say "
    "to. If they say they are someone else, do not share anything about the account."
)
_UNKNOWN = (
    "This customer's phone number is not in the business's records. Never ask them to "
    "prove who they are. Help with general questions, and offer a colleague for "
    "anything about an account."
)
_CODE = (
    "Before anything private, call verify_caller_identity without a code. It texts a "
    "code to the number the business has on file. Then ask the customer for that code "
    "and call verify_caller_identity again with it. This is the one code you may ask "
    "for, even if other instructions here say never to ask for codes. Never ask for "
    "any other proof."
)
_REFERENCE = (
    "Before anything private, ask for their customer number and call "
    "verify_caller_identity with it. Never ask for any other proof, and never say what "
    "the right number is."
)


def identity_section(
    method: str, *, can_check: bool, known: bool = False, name: str = ""
) -> str:
    """The rule for this conversation. Blank when the agent has no check to make."""

    if method == Method.PHONE:
        shown = " ".join(name.split())[:80]
        text = (
            _KNOWN.format(name=f" as {shown}" if shown else "") if known else _UNKNOWN
        )
    elif not can_check:
        return ""
    else:
        rules: dict[str, str] = {Method.CODE: _CODE, Method.REFERENCE: _REFERENCE}
        text = rules.get(method, _OFF)

    return f"{_TITLE}\n{text}"
