from dj_control_room_base.core import PanelPlaceholderModel


class DcrTelephonyOpsPlaceholder(PanelPlaceholderModel):
    class Meta(PanelPlaceholderModel.Meta):
        verbose_name = "Telephony Ops"
        verbose_name_plural = "Telephony Ops"
