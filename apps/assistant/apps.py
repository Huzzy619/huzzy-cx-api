from django.apps import AppConfig


class AssistantConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.assistant"
    label = "assistant"
    verbose_name = "Ask Kora"

    def ready(self) -> None:
        from apps.assistant.index.writer import delete_conversation_chunks
        from apps.interactions import retention

        # Purging a transcript removes the search chunks that quote it.
        retention.on_transcript_purged(delete_conversation_chunks)
