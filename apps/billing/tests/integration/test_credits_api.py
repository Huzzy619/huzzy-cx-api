"""Billing endpoints, and wallet locking under concurrent debits."""

from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor

import pytest
from asgiref.sync import async_to_sync
from django.db import connections
from django.test import override_settings

from apps.billing.models import CreditLedgerEntry, OrgCreditWallet
from apps.billing.services.credits import hold_credits, top_up_credits
from apps.common.exceptions import InsufficientCreditsError
from apps.identity.models import OrganisationMembership
from testkit import factories
from testkit.client import AuthenticatedTestAsyncClient

pytestmark = pytest.mark.integration


async def _member(organisation, role) -> AuthenticatedTestAsyncClient:
    user = await factories.UserFactory.create()
    membership = await factories.MembershipFactory.create(
        organisation=organisation, user=user, role=role
    )
    client = AuthenticatedTestAsyncClient()

    async def call(method: str, path: str, **params):
        return await client.request(
            method,
            f"/api/v1/{organisation.id}/billing{path}",
            user_id=user.pk,
            organisation_id=organisation.id,
            role=role,
            membership_id=membership.pk,
            **params,
        )

    return call


@pytest.mark.django_db
async def test_owner_reads_credits_and_status(organisation):
    await top_up_credits(organisation=organisation, amount=30, idempotency_key="g")
    call = await _member(organisation, OrganisationMembership.Role.OWNER)

    credits = await call("GET", "/credits")
    assert credits.status_code == 200, credits.content
    assert credits.json()["balance"] == 30
    assert credits.json()["lago_linked"] is False

    status = await call("GET", "/status")
    assert status.status_code == 200
    assert status.json()["balance"] == 30


@pytest.mark.django_db
@override_settings(DEBUG=True, LAGO_API_URL="", LAGO_API_KEY="")
async def test_owner_dev_top_up(organisation):
    call = await _member(organisation, OrganisationMembership.Role.OWNER)
    response = await call(
        "POST", "/credits/top-up", json={"amount": 40, "idempotency_key": "dev-1"}
    )
    assert response.status_code == 200, response.content
    assert response.json()["balance"] == 40
    assert response.json()["dev_grant_allowed"] is True


@pytest.mark.django_db
@override_settings(DEBUG=False, LAGO_API_URL="", LAGO_API_KEY="")
async def test_top_up_without_lago_is_a_client_error(organisation):
    call = await _member(organisation, OrganisationMembership.Role.OWNER)
    response = await call(
        "POST", "/credits/top-up", json={"amount": 40, "idempotency_key": "dev-1"}
    )
    assert response.status_code == 400


@pytest.mark.django_db
async def test_roles_without_billing_permissions_are_refused(organisation):
    agent = await _member(organisation, OrganisationMembership.Role.AGENT)
    assert (await agent("GET", "/credits")).status_code == 403

    admin = await _member(organisation, OrganisationMembership.Role.ADMIN)
    assert (await admin("GET", "/credits")).status_code == 200
    refused = await admin(
        "POST", "/credits/top-up", json={"amount": 5, "idempotency_key": "x"}
    )
    assert refused.status_code == 403


@pytest.mark.django_db
async def test_foreign_organisation_path_is_hidden(organisation):
    other = await factories.OrganisationFactory.create()
    user = await factories.UserFactory.create()
    membership = await factories.MembershipFactory.create(
        organisation=other, user=user, role=OrganisationMembership.Role.OWNER
    )
    response = await AuthenticatedTestAsyncClient().get(
        f"/api/v1/{organisation.id}/billing/credits",
        user_id=user.pk,
        organisation_id=other.id,
        role=OrganisationMembership.Role.OWNER,
        membership_id=membership.pk,
    )
    assert response.status_code == 404


def _race(*calls) -> list[object]:
    barrier = threading.Barrier(len(calls))

    def run(call):
        barrier.wait()
        try:
            return call()
        except Exception as exc:  # noqa: BLE001
            return exc
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=len(calls)) as pool:
        return list(pool.map(run, calls))


def _hold(organisation, amount: int, key: str):
    return lambda: async_to_sync(hold_credits)(
        organisation=organisation,
        amount=amount,
        idempotency_key=key,
        ref_type="cloud_simulation_run",
        ref_id=key,
    )


@pytest.mark.django_db(transaction=True)
def test_concurrent_debits_cannot_overdraw_the_wallet():
    organisation = async_to_sync(factories.OrganisationFactory.create)()
    async_to_sync(top_up_credits)(
        organisation=organisation, amount=100, idempotency_key="seed"
    )

    results = _race(_hold(organisation, 60, "a"), _hold(organisation, 60, "b"))

    held = [r for r in results if isinstance(r, CreditLedgerEntry)]
    refused = [r for r in results if isinstance(r, InsufficientCreditsError)]
    assert len(held) == 1 and len(refused) == 1, results
    assert OrgCreditWallet.objects.get(organisation=organisation).balance == 40


@pytest.mark.django_db(transaction=True)
def test_concurrent_holds_with_one_key_debit_once():
    organisation = async_to_sync(factories.OrganisationFactory.create)()
    async_to_sync(top_up_credits)(
        organisation=organisation, amount=100, idempotency_key="seed"
    )

    results = _race(_hold(organisation, 30, "same"), _hold(organisation, 30, "same"))

    assert all(isinstance(r, CreditLedgerEntry) for r in results), results
    assert results[0].pk == results[1].pk
    assert OrgCreditWallet.objects.get(organisation=organisation).balance == 70
