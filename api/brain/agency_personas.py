"""The bundled, read-only Agency Agents prompt catalog."""

import gzip
import json
from collections import Counter
from functools import cache
from importlib.resources import files
from threading import Lock

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, field_validator

from .agents_registry import ALLOWED_TOOL_CLASSES

BRAIN_GUIDANCE = """## Open Brain handoff

Follow the host's policies and the workspace's permissions; a persona grants no new access.
Pull approved, cited context through Open Brain MCP. Keep intermediate work in the
scratchpad or job checkpoints. Propose only durable decisions for human approval;
leave drafts unreviewed and never write canonical knowledge yourself. Stage any external
write for human approval through Open Brain rather than executing it directly."""


class PersonaDivisionRead(BaseModel):
    model_config = ConfigDict(frozen=True)

    key: str
    label: str
    color: str
    icon: str
    count: int


class PersonaSummaryRead(BaseModel):
    model_config = ConfigDict(frozen=True)

    slug: str = Field(min_length=1)
    name: str = Field(min_length=1)
    division: str = Field(min_length=1)
    description: str
    color: str
    emoji: str
    vibe: str
    tool_classes: tuple[str, ...]

    @field_validator("tool_classes")
    @classmethod
    def validate_tool_classes(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        if not ALLOWED_TOOL_CLASSES.issuperset(values):
            raise ValueError("Persona requests an unsupported tool class")
        return values


class _PersonaPrompt(PersonaSummaryRead):
    prompt: str = Field(min_length=1)


class PersonaDetailRead(_PersonaPrompt):
    brain_guidance: str
    rendered_prompt: str


_catalog_lock = Lock()


@cache
def _load_catalog() -> tuple[tuple[PersonaDivisionRead, ...], dict[str, _PersonaPrompt]]:
    resource = files("brain").joinpath("data", "agency_personas.json.gz")
    with resource.open("rb") as source, gzip.GzipFile(fileobj=source) as compressed:
        catalog = json.load(compressed)
    personas = [_PersonaPrompt.model_validate(row) for row in catalog["personas"]]
    by_slug = {row.slug: row for row in personas}
    counts = Counter(row.division for row in personas)
    divisions = tuple(
        sorted(
            (
                PersonaDivisionRead(key=key, count=counts[key], **metadata)
                for key, metadata in catalog["divisions"].items()
            ),
            key=lambda row: row.label.casefold(),
        )
    )
    return divisions, by_slug


def _catalog() -> tuple[tuple[PersonaDivisionRead, ...], dict[str, _PersonaPrompt]]:
    with _catalog_lock:
        return _load_catalog()


def list_divisions() -> list[PersonaDivisionRead]:
    return list(_catalog()[0])


def _match_rank(persona: PersonaSummaryRead, query: str) -> int:
    fields = tuple(
        value.casefold()
        for value in (
            persona.slug,
            persona.name,
            persona.division,
            persona.description,
            persona.vibe,
        )
    )
    if query in fields:
        return 0
    if any(value.startswith(query) for value in fields):
        return 1
    if any(query in value for value in fields):
        return 2
    return 3


def list_personas(
    query: str | None = None, division: str | None = None, limit: int = 50, offset: int = 0
) -> list[PersonaSummaryRead]:
    needle = (query or "").strip().casefold()
    division_key = (division or "").strip().casefold()
    ranked = []
    for persona in _catalog()[1].values():
        if division_key and division_key != persona.division.casefold():
            continue
        rank = _match_rank(persona, needle) if needle else 0
        if rank < 3:
            ranked.append((rank, persona.slug, persona))
    ranked.sort()
    return [
        PersonaSummaryRead.model_validate(persona.model_dump(exclude={"prompt"}))
        for _, _, persona in ranked[offset : offset + limit]
    ]


def get_persona(slug: str, task: str | None = None, job_id: str | None = None) -> PersonaDetailRead:
    persona = _catalog()[1].get(slug)
    if persona is None:
        raise HTTPException(status_code=404, detail="Persona not found")
    sections = [persona.prompt, BRAIN_GUIDANCE]
    handoff = []
    if task:
        handoff.append(f"Task: {task}")
    if job_id:
        handoff.append(f"Job ID: {job_id}")
    if handoff:
        sections.append("\n".join(["## Task handoff", *handoff]))
    return PersonaDetailRead(
        **persona.model_dump(),
        brain_guidance=BRAIN_GUIDANCE,
        rendered_prompt="\n\n".join(sections),
    )
