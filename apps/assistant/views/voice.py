"""Start Ask Kora voice mode or dictation (AK15).

Logic: ``services/voice/sessions.py``.
"""

from django.http import HttpResponse
from ninja import Router

from apps.assistant.schemas import (
    VoiceChoiceOut,
    VoiceGreetingIn,
    VoiceGreetingOut,
    VoiceSessionEndOut,
    VoiceSessionIn,
    VoiceSessionOut,
    VoiceUserSettingsOut,
    VoiceUserSettingsPatch,
)
from apps.assistant.services.voice.preferences import (
    GetVoiceUserSettingsService,
    PatchVoiceUserSettingsService,
    VoiceGreetingService,
    VoiceIntroService,
    VoiceSampleService,
    voices_out,
)
from apps.assistant.services.voice.sessions import (
    EndVoiceSessionService,
    StartVoiceSessionService,
)
from apps.common.permissions import Permission
from apps.common.security import UniversalAuthBearer, require_permission

router = Router(tags=["assistant"], auth=UniversalAuthBearer(allow_api_keys=False))


@router.post("/sessions", response={201: VoiceSessionOut})
@require_permission(Permission.ASSISTANT_USE)
async def start_voice_session(request, payload: VoiceSessionIn):
    """A room to talk to Kora in, or to dictate into, and a token to join it.

    Used by: web Ask Kora, voice mode and dictation; mobile Ask Kora.
    """

    session = await StartVoiceSessionService(
        principal=request.auth,
        mode=payload.mode,
        thread_id=payload.thread_id,
        language=payload.language,
    ).process()
    return 201, session


@router.post("/sessions/{room}/end", response=VoiceSessionEndOut)
@require_permission(Permission.ASSISTANT_USE)
async def end_voice_session(request, room: str):
    """Close your voice session. The server times it, so the app can't
    under-report, and charges its credits.

    Used by: web Ask Kora, voice mode and dictation; mobile Ask Kora.
    """

    return await EndVoiceSessionService(principal=request.auth, room=room).process()


@router.get("/voices", response=list[VoiceChoiceOut])
@require_permission(Permission.ASSISTANT_USE)
async def list_voices(request):
    """The voices a person can pick for voice mode.

    Used by: web Profile and voice mode welcome; mobile Settings > Ask Kora voice.
    """

    return voices_out()


@router.get("/voices/{slug}/sample")
@require_permission(Permission.ASSISTANT_USE)
async def voice_sample(request, slug: str):
    """A short pre-recorded clip of one voice.

    Used by: web Profile and voice mode welcome.
    """

    audio = await VoiceSampleService(slug=slug).process()
    response = HttpResponse(audio, content_type="audio/mpeg")
    response["Cache-Control"] = "private, max-age=86400"

    return response


@router.get("/intro/{name}")
@require_permission(Permission.ASSISTANT_USE)
async def voice_intro(request, name: str):
    """A spoken line of the first-time welcome.

    Used by: web voice mode welcome.
    """

    audio = await VoiceIntroService(name=name).process()
    response = HttpResponse(audio, content_type="audio/mpeg")
    response["Cache-Control"] = "private, max-age=86400"

    return response


@router.get("/settings", response=VoiceUserSettingsOut)
@require_permission(Permission.ASSISTANT_USE)
async def get_voice_settings(request):
    """Your own voice, caption and welcome settings.

    Used by: web Ask Kora voice mode and Profile; mobile Settings > Ask Kora voice.
    """

    return await GetVoiceUserSettingsService(principal=request.auth).process()


@router.patch("/settings", response=VoiceUserSettingsOut)
@require_permission(Permission.ASSISTANT_USE)
async def patch_voice_settings(request, payload: VoiceUserSettingsPatch):
    """Change your own voice, caption and welcome settings.

    Only the fields sent are changed.

    Used by: web Ask Kora voice mode and Profile; mobile Settings > Ask Kora voice.
    """

    return await PatchVoiceUserSettingsService(
        principal=request.auth, **payload.dict(exclude_unset=True)
    ).process()


@router.post("/greeting", response=VoiceGreetingOut)
@require_permission(Permission.ASSISTANT_USE)
async def voice_greeting(request, payload: VoiceGreetingIn):
    """What Kora says when voice mode opens.

    Used by: web and mobile Ask Kora, when voice mode opens.
    """

    return await VoiceGreetingService(
        principal=request.auth, thread_id=payload.thread_id
    ).process()
