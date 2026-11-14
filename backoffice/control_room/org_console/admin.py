from dj_control_room_base.core import BasePanelAdmin
from django.contrib import admin

from .conf import panel_config
from .models import DcrOrgConsolePlaceholder


@admin.register(DcrOrgConsolePlaceholder)
class DcrOrgConsolePlaceholderAdmin(BasePanelAdmin):
    redirect_url_name = "dcr_org_console:index"
    panel_config = panel_config
