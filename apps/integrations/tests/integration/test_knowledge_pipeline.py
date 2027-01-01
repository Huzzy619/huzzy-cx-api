"""Uploads and URL imports are converted in the background by docling-serve."""

from datetime import timedelta
from unittest.mock import patch

import pytest
from asgiref.sync import async_to_sync, sync_to_async
from django.utils import timezone

from apps.common.exceptions import ServiceUnavailableError, ValidationError
from apps.integrations.models import KnowledgeDocument, KnowledgeSource
from apps.integrations.services.knowledge import conversion as knowledge_conversion
from apps.integrations.services.knowledge import ingest as knowledge_ingest
from apps.integrations.services.knowledge import storage as knowledge_storage
from apps.integrations.services.knowledge.docling_client import (
    DoclingBusy,
    DoclingNotConfigured,
    DoclingRejected,
    DoclingTaskLost,
    DoclingUnavailable,
)
from apps.integrations.services.knowledge.fetch import (
    FetchBlocked,
    FetchedDocument,
    FetchFailed,
    FileTooLarge,
)
from workers import knowledge_tasks

pytestmark = [pytest.mark.integration, pytest.mark.django_db]

Status = KnowledgeDocument.Status


class FakeDocling:
    """Scripted answers. An exception in a slot is raised."""

    def __init__(self, *, submit="task-1", states=("success",), result="# Converted"):
        self.submit_answer = submit
        self.states = list(states)
        self.result_answer = result
        self.submitted: list[tuple[str, bytes]] = []
        self.on_result = None

    @staticmethod
    def _answer(value):
        if isinstance(value, BaseException):
            raise value
        return value

    async def submit(self, *, filename, data, fmt):
        self.submitted.append((filename, data))
        return self._answer(self.submit_answer)

    async def status(self, task_id):
        state = self.states.pop(0) if len(self.states) > 1 else self.states[0]
        return self._answer(state)

    async def result(self, task_id):
        if self.on_result:
            await self.on_result()
        return self._answer(self.result_answer)


class FakeStorage:
    def __init__(self):
        self.objects: dict[str, bytes] = {}
        self.available = True

    def store(self, *, document_id, data, **kwargs):
        if not self.available:
            return ""

        key = f"knowledge/{document_id}"
        self.objects[key] = data

        return key

    def read(self, key):
        if key not in self.objects:
            raise knowledge_storage.StorageError("missing")
        return self.objects[key]

    def delete(self, key):
        self.objects.pop(key, None)


class FakeStore:
    def __init__(self):
        self.vectors: set[str] = set()

    def upsert_chunks(self, rows):
        self.vectors.update(row["document_id"] for row in rows)

    def delete_document(self, *, organisation_id, document_id):
        self.vectors.discard(document_id)

    def delete_source(self, *, organisation_id, source_id):
        self.vectors.clear()


class FakeEmbedder:
    def __init__(self):
        self.during_embed = None

    async def embed_many(self, chunks):
        if self.during_embed:
            await self.during_embed()
        return [[0.0, 1.0] for _ in chunks]


@pytest.fixture
def storage(monkeypatch):
    fake = FakeStorage()
    monkeypatch.setattr(knowledge_storage, "store_original", fake.store)
    monkeypatch.setattr(knowledge_storage, "read_original", fake.read)
    monkeypatch.setattr(knowledge_storage, "delete_original", fake.delete)

    return fake


@pytest.fixture
def docling(monkeypatch):
    fake = FakeDocling()
    monkeypatch.setattr(knowledge_conversion, "build_docling_client", lambda: fake)
    return fake


@pytest.fixture
def search(monkeypatch):
    store, embedder = FakeStore(), FakeEmbedder()
    monkeypatch.setattr(knowledge_ingest, "knowledge_search_configured", lambda: True)
    monkeypatch.setattr(knowledge_ingest, "build_vector_store", lambda: store)
    monkeypatch.setattr(knowledge_ingest, "build_embedding_client", lambda: embedder)

    return store, embedder


@pytest.fixture
def scheduled():
    """Eager Celery ignores countdowns, so record what would be scheduled."""

    with (
        patch.object(knowledge_tasks.convert_knowledge_document, "apply_async") as c,
        patch.object(knowledge_tasks.poll_knowledge_conversion, "apply_async") as p,
    ):
        yield {"convert": c, "poll": p}


@pytest.fixture
def source(organisation):
    return KnowledgeSource.objects.create(organisation=organisation, name="Library")


async def _upload(source, *, filename="policy.pdf", data=b"%PDF-1.4 body"):
    return await knowledge_ingest.ingest_uploaded_document(
        organisation_id=source.organisation_id,
        source_id=source.id,
        title="",
        filename=filename,
        content_type="",
        data=data,
    )


async def _convert(document, attempt=0):
    await sync_to_async(knowledge_tasks.convert_knowledge_document)(
        str(document.id), attempt
    )


async def _poll(document, task_id="task-1", delay=5, attempt=0):
    await sync_to_async(knowledge_tasks.poll_knowledge_conversion)(
        str(document.id), task_id, delay, attempt
    )


async def _fresh(document):
    return await KnowledgeDocument.objects.aget(pk=document.pk)


async def test_upload_answers_pending_and_the_tasks_finish_it(
    source, storage, docling, search, scheduled
):
    store, _ = search
    document = await _upload(source)
    assert (document.status, document.content) == (Status.PENDING, "")
    assert storage.objects[document.object_key] == b"%PDF-1.4 body"
    assert docling.submitted == []

    await _convert(document)
    assert docling.submitted == [("policy.pdf", b"%PDF-1.4 body")]
    assert scheduled["poll"].call_args.kwargs == {
        "args": [str(document.id), "task-1", 5, 0],
        "countdown": 5,
    }

    await _poll(document)
    document = await _fresh(document)
    assert document.status == Status.INDEXED
    assert document.content == "# Converted"
    assert len(document.content_hash) == 64
    assert store.vectors == {str(document.id)}


def test_upload_enqueues_only_after_the_row_is_committed(
    source, storage, django_capture_on_commit_callbacks
):
    with patch.object(knowledge_tasks.convert_knowledge_document, "delay") as delay:
        with django_capture_on_commit_callbacks(execute=False) as callbacks:
            document = async_to_sync(_upload)(source)

        delay.assert_not_called()

        for callback in callbacks:
            callback()

    delay.assert_called_once_with(str(document.id))


def test_a_broker_outage_does_not_fail_the_upload(
    source, storage, django_capture_on_commit_callbacks
):
    with patch.object(
        knowledge_tasks.convert_knowledge_document,
        "delay",
        side_effect=OSError("broker down"),
    ):
        with django_capture_on_commit_callbacks(execute=True):
            document = async_to_sync(_upload)(source)

    assert document.status == Status.PENDING


@pytest.mark.parametrize(
    ("filename", "data", "message"),
    [
        ("a.pdf", b"", "empty"),
        ("a.pdf", b"x" * (10 * 1024 * 1024 + 1), "10 MB"),
        ("a.exe", b"x", "Unsupported"),
    ],
)
async def test_upload_is_validated_in_the_request(
    source, storage, filename, data, message
):
    with pytest.raises(ValidationError, match=message):
        await _upload(source, filename=filename, data=data)
    assert not await KnowledgeDocument.objects.aexists()


async def test_without_storage_the_upload_is_refused_and_nothing_is_left(
    source, storage
):
    storage.available = False

    with pytest.raises(ServiceUnavailableError):
        await _upload(source)

    assert not await KnowledgeDocument.objects.aexists()


@pytest.mark.parametrize("url", ["", "ftp://x", "http://93.184.216.34/a"])
async def test_a_url_we_would_not_call_is_refused_in_the_request(source, url):
    with pytest.raises(ValidationError):
        await knowledge_ingest.ingest_from_url(
            organisation_id=source.organisation_id, source_id=source.id, url=url
        )
    assert not await KnowledgeDocument.objects.aexists()


async def test_url_import_downloads_in_the_task(
    source, storage, docling, scheduled, monkeypatch
):
    url = "https://93.184.216.34/help/refund.html"
    document = await knowledge_ingest.ingest_from_url(
        organisation_id=source.organisation_id, source_id=source.id, url=url
    )
    assert (document.status, document.title) == (Status.PENDING, "refund")

    async def fetched(requested):
        assert requested == url
        return FetchedDocument(b"<h1>x</h1>", "refund.html", "text/html")

    monkeypatch.setattr(knowledge_conversion, "fetch_document", fetched)
    await _convert(document)
    await _poll(document)
    document = await _fresh(document)
    assert docling.submitted == [("refund.html", b"<h1>x</h1>")]
    assert document.original_filename == "refund.html"
    assert document.size_bytes == 10
    assert document.content == "# Converted"
    # Search is not configured in tests: converted, saved, not indexed.
    assert document.last_error_class == "KnowledgeSearchNotConfigured"


@pytest.mark.parametrize(
    ("raised", "code"),
    [
        (FetchBlocked("no"), "FetchBlocked"),
        (FetchFailed("404"), "FetchFailed"),
        (FileTooLarge("big"), "FileTooLarge"),
        (FetchedDocument(b"", "a.html", "text/html"), "FetchFailed"),
        (FetchedDocument(b"x", "a.bin", "application/x-bin"), "ConversionFailed"),
    ],
)
async def test_download_problems_fail_the_document(
    source, storage, docling, scheduled, monkeypatch, raised, code
):
    document = await knowledge_ingest.ingest_from_url(
        organisation_id=source.organisation_id,
        source_id=source.id,
        url="https://93.184.216.34/a",
    )

    async def fetched(url):
        return FakeDocling._answer(raised)

    monkeypatch.setattr(knowledge_conversion, "fetch_document", fetched)
    await _convert(document)
    document = await _fresh(document)
    assert (document.status, document.last_error_class) == (Status.FAILED, code)
    assert docling.submitted == []
    scheduled["poll"].assert_not_called()


async def test_no_docling_url_fails_the_document(
    source, storage, scheduled, monkeypatch
):
    def unconfigured():
        raise DoclingNotConfigured("unset")

    monkeypatch.setattr(knowledge_conversion, "build_docling_client", unconfigured)
    document = await _upload(source)
    await _convert(document)
    assert (await _fresh(document)).last_error_class == "DoclingNotConfigured"
    scheduled["poll"].assert_not_called()


async def test_an_unreachable_server_is_retried_then_fails(
    source, storage, docling, scheduled
):
    docling.submit_answer = DoclingUnavailable("down")
    document = await _upload(source)

    await _convert(document, attempt=0)
    assert (await _fresh(document)).status == Status.PENDING
    assert scheduled["convert"].call_args.kwargs == {
        "args": [str(document.id), 1],
        "countdown": 5,
    }
    await _convert(document, attempt=4)
    assert scheduled["convert"].call_args.kwargs["countdown"] == 60

    scheduled["convert"].reset_mock()
    await _convert(document, attempt=5)
    scheduled["convert"].assert_not_called()
    document = await _fresh(document)
    assert (document.status, document.last_error_class) == (
        Status.FAILED,
        "DoclingUnavailable",
    )


async def test_missing_original_is_retried_then_fails(
    source, storage, docling, scheduled
):
    document = await _upload(source)
    storage.objects.clear()
    await _convert(document, attempt=0)
    assert (await _fresh(document)).status == Status.PENDING
    await _convert(document, attempt=5)
    assert (await _fresh(document)).last_error_class == "StorageUnavailable"


async def test_running_conversion_is_polled_with_backoff(
    source, storage, docling, scheduled
):
    docling.states = ["started"]
    document = await _upload(source)
    await _convert(document)

    for delay, expected in ((5, 10), (25, 30), (30, 30)):
        await _poll(document, delay=delay)
        assert scheduled["poll"].call_args.kwargs == {
            "args": [str(document.id), "task-1", expected, 0],
            "countdown": expected,
        }


async def test_each_poll_is_a_heartbeat(source, storage, docling, scheduled):
    docling.states = ["pending"]
    document = await _upload(source)
    await _convert(document)
    long_ago = timezone.now() - timedelta(minutes=30)
    await KnowledgeDocument.objects.filter(pk=document.pk).aupdate(updated_at=long_ago)
    await _poll(document)
    assert (await _fresh(document)).updated_at > long_ago + timedelta(minutes=29)


async def test_a_busy_server_is_polled_again_without_counting_as_a_failure(
    source, storage, docling, scheduled
):
    docling.states = [DoclingBusy("slow")]
    document = await _upload(source)
    await _convert(document)
    long_ago = timezone.now() - timedelta(minutes=10)
    await KnowledgeDocument.objects.filter(pk=document.pk).aupdate(updated_at=long_ago)

    # Even after five earlier failures, a busy answer does not fail it.
    await _poll(document, delay=5, attempt=5)

    document = await _fresh(document)
    assert document.status == Status.PENDING
    assert scheduled["poll"].call_args.kwargs == {
        "args": [str(document.id), "task-1", 10, 0],
        "countdown": 10,
    }
    # No heartbeat: a server that never answers is still swept in the end.
    assert document.updated_at == long_ago


async def test_a_conversion_older_than_the_cap_stops_being_polled(
    source, storage, docling, scheduled
):
    docling.states = ["started"]
    document = await _upload(source)
    await _convert(document)
    await KnowledgeDocument.objects.filter(pk=document.pk).aupdate(
        created_at=timezone.now() - timedelta(hours=2, minutes=1)
    )
    scheduled["poll"].reset_mock()
    await _poll(document)
    assert (await _fresh(document)).last_error_class == "ConversionTimeout"
    scheduled["poll"].assert_not_called()


@pytest.mark.parametrize(
    ("states", "result", "code"),
    [
        (["failure"], "", "ConversionFailed"),
        (["success"], DoclingRejected("101 pages"), "ConversionFailed"),
        (["success"], "  \n ", "NoExtractableText"),
        ([DoclingTaskLost("restart")], "", "ConversionLost"),
        (["success"], DoclingTaskLost("expired"), "ConversionLost"),
    ],
)
async def test_poll_outcomes_that_fail_the_document(
    source, storage, docling, scheduled, states, result, code
):
    docling.states, docling.result_answer = list(states), result
    document = await _upload(source)
    await _convert(document)
    scheduled["poll"].reset_mock()
    await _poll(document)
    document = await _fresh(document)
    assert (document.status, document.last_error_class) == (Status.FAILED, code)
    scheduled["poll"].assert_not_called()


async def test_an_unreachable_server_while_polling_is_retried_then_fails(
    source, storage, docling, scheduled
):
    docling.states = [DoclingUnavailable("down")]
    document = await _upload(source)
    await _convert(document)
    await _poll(document, attempt=0)
    assert scheduled["poll"].call_args.kwargs["args"][3] == 1
    await _poll(document, attempt=5)
    assert (await _fresh(document)).last_error_class == "DoclingUnavailable"


async def test_redelivered_tasks_do_not_submit_or_finish_twice(
    source, storage, docling, search, scheduled
):
    document = await _upload(source)
    await _convert(document)
    await _convert(document)
    assert len(docling.submitted) == 1
    # The redelivery still schedules a poll, in case the first one was lost.
    assert scheduled["poll"].call_count == 2

    await _poll(document)
    docling.result_answer = "# Something else"
    docling.states = [DoclingTaskLost("gone")]
    await _poll(document)
    await _convert(document)
    document = await _fresh(document)
    assert (document.status, document.content) == (Status.INDEXED, "# Converted")
    assert len(docling.submitted) == 1
    assert await KnowledgeDocument.objects.acount() == 1


async def test_a_crash_after_saving_the_text_still_gets_indexed(
    source, storage, docling, search, scheduled
):
    document = await _upload(source)
    await _convert(document)
    await KnowledgeDocument.objects.filter(pk=document.pk).aupdate(content="# Saved")
    docling.states = [DoclingTaskLost("result already removed")]
    await _poll(document)
    document = await _fresh(document)
    assert (document.status, document.content) == (Status.INDEXED, "# Saved")


async def test_a_poll_for_a_deleted_document_does_nothing(
    source, storage, docling, search, scheduled
):
    store, _ = search
    document = await _upload(source)
    await _convert(document)

    await knowledge_ingest.delete_document(
        organisation_id=source.organisation_id,
        source_id=source.id,
        document_id=document.id,
    )

    scheduled["poll"].reset_mock()
    await _poll(document)
    await _convert(document)
    assert store.vectors == set()
    scheduled["poll"].assert_not_called()


@pytest.mark.parametrize("moment", ["while_converting", "while_indexing"])
async def test_deleting_during_a_poll_leaves_no_vectors(
    source, storage, docling, search, scheduled, moment
):
    store, embedder = search
    document = await _upload(source)
    document_id = document.id
    await _convert(document)

    async def delete():
        await knowledge_ingest.delete_document(
            organisation_id=source.organisation_id,
            source_id=source.id,
            document_id=document_id,
        )

    if moment == "while_converting":
        docling.on_result = delete
    else:
        embedder.during_embed = delete

    await _poll(document)
    assert store.vectors == set()
    assert not await KnowledgeDocument.objects.filter(pk=document_id).aexists()


@pytest.mark.parametrize("what", ["document", "source"])
async def test_vectors_are_removed_after_the_rows(
    source, storage, search, scheduled, monkeypatch, what
):
    """So an indexing task that runs between the two still gets cleaned up."""

    store, _ = search
    document = await _upload(source)
    rows_when_vectors_removed: list[bool] = []

    def removed(**kwargs):
        rows_when_vectors_removed.append(
            KnowledgeDocument.objects.filter(pk=document.pk).exists()
        )

    monkeypatch.setattr(store, f"delete_{what}", removed)

    monkeypatch.setattr(
        knowledge_ingest,
        "sync_to_async",
        lambda fn, thread_sensitive=True: sync_to_async(fn, thread_sensitive=True),
    )

    if what == "document":
        await knowledge_ingest.delete_document(
            organisation_id=source.organisation_id,
            source_id=source.id,
            document_id=document.id,
        )
    else:
        await knowledge_ingest.delete_source(
            organisation_id=source.organisation_id, source_id=source.id
        )

    assert rows_when_vectors_removed == [False]


def test_sweeper_fails_only_stale_conversions(source, storage, settings):
    settings.DOCLING_CONVERSION_TIMEOUT_SECONDS = 900
    stale_time = timezone.now() - timedelta(seconds=901)

    def row(title, *, status=Status.PENDING, stale=True, **fields):
        document = KnowledgeDocument.objects.create(
            organisation_id=source.organisation_id,
            source=source,
            title=title,
            content="",
            status=status,
            **fields,
        )

        if stale:
            KnowledgeDocument.objects.filter(pk=document.pk).update(
                updated_at=stale_time
            )

        return document

    expected = {
        row("upload", original_filename="a.pdf"): "ConversionTimeout",
        row("url", source_url="https://example.com/a"): "ConversionTimeout",
        row("fresh", original_filename="b.pdf", stale=False): "",
        row("done", original_filename="c.pdf", status=Status.INDEXED): "",
        # Pasted text is indexed inside its request; nothing to time out.
        row("pasted"): "",
    }

    assert knowledge_tasks.sweep_stale_conversions() == 2

    for document, code in expected.items():
        document.refresh_from_db()
        assert document.last_error_class == code, document.title


def test_tasks_are_registered_routed_and_swept():
    from django.conf import settings

    from config.celery import app

    assert "workers.knowledge_tasks" in app.conf.include
    assert settings.CELERY_TASK_ROUTES["workers.knowledge_tasks.*"] == {
        "queue": "default"
    }
    assert settings.CELERY_BEAT_SCHEDULE["sweep-stale-knowledge-conversions"] == {
        "task": "workers.knowledge_tasks.sweep_stale_conversions",
        "schedule": 60.0,
    }
