from dj_control_room_base.core import PanelPlaceholderModel


class DcrPlatformHealthPlaceholder(PanelPlaceholderModel):
    class Meta(PanelPlaceholderModel.Meta):
        verbose_name = "Platform Health"
        verbose_name_plural = "Platform Health"
