from dj_control_room_base.core import PanelPlaceholderModel


class DcrBillingOpsPlaceholder(PanelPlaceholderModel):
    class Meta(PanelPlaceholderModel.Meta):
        verbose_name = "Billing Ops"
        verbose_name_plural = "Billing Ops"
