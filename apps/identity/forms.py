"""Backoffice sign-in with the same guessing limits as the console."""

from asgiref.sync import async_to_sync
from django.core.exceptions import ValidationError
from unfold.forms import AuthenticationForm

from apps.common.exceptions import RateLimitedError
from apps.common.request_meta import client_ip
from apps.identity.services.sign_in import limits as sign_in_limits


class LimitedAdminSignInForm(AuthenticationForm):
    def clean(self):
        email = str(self.cleaned_data.get("username") or "")
        ip = client_ip(self.request.META)

        try:
            async_to_sync(sign_in_limits.count_guess)(ip, email)
        except RateLimitedError as exc:
            raise ValidationError(exc.message) from exc

        cleaned = super().clean()
        async_to_sync(sign_in_limits.forget_guess)(ip, email)

        return cleaned
