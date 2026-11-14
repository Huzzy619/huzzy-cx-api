from dj_control_room_base.core import PanelPlaceholderModel


class DcrOrgConsolePlaceholder(PanelPlaceholderModel):
    class Meta(PanelPlaceholderModel.Meta):
        verbose_name = "Org Console"
        verbose_name_plural = "Org Console"
