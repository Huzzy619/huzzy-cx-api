"""Read-only integration helpers used by the voice tool proxy.

MVP allows lookups only — no create/mutate paths here.
"""

from __future__ import annotations

from apps.integrations.models import SupportCase


async def get_support_case(
    *, organisation, customer, reference: str
) -> SupportCase | None:
    return await SupportCase.objects.filter(
        organisation=organisation,
        customer=customer,
        reference=reference,
    ).afirst()
