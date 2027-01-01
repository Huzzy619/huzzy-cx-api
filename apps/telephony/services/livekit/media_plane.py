"""The LiveKit server a call is on.

Self-hosted rooms (browser tests, SIP, the desk) and LiveKit Cloud rooms (the
WhatsApp Connector) exist on different servers. A room can only be joined,
recorded or ended with the credentials of the server that holds it, so each
voice session stores its plane and every later action asks here.
"""

from dataclasses import dataclass

from django.conf import settings

from apps.common.exceptions import ServiceUnavailableError
from apps.telephony.services.livekit.control import LiveKitControl

SELF_HOSTED = "self_hosted"
CLOUD = "cloud"


@dataclass(frozen=True)
class MediaPlane:
    name: str
    url: str
    # The address browsers connect to.
    public_url: str
    api_key: str
    api_secret: str
    # S3 endpoint as this plane's egress sees it. Empty means it cannot record.
    recording_endpoint: str

    @property
    def has_token_credentials(self) -> bool:
        return bool(self.api_key and self.api_secret and self.public_url)

    def require_token_credentials(self) -> None:
        if not self.has_token_credentials:
            raise ServiceUnavailableError(
                f"Calling is not set up ({self.name.replace('_', '-')} media)."
            )

    def control(self) -> LiveKitControl | None:
        if not (self.url and self.api_key and self.api_secret):
            return None
        return LiveKitControl(
            url=self.url, api_key=self.api_key, api_secret=self.api_secret
        )

    @property
    def recording_setup_hint(self) -> str:
        if self.name == CLOUD:
            return "set RECORDINGS_CLOUD_S3_ENDPOINT to storage LiveKit Cloud can reach"
        return "set AWS_S3_ENDPOINT_URL"


def media_plane(name: str) -> MediaPlane:
    if name == CLOUD:
        url = settings.LIVEKIT_CLOUD_PROJECT_URL
        return MediaPlane(
            name=CLOUD,
            url=url,
            public_url=url,
            api_key=settings.LIVEKIT_CLOUD_API_KEY,
            api_secret=settings.LIVEKIT_CLOUD_API_SECRET,
            recording_endpoint=settings.RECORDINGS_CLOUD_S3_ENDPOINT,
        )

    return MediaPlane(
        name=SELF_HOSTED,
        url=settings.LIVEKIT_URL,
        public_url=settings.LIVEKIT_PUBLIC_URL,
        api_key=settings.LIVEKIT_API_KEY,
        api_secret=settings.LIVEKIT_API_SECRET,
        recording_endpoint=settings.AWS_S3_ENDPOINT_URL,
    )
