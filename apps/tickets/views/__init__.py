from apps.tickets.views.help_desk import router as help_desk_router
from apps.tickets.views.ticket_types import router as ticket_types_router
from apps.tickets.views.tickets import router as tickets_router

__all__ = ["help_desk_router", "ticket_types_router", "tickets_router"]
