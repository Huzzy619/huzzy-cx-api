"""Shared rendering and send flow for email providers."""

import logging
from dataclasses import dataclass, field
from typing import Any

import httpx
from asgiref.sync import sync_to_async
from django.conf import settings
from django.template.loader import render_to_string

from apps.common.db import release_db_connection
from apps.notifications.messaging.context import with_brand
from apps.notifications.messaging.email.guard import SUPPRESSED_MESSAGE_ID, deliverable
from apps.notifications.messaging.exceptions import ProviderError

logger = logging.getLogger(__name__)

TIMEOUT_SECONDS = 10.0


@dataclass
class OutgoingEmail:
    subject: str
    recipient_list: list[str]
    html: str
    text: str
    from_email: str
    from_name: str
    reply_to_email: str | None = None
    reply_to_name: str | None = None
    client_reference: str | None = None
    headers: dict[str, str] = field(default_factory=dict)


def render_email(template: str, context: dict[str, Any] | None) -> tuple[str, str]:
    """Render ``emails/<template>.html`` and its ``.txt`` pair."""

    data = with_brand(context)
    html = render_to_string(f"emails/{template}.html", data)
    text = render_to_string(f"emails/{template}.txt", data)

    return html, text.strip() + "\n"


class BaseEmailSender:
    name = "base"

    def render(
        self, template_file_name: str, context: dict[str, Any] | None
    ) -> tuple[str, str]:
        return render_email(template_file_name, context)

    def suppress_reserved(self, message: OutgoingEmail) -> bool:
        """Drop reserved test recipients before a real provider sees them.

        Returns True when nobody is left, so the caller must not deliver.
        """

        if self.name == "console":
            return False

        keep, dropped = deliverable(message.recipient_list)
        if dropped:
            logger.info(
                "email suppressed for reserved test domain "
                "provider=%s suppressed=%s kept=%s",
                self.name,
                len(dropped),
                len(keep),
            )

        message.recipient_list = keep
        return not keep

    async def arender(
        self, template_file_name: str, context: dict[str, Any] | None
    ) -> tuple[str, str]:
        return await sync_to_async(render_email)(template_file_name, context)

    def prepare(
        self,
        *,
        subject: str,
        recipient_list: list[str],
        html: str,
        text: str,
        from_email: str | None = None,
        from_name: str | None = None,
        reply_to_email: str | None = None,
        reply_to_name: str | None = None,
        client_reference: str | None = None,
    ) -> OutgoingEmail:
        return OutgoingEmail(
            subject=subject,
            recipient_list=list(recipient_list),
            html=html,
            text=text,
            from_email=from_email or settings.DEFAULT_FROM_EMAIL,
            from_name=from_name or settings.DEFAULT_FROM_NAME,
            reply_to_email=reply_to_email
            or (getattr(settings, "DEFAULT_REPLY_TO_EMAIL", "") or None),
            reply_to_name=reply_to_name,
            client_reference=client_reference,
        )

    def send_email(
        self,
        subject: str,
        recipient_list: list[str],
        context: dict[str, Any] | None = None,
        *,
        template_file_name: str | None = None,
        html_content: str | None = None,
        text_content: str | None = None,
        from_email: str | None = None,
        from_name: str | None = None,
        reply_to_email: str | None = None,
        reply_to_name: str | None = None,
        client_reference: str | None = None,
        fail_silently: bool = False,
    ) -> str:
        """Render, check and send an email, and return the provider's id.

        Reserved test addresses are never sent to and return a marker id instead.
        """

        html, text = html_content or "", text_content or ""
        if not html and template_file_name:
            html, text = self.render(template_file_name, context)

        message = self.prepare(
            subject=subject,
            recipient_list=recipient_list,
            html=html,
            text=text,
            from_email=from_email,
            from_name=from_name,
            reply_to_email=reply_to_email,
            reply_to_name=reply_to_name,
            client_reference=client_reference,
        )
        if self.suppress_reserved(message):
            return SUPPRESSED_MESSAGE_ID

        try:
            return self.deliver(message)
        except Exception:
            if fail_silently:
                logger.exception("email send failed provider=%s", self.name)
                return ""
            raise

    async def asend_email(
        self,
        subject: str,
        recipient_list: list[str],
        context: dict[str, Any] | None = None,
        *,
        template_file_name: str | None = None,
        html_content: str | None = None,
        text_content: str | None = None,
        from_email: str | None = None,
        from_name: str | None = None,
        reply_to_email: str | None = None,
        reply_to_name: str | None = None,
        client_reference: str | None = None,
        fail_silently: bool = False,
    ) -> str:
        """The same as ``send_email``, for async code."""

        html, text = html_content or "", text_content or ""
        if not html and template_file_name:
            html, text = await self.arender(template_file_name, context)

        message = self.prepare(
            subject=subject,
            recipient_list=recipient_list,
            html=html,
            text=text,
            from_email=from_email,
            from_name=from_name,
            reply_to_email=reply_to_email,
            reply_to_name=reply_to_name,
            client_reference=client_reference,
        )
        if self.suppress_reserved(message):
            return SUPPRESSED_MESSAGE_ID

        try:
            return await self.adeliver(message)
        except Exception:
            if fail_silently:
                logger.exception("email send failed provider=%s", self.name)
                return ""
            raise

    def deliver(self, message: OutgoingEmail) -> str:
        raise NotImplementedError

    async def adeliver(self, message: OutgoingEmail) -> str:
        raise NotImplementedError


class HttpEmailSender(BaseEmailSender):
    """Provider reached through one JSON POST."""

    def build_request(self, message: OutgoingEmail) -> tuple[str, dict, dict]:
        raise NotImplementedError

    def message_id(self, response: httpx.Response) -> str:
        try:
            body = response.json()
        except ValueError:
            return response.headers.get("x-message-id", "")

        if isinstance(body, dict):
            return str(body.get("id") or body.get("request_id") or "")

        return ""

    def check(self, response: httpx.Response) -> str:
        if response.status_code >= 400:
            logger.error(
                "email provider rejected provider=%s status=%s",
                self.name,
                response.status_code,
            )
            raise ProviderError(f"{self.name} {response.status_code}")

        return self.message_id(response)

    def deliver(self, message: OutgoingEmail) -> str:
        url, headers, payload = self.build_request(message)

        try:
            response = httpx.post(
                url, json=payload, headers=headers, timeout=TIMEOUT_SECONDS
            )
        except httpx.HTTPError as exc:
            logger.error("email provider transport failed provider=%s", self.name)
            raise ProviderError(str(exc)) from exc

        return self.check(response)

    async def adeliver(self, message: OutgoingEmail) -> str:
        url, headers, payload = self.build_request(message)

        try:
            await release_db_connection()
            async with httpx.AsyncClient(timeout=TIMEOUT_SECONDS) as client:
                response = await client.post(url, json=payload, headers=headers)
        except httpx.HTTPError as exc:
            logger.error("email provider transport failed provider=%s", self.name)
            raise ProviderError(str(exc)) from exc

        return self.check(response)
