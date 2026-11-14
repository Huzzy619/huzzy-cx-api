from dj_control_room_base.core import BasePanelAdmin
from django.contrib import admin

from .conf import panel_config
from .models import DcrIntegrationsOpsPlaceholder


@admin.register(DcrIntegrationsOpsPlaceholder)
class DcrIntegrationsOpsPlaceholderAdmin(BasePanelAdmin):
    redirect_url_name = "dcr_integrations_ops:index"
    panel_config = panel_config
