"""Validated metadata for hosted MCP apps offered by the Connectors catalog."""

from __future__ import annotations

import json
import re
from functools import lru_cache
from pathlib import Path
from urllib.parse import urlsplit

from pydantic import BaseModel, Field, field_validator

_SLUG = re.compile(r"^[a-z][a-z0-9-]{1,30}$")
_CATALOG_PATH = Path(__file__).with_name("mcp_catalog.json")


class McpCatalogEntry(BaseModel):
    slug: str
    name: str = Field(min_length=1, max_length=80)
    url: str
    category: str = Field(min_length=1, max_length=40)
    description: str = Field(min_length=1, max_length=200)
    docs_url: str

    @field_validator("slug")
    @classmethod
    def validate_slug(cls, value: str) -> str:
        if not _SLUG.fullmatch(value):
            raise ValueError("invalid MCP catalog slug")
        return value

    @field_validator("url", "docs_url")
    @classmethod
    def validate_https_url(cls, value: str) -> str:
        try:
            parsed = urlsplit(value)
            host = parsed.hostname
        except ValueError:
            host = None
            parsed = None
        if (
            parsed is None
            or parsed.scheme != "https"
            or not host
            or parsed.username is not None
            or parsed.password is not None
            or parsed.fragment
        ):
            raise ValueError("MCP catalog URLs must use HTTPS")
        return value


@lru_cache
def load_mcp_catalog() -> tuple[McpCatalogEntry, ...]:
    raw = json.loads(_CATALOG_PATH.read_text(encoding="utf-8"))
    if not isinstance(raw, list):
        raise ValueError("MCP catalog must be a list")
    entries = tuple(McpCatalogEntry.model_validate(item) for item in raw)
    slugs = [entry.slug for entry in entries]
    if len(slugs) != len(set(slugs)):
        raise ValueError("MCP catalog slugs must be unique")
    return entries


MCP_CATALOG = load_mcp_catalog()
