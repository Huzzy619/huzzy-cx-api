"""Bringing customers in from a spreadsheet."""

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile

from apps.common.exceptions import ValidationError
from apps.customers.models import Customer, CustomerIdentifier, IdentityCheck
from apps.customers.services.file_import import import_customers, template_csv
from apps.identity.models import OrganisationMembership
from testkit import factories
from testkit.client import AuthenticatedTestAsyncClient

pytestmark = [pytest.mark.integration, pytest.mark.django_db]


async def _import(organisation, text, *, check_only=False, columns=None, raw=None):
    return await import_customers(
        organisation_id=organisation.pk,
        user_id="u1",
        content=raw if raw is not None else text.encode(),
        columns=columns,
        check_only=check_only,
    )


async def test_checking_saves_nothing_then_importing_does(organisation):
    text = (
        "Full name,Mobile,E-mail,Account number\n"
        "Ada Obi,08012345678,ada@example.com,AC-1\n"
        "Bola,2348099999999,,\n"
    )

    checked = await _import(organisation, text, check_only=True)
    assert checked["columns"] == {
        "phone": "Mobile",
        "name": "Full name",
        "email": "E-mail",
        "customer_number": "Account number",
    }

    assert (checked["new"], checked["updated"], checked["skipped"]) == (2, 0, 0)
    assert await Customer.objects.acount() == 0

    await _import(organisation, text)
    ada = await Customer.objects.aget(display_name="Ada Obi")
    assert (ada.email, ada.external_reference) == ("ada@example.com", "AC-1")
    numbers = {
        row.normalized_value
        async for row in CustomerIdentifier.objects.filter(organisation=organisation)
    }
    assert numbers == {"+2348012345678", "+2348099999999"}


async def test_importing_again_updates_and_never_clears(organisation):
    await _import(organisation, "phone,name,email\n+2348012345678,Ada,a@example.com\n")
    again = await _import(organisation, "phone,name,email\n+2348012345678,Ada Obi,\n")
    assert (again["new"], again["updated"]) == (0, 1)
    ada = await Customer.objects.aget()
    assert (ada.display_name, ada.email) == ("Ada Obi", "a@example.com")


async def test_bad_rows_are_left_out_with_a_reason(organisation):
    result = await _import(
        organisation,
        "phone,name,email\n"
        "12,=HYPERLINK(1),\n"
        "+2348012345678,Ada,\n"
        "+2348012345678,Ada again,\n"
        "+2348012345679,Bola,not-an-email\n"
        ",,\n",
    )

    assert (result["new"], result["skipped"]) == (1, 3)
    assert [row["line"] for row in result["problems"]] == [2, 4, 5]
    # A cell can't run as a formula when the file is opened again.
    assert "'=HYPERLINK(1)" in result["problem_file"]


async def test_the_example_row_is_never_imported(organisation):
    assert (await _import(organisation, template_csv()))["new"] == 0


async def test_files_from_excel(organisation):
    text = "Phone;Name\n+2348012345678;Zoë\n"
    result = await _import(organisation, "", raw=text.encode("cp1252"))
    assert result["new"] == 1
    assert (await Customer.objects.aget()).display_name == "Zoë"

    with pytest.raises(ValidationError, match="Excel file"):
        await _import(organisation, "", raw=b"PK\x03\x04")


async def test_a_column_can_be_chosen(organisation):
    text = "Line 1,Who\n+2348012345678,Ada\n"
    guessed = await _import(organisation, text, check_only=True)
    assert guessed["columns"]["phone"] == ""
    chosen = await _import(
        organisation, text, columns={"phone": "Line 1", "name": "Who"}
    )
    assert chosen["new"] == 1


async def test_the_same_number_in_another_workspace_is_separate(organisation):
    other = await factories.OrganisationFactory.create()
    await _import(other, "phone,name\n+2348012345678,Theirs\n")
    await _import(organisation, "phone,name\n+2348012345678,Ours\n")
    assert (await Customer.objects.aget(organisation=other)).display_name == "Theirs"


def _client(organisation, role):
    async def call(method, path, **params):
        user = await factories.UserFactory.create()
        membership = await factories.MembershipFactory.create(
            organisation=organisation, user=user, role=role
        )
        return await AuthenticatedTestAsyncClient().request(
            method,
            f"/api/v1/{organisation.id}/customers{path}",
            user_id=user.pk,
            organisation_id=organisation.id,
            role=role,
            membership_id=membership.pk,
            **params,
        )

    return call


async def test_the_routes(organisation):
    owner = _client(organisation, OrganisationMembership.Role.OWNER)
    guide = await owner("GET", "/import")
    assert guide.json()["columns"][0]["key"] == "phone"

    file = SimpleUploadedFile("people.csv", b"phone,name\n+2348012345678,Ada\n")
    done = await owner(
        "POST", "/import", data={"check_only": "false"}, FILES={"file": file}
    )
    assert done.status_code == 200, done.content
    assert done.json()["imported"] is True

    ada = await Customer.objects.aget()
    saved = await owner("PATCH", f"/{ada.pk}", json={"email": "ada@example.com"})
    assert saved.json()["email"] == "ada@example.com"
    assert saved.json()["display_name"] == "Ada"

    start = await owner("GET", "/identity-check")
    assert start.json() == {"method": "off", "chosen": False}
    chosen = await owner("PUT", "/identity-check", json={"method": "code"})
    assert chosen.json() == {"method": "code", "chosen": True}
    assert (await IdentityCheck.objects.aget()).method == "code"


async def test_only_people_who_can_edit_see_the_whole_email(organisation):
    ada = await factories.CustomerFactory.create(
        organisation=organisation, email="ada@example.com"
    )
    owner = _client(organisation, OrganisationMembership.Role.OWNER)
    agent = _client(organisation, OrganisationMembership.Role.AGENT)
    assert (await owner("GET", f"/{ada.pk}")).json()["email"] == "ada@example.com"
    assert (await agent("GET", f"/{ada.pk}")).json()["email"] == "ad•@example.com"
    [row] = (await owner("GET", "")).json()["items"]
    assert row["email"] == "ad•@example.com"


async def test_an_agent_cannot_change_these(organisation):
    agent = _client(organisation, OrganisationMembership.Role.AGENT)
    refused = await agent("PUT", "/identity-check", json={"method": "off"})
    assert refused.status_code == 403
