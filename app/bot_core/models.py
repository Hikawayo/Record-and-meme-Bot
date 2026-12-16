"""Shared domain models for Record-and-meme-Bot."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class EventSender(BaseModel):
    model_config = ConfigDict(extra="allow")

    user_id: str = ""
    nickname: str = ""
    avatar_path: str = ""


class EventReplyTo(BaseModel):
    model_config = ConfigDict(extra="allow")

    message_id: str = ""
    sender_id: str = ""
    sender_nickname: str = ""
    text: str = ""
    # Optional extensions enriched from recent message cache or simulator
    image_path: str = ""
    image_url: str = ""
    sent_at: int = 0


class EventSegment(BaseModel):
    model_config = ConfigDict(extra="allow")

    # Accepts text/image/at as well as rich-media types such as file, merge, video, etc.
    type: str = "text"
    text: str = ""
    file_path: str = ""
    url: str = ""
    user_id: str = ""
    nickname: str = ""


class BridgeEvent(BaseModel):
    model_config = ConfigDict(extra="allow")

    event_id: str = ""
    event_type: str = "message"
    timestamp: int = 0
    chat_type: str = "group"
    chat_id: str = ""
    message_id: str = ""
    sender: EventSender = Field(default_factory=EventSender)
    reply_to: EventReplyTo | None = None
    segments: list[EventSegment] = Field(default_factory=list)

    def plain_text(self) -> str:
        return "".join(seg.text for seg in self.segments if seg.type == "text").strip()

    def image_segments(self) -> list[EventSegment]:
        return [seg for seg in self.segments if seg.type == "image"]

    def at_segments(self) -> list[EventSegment]:
        return [seg for seg in self.segments if seg.type == "at"]

    def timestamp_ms(self) -> int:
        if self.timestamp <= 0:
            return 0
        # Normalize 10-digit seconds to 13-digit milliseconds
        return self.timestamp * 1000 if self.timestamp < 10_000_000_000 else self.timestamp


class OutboundAction(BaseModel):
    action: Literal["send_text", "send_image", "recall"]
    chat_id: str = ""
    text: str = ""
    file_path: str = ""
    message_id: str = ""
    need_id: bool = False
    echo: str = ""
    meta: dict[str, Any] = Field(default_factory=dict)


class RecordModel(BaseModel):
    seq: int
    content: str = ""
    msg_id: str = ""
    sender: str = ""
    sender_name: str = ""
    group_id: str = ""
    sent_at: int = 0
    created_at: str = ""
    kind: Literal["text", "image"] = "text"
    file_path: str = ""
    recorder: str = ""
    recorder_name: str = ""
    no_card: int = 0
    hit_count: int = 1
    remark: str = ""


class CollectionModel(BaseModel):
    id: int
    kind: Literal["person", "custom"] = "custom"
    name: str
    account: str = ""
    display: str = ""
    created_at: str = ""
    source: str = ""
    creator: str = ""
    item_count: int = 0
    aliases: list[str] = Field(default_factory=list)


class CollectionItemModel(BaseModel):
    id: int
    coll_id: int
    seq: int = 0
    file_path: str = ""
    kind: Literal["text", "image"] = "image"
    created_at: str = ""
    added_by: str = ""
    # Joined fields when backed by a record
    content: str = ""
    sender: str = ""
    sender_name: str = ""
    sent_at: int = 0
    no_card: int = 0


class ImageHashModel(BaseModel):
    id: int = 0
    seq: int = 0
    sha256: str = ""
    phash: str = ""
    dhash: str = ""
    width: int = 0
    height: int = 0
    file_size: int = 0
    is_animated: int = 0
    file_path: str = ""
    created_at: str = ""


class MemeOptionSpec(BaseModel):
    name: str
    type: Literal["boolean", "string", "integer", "float"] = "string"
    description: str = ""
    default: Any = None
    choices: list[str] = Field(default_factory=list)
    minimum: float | None = None
    maximum: float | None = None
    parser_flags: list[str] = Field(default_factory=list)


class MemeShortcutSpec(BaseModel):
    key: str
    args: list[str] = Field(default_factory=list)
    humanized: str = ""


class MemeTemplateInfo(BaseModel):
    key: str
    keywords: list[str] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list)
    min_images: int = 0
    max_images: int = 1
    min_texts: int = 0
    max_texts: int = 1
    default_texts: list[str] = Field(default_factory=list)
    options: list[MemeOptionSpec] = Field(default_factory=list)
    shortcuts: list[MemeShortcutSpec] = Field(default_factory=list)
    enabled: bool = True
    is_mock: bool = False
