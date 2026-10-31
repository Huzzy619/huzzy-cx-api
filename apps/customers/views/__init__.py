"""Customer lookup routes for the control plane."""

from __future__ import annotations

from uuid import UUID

from django.shortcuts import get_object_or_404
from ninja import Router
from ninja.errors import HttpError

from apps.common.exceptions import KoraError
from apps.common.permissions import Permission
from apps.common.security import UniversalAuthBearer
from apps.customers.models import Customer
from apps.customers.schemas import CustomerCreate, CustomerRead
from apps.customers.services import create_customer
from apps.organisations.models import Organisation

router = Router(tags=["customers"], auth=UniversalAuthBearer())


@router.get("", response=list[CustomerRead])
def list_customers(request, q: str | None = None):
    request.auth.require(Permission.INTERACTIONS_READ)
    qs = Customer.objects.filter(organisation_id=request.auth.organisation_id)
    if q:
        qs = qs.filter(display_name__icontains=q)
    return qs.order_by("-created_at")[:100]


@router.post("", response={201: CustomerRead})
def post_customer(request, payload: CustomerCreate):
    request.auth.require(Permission.ORGANISATIONS_MANAGE)
    organisation = get_object_or_404(Organisation, pk=request.auth.organisation_id)
    try:
        customer = create_customer(
            organisation=organisation,
            display_name=payload.display_name,
            external_reference=payload.external_reference,
            phone=payload.phone,
        )
    except KoraError as exc:
        raise HttpError(exc.http_status, exc.message) from exc
    return 201, customer


@router.get("/{customer_id}", response=CustomerRead)
def get_customer(request, customer_id: UUID):
    request.auth.require(Permission.INTERACTIONS_READ)
    return get_object_or_404(
        Customer.objects.filter(organisation_id=request.auth.organisation_id),
        id=customer_id,
    )
