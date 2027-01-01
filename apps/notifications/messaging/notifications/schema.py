"""What each channel needs to send a notification."""

from pydantic import BaseModel, Field, model_validator


class EmailConfig(BaseModel):
    # Template key under templates/emails/, without the extension.
    template: str
    subject: str
    # Fully rendered HTML. When set it is sent as-is instead of the template.
    html_content: str | None = None
    from_name: str | None = None
    reply_to_email: str | None = None
    reply_to_name: str | None = None
    client_reference: str | None = None


class SMSConfig(BaseModel):
    # Either a template key under templates/sms/ or an inline message.
    template: str | None = None
    message: str | None = None

    @model_validator(mode="after")
    def _one_source(self) -> SMSConfig:
        if not self.template and not self.message:
            raise ValueError("SMSConfig needs a template or a message.")
        return self


class WhatsAppConfig(BaseModel):
    message: str


class PushConfig(BaseModel):
    title: str
    text: str = Field(min_length=1)
    extra_data: dict = Field(default_factory=dict)
