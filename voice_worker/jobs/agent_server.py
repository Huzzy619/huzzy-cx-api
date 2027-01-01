"""LiveKit Agents worker entrypoint for Kora CX voice sessions."""

import hashlib
import importlib
import logging
import os
import sys
from pathlib import Path

from livekit.agents import AgentServer, JobContext, JobProcess, JobRequest, cli

from voice_worker.clients.kora_client import shared_ssl_context
from voice_worker.config.capabilities import ConfigurationError, check_startup, describe
from voice_worker.config.settings import get_settings
from voice_worker.jobs.assistant import is_assistant_job, run_assistant_mode
from voice_worker.jobs.job_metadata import parse_job_metadata
from voice_worker.jobs.people.hold import is_hold_job, run_hold_job
from voice_worker.jobs.people.person_call import (
    SCRIBE_PREFIX,
    is_person_call,
    run_person_call,
)
from voice_worker.jobs.people.transcribe import is_transcribe_job, run_transcribe_job
from voice_worker.jobs.voice_call.runtime import run_voice_job
from voice_worker.jobs.voice_call.session_end import on_session_end

logger = logging.getLogger(__name__)

_num_idle_processes = get_settings().num_idle_processes
server = (
    AgentServer(num_idle_processes=_num_idle_processes)
    if _num_idle_processes is not None
    else AgentServer()
)


# Provider plugins the pipeline builders import lazily. Importing one the first
# time takes seconds (anthropic pulls in its whole SDK), and on a call that
# stalls the event loop, so each job process imports them before taking a job.
# LiveKit registers plugins on the importing process's main thread, which is
# where the prewarm function runs.
PREWARM_PLUGINS = (
    "livekit.plugins.anthropic",
    "livekit.plugins.deepgram",
    "livekit.plugins.cartesia",
    "livekit.plugins.elevenlabs",
    "livekit.plugins.openai",
)


def _import_provider_plugins() -> None:
    for name in PREWARM_PLUGINS:
        try:
            importlib.import_module(name)
        except Exception:  # noqa: BLE001 - a missing plugin only matters if used
            logger.warning("Could not preload %s", name, exc_info=True)


def prewarm(_proc: JobProcess) -> None:
    """Runs in each job process before it takes a job, off the call's event loop.

    The SDK already preloads its own models (the VAD included); this covers
    what only the worker uses.
    """

    shared_ssl_context()
    _import_provider_plugins()


server.setup_fnc = prewarm


async def accept_job(request: JobRequest) -> None:
    """The scribe gets its own name, so it isn't removed as the assistant."""

    if is_person_call(parse_job_metadata(request.job.metadata)):
        await request.accept(identity=f"{SCRIBE_PREFIX}{request.id}")
    else:
        await request.accept()


@server.rtc_session(
    agent_name=get_settings().voice_agent_name,
    on_request=accept_job,
    on_session_end=on_session_end,
)
async def entrypoint(ctx: JobContext) -> None:
    metadata = parse_job_metadata(ctx.job.metadata)
    if is_hold_job(metadata):
        # Hold music only (M07): never the assistant, never session records.
        await run_hold_job(ctx)
        return

    if is_transcribe_job(metadata):
        # Live transcript for a supervisor (M09): listens only, stores nothing.
        await run_transcribe_job(ctx)
        return

    if is_person_call(metadata):
        # People talking: dial if asked, write down both sides, never speak.
        await run_person_call(ctx, metadata)
        return

    if is_assistant_job(metadata):
        # Ask Kora voice mode or dictation (AK14, AK15): speech only, no model.
        await run_assistant_mode(ctx, metadata)
        return

    await run_voice_job(ctx, metadata)


# Only these register with LiveKit and take calls.
_SERVING_COMMANDS = {"start", "dev", "console", "connect"}


def export_inference_env(settings) -> None:
    """Give the SDK exactly the inference overrides that are set.

    It reads ``os.environ`` and falls back to the LiveKit pair only when a
    variable is absent, so a blank one must be removed.
    """

    for name in (
        "LIVEKIT_INFERENCE_URL",
        "LIVEKIT_INFERENCE_API_KEY",
        "LIVEKIT_INFERENCE_API_SECRET",
    ):
        value = getattr(settings, name.lower())
        if value:
            os.environ[name] = value
        else:
            os.environ.pop(name, None)


def source_fingerprint(root: Path = Path(__file__).parents[1]) -> str:
    """Short hash of the worker's source, to spot an image that is out of date."""

    digest = hashlib.sha256()
    for path in sorted(root.rglob("*.py")):
        # A checkout also holds the virtualenv and tests; the image does not.
        if path.relative_to(root).parts[0] in {".venv", "tests"}:
            continue

        digest.update(path.relative_to(root).as_posix().encode())
        digest.update(path.read_bytes())

    return digest.hexdigest()[:12]


def main(argv: list[str] | None = None) -> None:
    logging.basicConfig(level=logging.INFO)
    arguments = sys.argv[1:] if argv is None else argv
    if _SERVING_COMMANDS.intersection(arguments):
        settings = get_settings()
        export_inference_env(settings)

        try:
            check_startup(settings)
        except ConfigurationError as exc:
            raise SystemExit(f"voice worker cannot start: {exc}") from None

        logger.info(
            "voice worker build: git=%s source=%s",
            os.environ.get("GIT_SHA") or "unknown",
            source_fingerprint(),
        )

        logger.info(describe(settings))

    cli.run_app(server)


if __name__ == "__main__":
    main()
