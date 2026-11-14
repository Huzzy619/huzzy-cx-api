from dj_control_room_base.core import BasePanelAdmin
from django.contrib import admin

from .conf import panel_config
from .models import DcrBillingOpsPlaceholder


@admin.register(DcrBillingOpsPlaceholder)
class DcrBillingOpsPlaceholderAdmin(BasePanelAdmin):
    redirect_url_name = "dcr_billing_ops:index"
    panel_config = panel_config
