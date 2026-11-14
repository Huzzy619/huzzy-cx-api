from dj_control_room_base.core import BasePanelAdmin
from django.contrib import admin

from .conf import panel_config
from .models import DcrTelephonyOpsPlaceholder


@admin.register(DcrTelephonyOpsPlaceholder)
class DcrTelephonyOpsPlaceholderAdmin(BasePanelAdmin):
    redirect_url_name = "dcr_telephony_ops:index"
    panel_config = panel_config
