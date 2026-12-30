"""Public routes for the home page demo. No sign-in, so everything is limited."""

from uuid import UUID

from django.http import HttpResponse
from ninja import Router

from apps.common.request_meta import request_meta
from apps.public_demo.schemas import (
    DemoAgentsRead,
    DemoVoiceRead,
    EndDemoCallInput,
    StartDemoCallInput,
    StartDemoCallOutput,
)
from apps.public_demo.services.calls import EndDemoCallService, StartDemoCallService
from apps.public_demo.services.catalogue import (
    DemoVoiceSampleService,
    ListDemoAgentsService,
    ListDemoVoicesService,
)

router = Router(tags=["public"], auth=None)

# Errors reach the page as {"code": ...} through the API's own handler: the page
# has different words for a used-up limit, busy lines and a demo that is off.


@router.get("/public/demo-agents", response=DemoAgentsRead)
async def list_demo_agents(request):
    return await ListDemoAgentsService().process()


@router.get("/public/demo-voices", response=list[DemoVoiceRead])
async def list_demo_voices(request):
    return await ListDemoVoicesService().process()


@router.get("/public/demo-voices/{slug}/sample")
async def demo_voice_sample(request, slug: str):
    audio = await DemoVoiceSampleService(slug=slug).process()
    response = HttpResponse(audio, content_type="audio/mpeg")
    response["Cache-Control"] = "public, max-age=86400"
    return response


@router.post("/public/demo-agents/{slug}/calls", response={201: StartDemoCallOutput})
async def start_demo_call(request, slug: str, payload: StartDemoCallInput):
    return 201, await StartDemoCallService(
        slug=slug, voice=payload.voice, ip=request_meta(request).ip
    ).process()


@router.post("/public/demo-calls/{call_id}/end", response={204: None})
async def end_demo_call(request, call_id: UUID, payload: EndDemoCallInput):
    await EndDemoCallService(call_id=call_id, end_token=payload.end_token).process()
    return 204, None
