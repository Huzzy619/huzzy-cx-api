"""HTTP lifecycle for BYO sources and knowledge catalog."""

import httpx
import pytest
import respx
from django.test import override_settings

from apps.identity.models import OrganisationMembership
from apps.integrations.models import KnowledgeDocument, KnowledgeSource, ToolDefinition
from apps.integrations.services.seed import load_demo_spec
from apps.voice_agents.providers import KnowledgeMatch
from apps.voice_agents.tools import _handle_knowledge
from testkit import factories
from testkit.client import AuthenticatedTestAsyncClient

pytestmark = pytest.mark.integration

MOCK = "http://mockoon:3001"


async def _member(organisation, role=OrganisationMembership.Role.OWNER):
    user = await factories.UserFactory.create()
    membership = await factories.MembershipFactory.create(
        organisation=organisation, user=user, role=role
    )
    client = AuthenticatedTestAsyncClient()

    async def call(method: str, path: str, **params):
        return await client.request(
            method,
            f"/api/v1/{organisation.id}/integrations{path}",
            user_id=user.pk,
            organisation_id=organisation.id,
            role=role,
            membership_id=membership.pk,
            **params,
        )

    return call


@override_settings(ENTERPRISE_MOCK_BASE_URL=MOCK, USE_ENTERPRISE_MOCK=True)
@pytest.mark.django_db
async def test_openapi_connect_propose_accept_rotate_delete(organisation):
    call = await _member(organisation)
    created = await call(
        "POST",
        "/sources/openapi",
        json={
            "name": "Bank API",
            "base_url": MOCK,
            "spec": load_demo_spec(),
            "auth_type": "none",
        },
    )

    assert created.status_code == 201, created.content
    source_id = created.json()["id"]

    with respx.mock:
        respx.get(f"{MOCK}/health").mock(
            return_value=httpx.Response(200, json={"ok": True})
        )
        tested = await call("POST", f"/sources/{source_id}/test")

    assert tested.status_code == 200, tested.content
    assert tested.json()["status"] == "connected"

    proposed = await call("POST", f"/sources/{source_id}/propose")
    assert proposed.status_code == 200, proposed.content
    tools = proposed.json()
    assert any(tool["name"] == "getTransaction" for tool in tools)

    txn = next(tool for tool in tools if tool["name"] == "getTransaction")
    accepted = await call("POST", f"/sources/{source_id}/tools/{txn['id']}/accept")
    assert accepted.status_code == 200
    assert accepted.json()["status"] == "enabled"

    high_risk = next(
        (
            tool
            for tool in tools
            if tool["action_tier"] == "high_risk" and tool["status"] == "proposed"
        ),
        None,
    )

    if high_risk is not None:
        refused = await call(
            "POST", f"/sources/{source_id}/tools/{high_risk['id']}/accept"
        )
        assert refused.status_code == 400

    rotated = await call(
        "POST",
        f"/sources/{source_id}/credentials",
        json={"auth_type": "bearer", "secret": {"token": "secret-token"}},
    )

    assert rotated.status_code == 200
    assert rotated.json()["status"] == "draft"
    assert rotated.json()["auth_type"] == "bearer"

    blocked = await call("DELETE", f"/sources/{source_id}")
    assert blocked.status_code == 400

    forced = await call("DELETE", f"/sources/{source_id}?force=true")
    assert forced.status_code == 204
    assert not await ToolDefinition.objects.filter(
        organisation=organisation, name="getTransaction"
    ).aexists()


@pytest.mark.django_db
async def test_agent_cannot_manage_sources(organisation):
    call = await _member(organisation, OrganisationMembership.Role.AGENT)
    listed = await call("GET", "/sources")
    assert listed.status_code == 403


@pytest.mark.django_db
async def test_knowledge_catalog_without_milvus(organisation):
    call = await _member(organisation)
    status = await call("GET", "/knowledge/status")
    assert status.status_code == 200, status.content
    assert status.json()["configured"] is False

    formats = await call("GET", "/knowledge/formats")
    assert formats.status_code == 200, formats.content
    payload = formats.json()
    assert payload["accept"]
    assert any(row["key"] == "pdf" for row in payload["formats"])

    created = await call(
        "POST",
        "/knowledge/sources",
        json={"name": "Policies", "description": "FAQs"},
    )

    assert created.status_code == 201, created.content
    source_id = created.json()["id"]

    doc = await call(
        "POST",
        f"/knowledge/sources/{source_id}/documents",
        json={
            "title": "Refund policy",
            "content": "Refunds are processed within 5 business days.",
        },
    )

    assert doc.status_code == 201, doc.content
    body = doc.json()
    assert body["status"] == "failed"
    assert body["last_error_class"] == "KnowledgeSearchNotConfigured"

    listed = await call("GET", f"/knowledge/sources/{source_id}/documents")
    assert listed.status_code == 200
    assert listed.json()["count"] == 1

    deleted = await call(
        "DELETE", f"/knowledge/sources/{source_id}/documents/{body['id']}"
    )
    assert deleted.status_code == 204
    assert not await KnowledgeDocument.objects.filter(pk=body["id"]).aexists()

    removed = await call("DELETE", f"/knowledge/sources/{source_id}")
    assert removed.status_code == 204
    assert not await KnowledgeSource.objects.filter(pk=source_id).aexists()


@pytest.mark.django_db
async def test_knowledge_upload_and_from_url(organisation, monkeypatch):
    from apps.integrations.services.knowledge import storage as knowledge_storage

    call = await _member(organisation)
    created = await call(
        "POST",
        "/knowledge/sources",
        json={"name": "Library", "description": "Docs"},
    )

    assert created.status_code == 201, created.content
    source_id = created.json()["id"]

    monkeypatch.setattr(
        knowledge_storage, "store_original", lambda **kwargs: "knowledge/object"
    )
    monkeypatch.setattr(knowledge_storage, "delete_original", lambda key: None)

    from django.core.files.uploadedfile import SimpleUploadedFile

    uploaded = await call(
        "POST",
        f"/knowledge/sources/{source_id}/documents/upload",
        FILES={
            "file": SimpleUploadedFile(
                "policy.md", b"# Policy\n", content_type="text/markdown"
            )
        },
        data={"title": "Policy MD"},
    )

    assert uploaded.status_code == 201, uploaded.content
    up_body = uploaded.json()
    assert up_body["title"] == "Policy MD"
    assert up_body["original_filename"] == "policy.md"
    assert up_body["status"] == "pending"
    assert up_body["last_error_class"] == ""

    from_url = await call(
        "POST",
        f"/knowledge/sources/{source_id}/documents/from-url",
        json={"url": "https://93.184.216.34/help.html", "title": "Help"},
    )

    assert from_url.status_code == 201, from_url.content
    url_body = from_url.json()
    assert url_body["title"] == "Help"
    assert url_body["status"] == "pending"
    assert url_body["source_url"] == "https://93.184.216.34/help.html"

    refused = await call(
        "POST",
        f"/knowledge/sources/{source_id}/documents/from-url",
        json={"url": "https://169.254.169.254/latest/meta-data/"},
    )

    assert refused.status_code == 400, refused.content

    monkeypatch.setattr(knowledge_storage, "store_original", lambda **kwargs: "")

    unstored = await call(
        "POST",
        f"/knowledge/sources/{source_id}/documents/upload",
        FILES={"file": SimpleUploadedFile("b.md", b"# B\n")},
    )

    assert unstored.status_code == 503, unstored.content

    listed = await call("GET", f"/knowledge/sources/{source_id}/documents")
    assert listed.status_code == 200
    assert listed.json()["count"] == 2

    deleted = await call(
        "DELETE",
        f"/knowledge/sources/{source_id}/documents/{up_body['id']}",
    )
    assert deleted.status_code == 204


@pytest.mark.django_db(transaction=True)  # the file is read after the commit
async def test_a_failed_document_can_be_tried_again(organisation, monkeypatch):
    from apps.integrations.models import KnowledgeDocument
    from apps.integrations.services.knowledge import ingest as knowledge_ingest

    sent = []
    monkeypatch.setattr(knowledge_ingest, "_enqueue_conversion", sent.append)
    call = await _member(organisation)
    created = await call("POST", "/knowledge/sources", json={"name": "Library"})
    source_id = created.json()["id"]

    async def failed(**fields):
        return await KnowledgeDocument.objects.acreate(
            organisation=organisation,
            source_id=source_id,
            title="Guide",
            status="failed",
            last_error_class="ConversionTimeout",
            **fields,
        )

    def retry(document):
        return call(
            "POST", f"/knowledge/sources/{source_id}/documents/{document.pk}/retry"
        )

    # An upload is read again from the stored original.
    upload = await failed(object_key="knowledge/a", conversion_task_id="old")
    again = await retry(upload)
    assert again.status_code == 200, again.content
    assert (again.json()["status"], again.json()["last_error_class"]) == ("pending", "")
    assert sent == [str(upload.pk)]
    await upload.arefresh_from_db()
    assert upload.conversion_task_id == ""  # or it would wait for the old attempt

    # Text we already have is only added to search again.
    pasted = await retry(await failed(content="Open 9 to 5."))
    assert pasted.status_code == 200 and len(sent) == 1

    refused = await retry(upload)  # already running
    assert refused.status_code == 400


@pytest.mark.django_db
async def test_knowledge_handler_scopes_by_source_id(organisation, interaction):
    class FakeProvider:
        async def search(self, *, organisation, query, limit=3, source_ids=None):
            return [
                KnowledgeMatch(
                    document_id="d1",
                    title="A",
                    snippet="one",
                    source_id="src-a",
                ),
                KnowledgeMatch(
                    document_id="d2",
                    title="B",
                    snippet="two",
                    source_id="src-b",
                ),
            ]

    session = await factories.VoiceSessionFactory.create(
        organisation=organisation,
        interaction=interaction,
    )
    version = session.voice_agent_version
    config = dict(version.config or {})
    config["knowledge_source_ids"] = ["src-a"]
    version.config = config
    await version.asave(update_fields=["config", "updated_at"])

    from apps.voice_agents import tools as voice_tools

    original = voice_tools.get_knowledge_provider
    voice_tools.get_knowledge_provider = lambda: FakeProvider()  # type: ignore[assignment]

    try:
        # Provider already filters; handler should pass source_ids through.
        # Use a provider that respects source_ids:
        class ScopedProvider:
            async def search(self, *, organisation, query, limit=3, source_ids=None):
                allowed = {str(sid) for sid in (source_ids or [])}

                rows = [
                    KnowledgeMatch(
                        document_id="d1",
                        title="A",
                        snippet="one",
                        source_id="src-a",
                    ),
                    KnowledgeMatch(
                        document_id="d2",
                        title="B",
                        snippet="two",
                        source_id="src-b",
                    ),
                ]

                if not allowed:
                    return rows

                return [row for row in rows if row.source_id in allowed]

        voice_tools.get_knowledge_provider = lambda: ScopedProvider()  # type: ignore[assignment]
        result = await _handle_knowledge(session=session, payload={"query": "refund"})
    finally:
        voice_tools.get_knowledge_provider = original

    assert [match["source_id"] for match in result["matches"]] == ["src-a"]
    assert [match["source_id"] for match in result["matches"]] == ["src-a"]
    assert [match["source_id"] for match in result["matches"]] == ["src-a"]


@override_settings(ENTERPRISE_MOCK_BASE_URL=MOCK, USE_ENTERPRISE_MOCK=True)
@pytest.mark.django_db
async def test_a_hand_set_classification_survives_rediscovery(organisation):
    from apps.actions.models import HighRiskActionDefinition

    call = await _member(organisation)
    created = await call(
        "POST",
        "/sources/openapi",
        json={
            "name": "Bank API",
            "base_url": MOCK,
            "spec": load_demo_spec(),
            "auth_type": "none",
        },
    )

    source_id = created.json()["id"]

    with respx.mock:
        respx.get(f"{MOCK}/health").mock(
            return_value=httpx.Response(200, json={"ok": True})
        )
        await call("POST", f"/sources/{source_id}/test")

    tools = (await call("POST", f"/sources/{source_id}/propose")).json()
    txn = next(tool for tool in tools if tool["name"] == "getTransaction")
    guessed = txn["requires_idv"]

    changed = await call(
        "PATCH",
        f"/sources/{source_id}/tools/{txn['id']}",
        json={"requires_idv": not guessed},
    )

    assert changed.status_code == 200, changed.content
    assert changed.json()["requires_idv"] is (not guessed)
    assert changed.json()["classification_locked"] is True

    again = (await call("POST", f"/sources/{source_id}/rediscover")).json()
    kept = next(tool for tool in again if tool["name"] == "getTransaction")
    assert kept["requires_idv"] is (not guessed)

    # High risk needs a linked action; the effective identity rule follows it.
    refused = await call(
        "PATCH",
        f"/sources/{source_id}/tools/{txn['id']}",
        json={"action_tier": "high_risk"},
    )

    assert refused.status_code == 200  # still proposed, so not yet enforced

    await HighRiskActionDefinition.objects.acreate(
        organisation=organisation,
        code="refund",
        maximum_amount=1000,
        requires_verified_customer=True,
        allow_ai_initiation=True,
    )

    linked = await call(
        "PATCH",
        f"/sources/{source_id}/tools/{txn['id']}",
        json={"hra_code": "refund", "requires_idv": False},
    )

    body = linked.json()
    assert body["action_tier"] == "high_risk" and body["requires_idv"] is False
    assert body["requires_verified_customer"] is True
