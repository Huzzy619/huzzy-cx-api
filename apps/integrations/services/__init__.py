"""Read-only integration helpers used by the voice tool proxy.

MVP allows lookups only — no create/mutate paths here.
"""

from apps.integrations.models import SupportCase


async def get_support_case(
    *, organisation, customer, reference: str
) -> SupportCase | None:
    return await SupportCase.objects.filter(
        organisation=organisation,
        customer=customer,
        # People read a reference out in groups: "482 157".
        reference__in={reference.strip(), "".join(reference.split())},
    ).afirst()
