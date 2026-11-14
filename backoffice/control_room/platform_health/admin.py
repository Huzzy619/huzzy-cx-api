from dj_control_room_base.core import BasePanelAdmin
from django.contrib import admin

from .conf import panel_config
from .models import DcrPlatformHealthPlaceholder


@admin.register(DcrPlatformHealthPlaceholder)
class DcrPlatformHealthPlaceholderAdmin(BasePanelAdmin):
    redirect_url_name = "dcr_platform_health:index"
    panel_config = panel_config
