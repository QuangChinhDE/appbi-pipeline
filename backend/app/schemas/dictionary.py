"""Payloads of the data dictionary (field meanings)."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field


class DictionaryEdit(BaseModel):
    """One field's definition, in one locale. Empty text reverts to the default.

    Only the meaning is editable: `stream` and `path` identify a field that must
    already be in the schema, and `locale` is the language the text is written
    in -- the other locale keeps the connector's own default.
    """

    stream: str = Field(min_length=1, max_length=255)
    path: str = Field(min_length=1, max_length=500)
    locale: Literal["en", "vi"]
    description: str = Field(default="", max_length=2000)
