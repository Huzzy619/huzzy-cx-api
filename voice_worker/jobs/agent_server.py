"""LiveKit Agents worker entrypoint for Kora CX voice sessions."""

import hashlib
import logging
import os
import sys
from pathlib import Path

from livekit.agents import AgentServer, JobContext, cli

from voice_worker.config.capabilities import ConfigurationError, check_startup, describe
from voice_worker.config.settings import get_settings
from voice_worker.jobs.hold import is_hold_job, run_hold_job
from voice_worker.jobs.job_metadata import parse_job_metadata
from voice_worker.jobs.runtime import run_voice_job
from voice_worker.jobs.session_end import on_session_end
from voice_worker.jobs.transcribe import is_transcribe_job, run_transcribe_job

logger = logging.getLogger(__name__)

_num_idle_processes = get_settings().num_idle_processes
server = (
    AgentServer(num_idle_processes=_num_idle_processes)
    if _num_idle_processes is not None
    else AgentServer()
)


@server.rtc_session(
    agent_name=get_settings().voice_agent_name,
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


def source_fingerprint(root: Path = Path(__file__).parent) -> str:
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
