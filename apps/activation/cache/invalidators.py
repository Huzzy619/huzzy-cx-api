"""Clears cached agent templates when a template or its tests change."""

from apps.activation.cache import template_gallery_cache
from apps.activation.models import AgentTemplate, AgentTemplateTest
from apps.common.cache_layer import invalidates_on


@invalidates_on(AgentTemplate, AgentTemplateTest)
def agent_template_changed(row, *, deleted):
    template_gallery_cache.invalidate()
