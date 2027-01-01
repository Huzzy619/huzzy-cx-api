"""The page context a client sends with every message (ASK-CTX-01, 02, 04).

Only ids, keys and filters: the server fetches any content itself. A value
that doesn't fit the envelope is dropped, never an error; a page key the
registry doesn't know is dropped too (ASK-CTX-03).
"""

import json
from datetime import date
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from apps.assistant.context import pages

SELECTION_LIMIT = 2000


class EntityRef(BaseModel):
    type: str = Field(max_length=40)
    id: str = Field(max_length=64)


class DateRange(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    start: date | None = Field(None, alias="from")
    end: date | None = Field(None, alias="to")
    compare: Literal["previous", "none"] | None = None


class Selection(BaseModel):
    kind: str = Field(max_length=40)
    interaction_id: str | None = Field(None, alias="interactionId", max_length=64)
    start: int | None = Field(None, alias="from")
    end: int | None = Field(None, alias="to")
    # Free text the user highlighted: untrusted, capped (ASK-CTX-04).
    text: str | None = None

    @field_validator("text")
    @classmethod
    def cap(cls, value: str | None) -> str | None:
        return value[:SELECTION_LIMIT] if value else value


class ChartRef(BaseModel):
    key: str = Field(max_length=80)
    series: str | None = Field(None, max_length=80)
    bucket: str | None = Field(None, max_length=40)


AREA_RECORDS = 8
AREA_PANELS = 5


class Area(BaseModel):
    """The box the user drew round part of the page (AK19, ASK-VOICE-66).

    Only what the page marked inside the box: record ids and panel keys. The
    server re-checks access and looks up the real data.
    """

    records: list[EntityRef] = Field(default_factory=list)
    panels: list[ChartRef] = Field(default_factory=list)

    @field_validator("records", mode="before")
    @classmethod
    def few_records(cls, value: Any) -> Any:
        return value[:AREA_RECORDS] if isinstance(value, list) else []

    @field_validator("panels", mode="before")
    @classmethod
    def few_panels(cls, value: Any) -> Any:
        return value[:AREA_PANELS] if isinstance(value, list) else []


class PageContext(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="ignore")

    version: int = 1
    surface: Literal["web", "mobile"] = "web"
    # How the user is talking: voice turns get short spoken answers (ASK-VOICE-32).
    modality: Literal["text", "voice"] = "text"
    route: str = Field("", max_length=200)
    page: str | None = Field(None, max_length=40)
    entity: EntityRef | None = None
    related: list[EntityRef] = Field(default_factory=list, max_length=5)
    filters: dict[str, list[str]] = Field(default_factory=dict)
    date_range: DateRange | None = Field(None, alias="dateRange")
    selection: Selection | None = None
    chart: ChartRef | None = None
    area: Area | None = None
    visible: dict[str, str] = Field(default_factory=dict)

    @field_validator("page")
    @classmethod
    def known_page(cls, value: str | None) -> str | None:
        return value if pages.page(value) else None

    @field_validator("filters")
    @classmethod
    def small_filters(cls, value: dict[str, list[str]]) -> dict[str, list[str]]:
        return {
            str(key)[:40]: [str(item)[:100] for item in items[:20]]
            for key, items in list(value.items())[:10]
        }

    @field_validator("visible")
    @classmethod
    def small_visible(cls, value: dict[str, str]) -> dict[str, str]:
        return {str(k)[:40]: str(v)[:100] for k, v in list(value.items())[:10]}

    def stored(self) -> dict[str, Any]:
        """What is kept on the message (ASK-CTX-41): ids and keys, no
        selected text."""

        return self.model_dump(
            mode="json",
            by_alias=True,
            exclude_none=True,
            exclude={"selection": {"text"}},
        )


def parse(raw: str | None) -> PageContext | None:
    """The envelope from the context entry's JSON text, or None when there
    is none or it isn't an envelope at all."""

    if not raw:
        return None

    try:
        data = json.loads(raw)
    except TypeError, ValueError:
        return None

    if not isinstance(data, dict):
        return None

    try:
        return PageContext.model_validate(data)
    except ValidationError:
        # Keep what identifies the page; drop the parts that didn't fit.
        partial = {k: data.get(k) for k in ("route", "page", "surface")}
        try:
            return PageContext.model_validate(
                {k: v for k, v in partial.items() if isinstance(v, str)}
            )
        except ValidationError:
            return None
