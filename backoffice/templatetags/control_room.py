"""Template tags for the staff pages."""

from django import template

register = template.Library()


@register.inclusion_tag("unfold/helpers/label.html")
def cr_badge(value, variant=None):
    """Unfold label for a status value, coloured from the shared STATUS_LABELS map.

    Imported lazily: this module is loaded while Unfold's admin module is still
    initialising, and ``admin_base`` imports that module.
    """

    from apps.common.admin_base import STATUS_LABELS

    text = "" if value in (None, "") else str(value)
    return {
        "text": text.replace("_", " ") or "—",
        "variant": variant or STATUS_LABELS.get(text, ""),
        "size": "md",
    }
