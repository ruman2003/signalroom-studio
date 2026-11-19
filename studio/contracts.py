from typing import Literal
from pydantic import BaseModel, ConfigDict, Field


class Form(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", str_strip_whitespace=True)


class Source(Form):
    name: str = Field(min_length=1, max_length=100)
    kind: Literal["upload", "live", "url"]
    game: str = Field(default="", max_length=100)
    locator: str = Field(default="", max_length=2048)
    rights_note: str = Field(min_length=5, max_length=800)
    grant_until: int = Field(gt=0, le=4102444800)
    destinations: list[Literal["youtube", "instagram"]] = Field(
        default_factory=list, max_length=2
    )


class SourceAction(Form):
    action: Literal["start", "pause", "revoke", "prioritize"]


class CaptureSettings(Form):
    slots: int = Field(ge=1, le=5)
    buffer_minutes: int = Field(ge=1, le=120)


class ImportURL(Form):
    source_id: str
    title: str = Field(min_length=1, max_length=120)


class FacecamBox(Form):
    x: float = Field(ge=0, lt=1)
    y: float = Field(ge=0, lt=1)
    w: float = Field(gt=0, le=1)
    h: float = Field(gt=0, le=1)


class Review(Form):
    action: Literal["approve", "reject", "regenerate"]
    version: int
    reason: str = Field(default="", max_length=600)
    start_ms: int | None = Field(default=None, ge=0)
    end_ms: int | None = Field(default=None, gt=0)
    layout: Literal["fit", "dual_view"] | None = None
    title: str | None = Field(default=None, min_length=1, max_length=120)
    caption_cues: list[dict] | None = Field(default=None, max_length=180)
    burn_captions: bool | None = None
    slow_motion: bool | None = None
    facecam_region: FacecamBox | None = None


class Publish(Form):
    platform: Literal["youtube", "instagram"]
    visibility: Literal["private", "public"] = "private"
    schedule_at: int = Field(default=0, ge=0)
    version: int


class Login(Form):
    token: str = Field(min_length=1, max_length=1024)
