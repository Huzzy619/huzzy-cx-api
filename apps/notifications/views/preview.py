"""Staff-only preview of transactional templates with fixture data."""

from django.contrib.admin.views.decorators import staff_member_required
from django.http import Http404, HttpResponse
from django.utils.html import escape

from apps.notifications.messaging.email.handlers.base_sender import render_email
from apps.notifications.messaging.notifications.observers import render_sms
from apps.notifications.messaging.notifications.schema import SMSConfig
from apps.notifications.messaging.preview import EMAIL_FIXTURES, SMS_FIXTURES


@staff_member_required
def preview_index(request) -> HttpResponse:
    email_links = "".join(
        f'<li><a href="{key}">{key}</a> &middot; <a href="{key}?format=txt">txt</a>'
        f" &mdash; {escape(spec['subject'])}</li>"
        for key, spec in EMAIL_FIXTURES.items()
    )
    sms_links = "".join(
        f'<li><a href="sms/{key}">sms/{key}</a></li>' for key in SMS_FIXTURES
    )
    return HttpResponse(
        "<!DOCTYPE html><html><head><title>Message templates</title></head>"
        '<body style="font-family:system-ui;padding:24px;line-height:1.7">'
        f"<h1>Email templates</h1><ul>{email_links}</ul>"
        f"<h1>SMS templates</h1><ul>{sms_links}</ul></body></html>"
    )


@staff_member_required
def preview_template(request, template: str) -> HttpResponse:
    if template.startswith("sms/"):
        key = template.removeprefix("sms/")
        if key not in SMS_FIXTURES:
            raise Http404
        body = render_sms(SMSConfig(template=key), SMS_FIXTURES[key])
        return HttpResponse(body, content_type="text/plain; charset=utf-8")
    spec = EMAIL_FIXTURES.get(template)
    if spec is None:
        raise Http404
    html, text = render_email(template, spec["context"])
    if request.GET.get("format") == "txt":
        return HttpResponse(text, content_type="text/plain; charset=utf-8")
    return HttpResponse(html)
    return HttpResponse(html)
    return HttpResponse(html)
