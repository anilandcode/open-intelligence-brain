"""Richer extraction — semantic chunking + summarize/tag (Supermemory port).

The hosted Supermemory engine is the full extractor (reuse-by-integration via
``offer_to_engine``). This module is the always-on local fallback so a captured
source still yields coherent chunks, a summary, and tags with no provider
configured — every output lands in the review queue as a proposal and is never
canonical.

Ported pieces:

- **Chunking** follows Supermemory ``code-chunk``'s ``ChunkOptions`` strategy
  (``maxChunkSize``, ``overlapLines``, boundary-respecting splits) adapted from
  tree-sitter code chunks to prose: split at paragraph boundaries first, then
  sentence boundaries, never mid-word, capped at ``max_chunk`` chars carrying
  ``overlap`` chars of the previous tail for context.
- **summarize / tags** mirror what the hosted engine's summarize/tag derive
  (lead-clause summary, salient key terms), so the review queue shows the shape
  of the engine's extraction even when it is not wired.
"""

from __future__ import annotations

import calendar
import json
import re
from collections import Counter
from datetime import UTC, date, datetime, timedelta

# code-chunk defaults ~1500 bytes per chunk; prose reads better a little smaller.
MAX_CHUNK = 600
OVERLAP = 80
EXTRACTED_RATIONALE = (
    "Candidate extracted from an immutable source span. "
    "Review wording and evidence before approval."
)

_STOPWORDS = frozenset(
    """
    a about after again all also an and any are as at be because been before being
    between both but by can could did do does doing down during each few for from
    further get got had has have having he her here hers herself him himself his how
    i if in into is it its itself just like made make many may me might more most much
    must my myself no nor not now of off on once only or other our ours ourselves out
    over own said same see shall she should since so some still such take than that
    the their theirs them themselves then there these they this those through to too
    under until up upon use used using very was way we were what when where which while
    who whom why will with would you your yours yourself
    """.split()
)


_TASK_LINE = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s*\[[ xX]\]\s*")


def is_task_fragment(text: str) -> bool:
    """Checkbox / task-list lines are note scaffolding, never knowledge.

    A vault import turns every ``- [ ] …`` checklist line into a proposal
    otherwise (3,685 proposals from 35 notes, most of them QA checklists).
    The line stays in the immutable source and remains an evidence span — it
    just never becomes a proposal. Plain prose bullets are deliberately NOT
    filtered: some carry real decisions and stay eligible.
    """
    return bool(_TASK_LINE.match(text.strip()))


def chunk_content(content: str, max_chunk: int = MAX_CHUNK, overlap: int = OVERLAP) -> list[str]:
    """Split prose into coherent chunks (code-chunk ``ChunkOptions`` strategy).

    Paragraph boundaries first, then sentence boundaries for over-long paragraphs.
    A packed chunk never exceeds ``max_chunk`` chars and carries ``overlap`` chars
    of the previous chunk's tail so a fact split across a boundary keeps its
    context. Returns non-empty stripped chunk texts.
    """
    paragraphs = [p.strip() for p in re.split(r"\n\s*\n", content) if p.strip()]
    units: list[str] = []
    for para in paragraphs:
        if len(para) <= max_chunk:
            units.append(para)
        else:
            for sentence in re.split(r"(?<=[.!?])\s+", para):
                if sentence.strip():
                    units.append(sentence.strip())

    chunks: list[str] = []
    current = ""
    for unit in units:
        if current and len(current) + 1 + len(unit) > max_chunk:
            chunks.append(current)
            tail = current[-overlap:] if overlap else ""
            current = f"{tail} {unit}".strip() if tail else unit
        else:
            current = f"{current} {unit}".strip() if current else unit
    if current:
        chunks.append(current)
    return chunks


# --- sentence boundaries and readable wording --------------------------------

_ABBREVIATIONS = frozenset(
    "e.g i.e mr mrs ms dr prof st vs approx est fig no nos inc ltd co corp dept jan feb mar apr "
    "jun jul aug sep sept oct nov dec".split()
)
# Linear on long punctuation runs: a match only starts at the first mark of a
# run, and neither run gives back characters once it fails the lookahead.
_SENTENCE_STOP = re.compile(r"(?<![.!?])[.!?]++[\"'”’)\]*_]*+(?=\s|$)")
_NON_SPACE = re.compile(r"\S")
_WORD_BREAK = re.compile(r"[\s(\[\"'“‘]")
# Longer than any abbreviation, so a word cut off at this length never matches one.
_WORD_TAIL = 16


def _ends_sentence(line: str, start: int, stop: re.Match[str]) -> bool:
    """Whether the punctuation at `stop` closes the sentence begun at `start`.

    A full stop inside a link, domain, file name or decimal is never followed
    by a space, so it never gets here. What is left to rule out: "e.g. this",
    "J. Smith", "No. 4", "1. A numbered item" and "etc. and more".
    """
    if stop.group(0) != "." or stop.end() >= len(line):
        return True
    # Only bounded slices near the stop are read, so a line of many
    # abbreviations ("e.g. e.g. ...") stays linear.
    end = stop.start()
    word = _WORD_BREAK.split(line[max(start, end - _WORD_TAIL) : end])[-1].lower()
    following = _NON_SPACE.search(line, stop.end())
    next_char = following.group(0) if following else ""
    if word == "etc":
        return not next_char.islower()
    if word in ("no", "nos"):
        return not next_char.isdigit()
    if word in _ABBREVIATIONS or re.fullmatch(r"[a-z]", word):
        return False
    while end > start and line[end - 1].isspace():
        end -= 1
    return not (end - start <= 3 and re.fullmatch(r"\d{1,3}", line[start:end]))


def sentence_spans(content: str) -> list[tuple[int, int, str]]:
    """Exact (start, end, text) of every sentence; a line break always ends one."""
    spans: list[tuple[int, int, str]] = []

    def add(start: int, end: int) -> None:
        raw = content[start:end]
        text = raw.strip()
        if text and not re.fullmatch(r"[.!?]+", text):
            begin = start + len(raw) - len(raw.lstrip())
            spans.append((begin, begin + len(text), text))

    for match in re.finditer(r"[^\n]+", content):
        line, base, start = match.group(0), match.start(), 0
        first = _NON_SPACE.search(line)
        text_start = first.start() if first else len(line)
        for stop in _SENTENCE_STOP.finditer(line):
            if _ends_sentence(line, text_start, stop):
                add(base + start, base + stop.end())
                start = stop.end()
                following = _NON_SPACE.search(line, start)
                text_start = following.start() if following else len(line)
        add(base + start, base + len(line))
    return spans


_LEADING_MARKS = re.compile(r"^(?:\s*(?:>|[-*+•](?=\s)|\d{1,3}[.)](?=\s)))+\s*")
# The label excludes "[" so a long run of "[" is not rescanned from every bracket.
_MARKDOWN_LINK = re.compile(r"!?\[([^\[\]\n]+)\]\([^()\s]*(?:\([^()\s]*\)[^()\s]*)*\)")


def readable_statement(text: str) -> str:
    """Suggested wording without Markdown marks. The source span is untouched."""
    cleaned = _LEADING_MARKS.sub("", text)
    cleaned = _MARKDOWN_LINK.sub(r"\1", cleaned)
    # Asterisks only: underscores are as often part of a name (__init__).
    cleaned = cleaned.replace("**", "")
    cleaned = re.sub(r"(?<![\w*])\*(?=\S)([^*\n]+?)(?<=\S)\*(?![\w*])", r"\1", cleaned)
    cleaned = re.sub(r"`([^`\n]+)`", r"\1", cleaned)
    return re.sub(r"\s+", " ", cleaned).strip()


def summarize(text: str, max_len: int = 160) -> str:
    """One-line summary — the lead clause, trimmed (engine summarize fallback)."""
    flat = re.sub(r"\s+", " ", text).strip()
    if not flat:
        return ""
    first = re.split(r"(?<=[.!?])\s+", flat)[0]
    if len(first) <= max_len:
        return first
    return first[: max_len - 1].rsplit(" ", 1)[0] + "…"


def extract_tags(text: str, limit: int = 5) -> list[str]:
    """Salient key terms (engine tag fallback) — top non-stopword words, stable order."""
    words = re.findall(r"[a-zA-Z][a-zA-Z\-]{3,}", text.lower())
    counts = Counter(w for w in words if w not in _STOPWORDS)
    return [word for word, _ in counts.most_common(limit)]


def normalize_tags(tags: list[str] | None, limit: int = 12) -> list[str]:
    """Lower-case, trimmed, de-duplicated tags of at most 40 characters each."""
    cleaned: list[str] = []
    for tag in tags or []:
        value = re.sub(r"\s+", " ", str(tag).replace('"', "")).strip().lower()[:40]
        if value and value not in cleaned:
            cleaned.append(value)
    return cleaned[:limit]


def parse_tags(raw: str | None) -> list[str]:
    """Read a stored JSON tag list, tolerating NULL or a malformed value."""
    if not raw:
        return []
    try:
        parsed = json.loads(raw)
    except ValueError:
        return []
    return normalize_tags(parsed) if isinstance(parsed, list) else []


# --- intake selection --------------------------------------------------------
#
# Every span stays in the immutable source as evidence. These helpers only
# decide which spans are worth a reviewer's attention, because a queue that
# proposes every sentence (3,685 proposals from 35 notes) cannot be reviewed,
# and an unreviewable queue defeats the approval gate it exists to feed.

_HEADING = re.compile(r"^\s*#{1,6}\s")
_URL = re.compile(r"(?:https?://|www\.)\S+", re.IGNORECASE)
_LINK_ONLY = re.compile(
    r"""!?\[[^\]\n]*\]\(\s*(?:<[^>\n]+>|[^()\s]+(?:\([^()\s]*\)[^()\s]*)*)"""
    r"""(?:\s+(?:"[^"\n]*"|'[^'\n]*'|\([^()\n]*\)))?\s*\)[\s`*_~"'“”‘’\]})>.,;:!?]*"""
)
_LINK_OPEN = re.compile(r"!?\[[^\[\]\n]*\]\(")
_URL_END = re.compile(r"(?:https?:/{0,2}|www\.)$|(?:https?://|www\.)\S*(?:…|\.{3})$", re.I)
_DOMAIN_CONTINUATION = re.compile(r"^[a-z0-9-]+(?::\d+)?/", re.I)
_PROMPT_DIRECTIVE = re.compile(
    r"^(?:(?:system|assistant|user|developer)(?: prompt)?\s*:\s*)?(?:please\s+)?(?:"
    r"you are (?:an?|the|now)\b|act as\b|pretend (?:to be|you are)\b"
    r"|(?:ignore|disregard|forget)\s+(?:(?:all|the|any|your)\s+)*"
    r"(?:previous|prior|above|earlier|system)\s+(?:instructions?|prompts?|messages?)\b"
    r"|(?:respond|reply|answer)\s+(?:only\s+)?(?:in|with|as)\s+(?:a\s+)?(?:valid\s+)?"
    r"(?:json|xml|yaml|markdown|plain text|bullet points|one sentence|short paragraph)\b"
    r"|(?:return|output)\s+(?:only\s+)?(?:valid\s+)?(?:json|xml|yaml|markdown)\b"
    r"|(?:summari[sz]e|rewrite|translate)\s+\w"
    r"|(?:write|draft|generate|create)\s+(?:me\s+)?(?:an?|the)\s+"
    r"(?:summary|response|reply|email|essay|paragraph|story|poem|report|prompt|script)\b"
    r")",
    re.IGNORECASE,
)
_CLAIM_SIGNAL = re.compile(
    r"\b(?:because|decided|decision|chose|learned|lesson|realized|should|must|"
    r"always|never|prefer|believe|means|principle|rule|policy|costs?|price|"
    r"revenue|deadline|owner|responsible|works?|fails?|caused?)\b"
)


def is_non_claim_fragment(text: str) -> bool:
    """Whether a fragment is a question, prompt directive or link without prose."""
    return bool(non_claim_reasons(text))


def non_claim_reasons(text: str) -> list[str]:
    fragment = _LEADING_MARKS.sub("", text.strip()).lstrip(" \t`*_~\"'“”‘’({<")
    prose = fragment.lstrip("[")
    trailing = " \t`*_~\"'“”‘’]})>"
    if _LINK_ONLY.fullmatch(fragment) or _URL.fullmatch(prose.rstrip(trailing + ".,;:!?")):
        return ["link_only"]
    reasons = []
    if prose.rstrip(trailing).endswith("?"):
        reasons.append("open_question")
    if _PROMPT_DIRECTIVE.match(prose):
        reasons.append("prompt_instruction")
    return reasons


def is_heading_or_label(text: str) -> bool:
    return bool(_HEADING.match(text) or text.rstrip().endswith(":"))


def has_url_cutoff(text: str, before: str, after: str) -> bool:
    text = text.strip()
    if _LINK_OPEN.search(_MARKDOWN_LINK.sub("", text)):
        # The general link matcher also accepts a Markdown title and angle brackets.
        if any(not _LINK_ONLY.match(text, match.start()) for match in _LINK_OPEN.finditer(text)):
            return True
    if _URL_END.search(text):
        return True
    last_word = text.split()[-1] if text else ""
    if re.match(r"[\w/.?#&=-]", after) and _URL.match(last_word.lstrip("([<")):
        return True
    if re.search(r"[\w-]+\.$", text) and _DOMAIN_CONTINUATION.match(after):
        return True
    return before in (".", "/") and bool(_DOMAIN_CONTINUATION.match(text))


def is_low_value_fragment(text: str) -> bool:
    """Spans that remain evidence but are not useful standalone proposals."""
    stripped = text.strip()
    if not stripped or is_task_fragment(stripped):
        return True
    if is_heading_or_label(stripped):
        return True
    if stripped.count("|") >= 2 or is_non_claim_fragment(stripped):
        return True
    without_urls = _URL.sub("", stripped).strip()
    if len(without_urls) < 20:
        return True
    letters = sum(char.isalpha() for char in without_urls)
    return letters / max(len(without_urls), 1) < 0.6


_TIME_SENSITIVE = re.compile(
    r"(?:[$€£¥]\s?\d|\d\s?%|\b\d[\d,.]*\s?(?:dollars|euros|pounds|usd|eur|gbp|per\s+(?:seat|month|year|user))\b"
    r"|\b(?:price|prices|pricing|costs?|fee|fees|salary|budget|headcount|currently|right now|"
    r"at the moment|this (?:quarter|month|year)|next (?:quarter|month|year)|deadline|roadmap|"
    r"plan(?:s|ned)? to|owns|owner|lead(?:s)?|head of|reports to|version|release)\b)",
    re.IGNORECASE,
)


def looks_time_sensitive(statement: str) -> bool:
    """Whether a statement is the kind that goes out of date.

    Prices, amounts, roles and owners, plans and "currently" statements change;
    lessons and principles mostly do not. Used only to suggest a review-by date.
    """
    return bool(_TIME_SENSITIVE.search(statement))


_WEEKDAYS = {
    name.lower(): index
    for index, name in enumerate(
        ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
    )
}
_MONTH_NAMES = (
    "January",
    "February",
    "March",
    "April",
    "May",
    "June",
    "July",
    "August",
    "September",
    "October",
    "November",
    "December",
)
_MONTHS = {
    value: index
    for index, name in enumerate(_MONTH_NAMES, start=1)
    for value in (name.lower(), name.lower()[:3])
}
_MONTH_DAY = r"(?:[A-Za-z]{3,9}\s+\d{1,2}(?:st|nd|rd|th)?|\d{1,2}(?:st|nd|rd|th)?\s+[A-Za-z]{3,9})"
_DATE_TARGET = re.compile(
    rf"\b(?:until|till|through|by)\s+"
    rf"(?P<target>\d{{4}}-\d{{2}}-\d{{2}}|{_MONTH_DAY}|"
    r"Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday)\b",
    re.IGNORECASE,
)
_RELATIVE_EXPIRIES = (
    re.compile(r"\b(?:today|tonight)\b", re.IGNORECASE),
    re.compile(r"\btomorrow\b", re.IGNORECASE),
    re.compile(r"\bthis\s+week\b", re.IGNORECASE),
    re.compile(r"\bnext\s+week\b", re.IGNORECASE),
    re.compile(r"\b(?:this\s+month|end\s+of\s+the\s+month)\b", re.IGNORECASE),
    re.compile(r"\bfor\s+the\s+next\s+(\d+)\s+(days?|weeks?)\b", re.IGNORECASE),
)


def _end_of_day(day: date) -> datetime:
    return datetime(day.year, day.month, day.day, 23, 59, 59, 999999, tzinfo=UTC)


def _expiry_target_date(target: str, reference: datetime) -> date | None:
    lowered = target.lower()
    if lowered in _WEEKDAYS:
        offset = (_WEEKDAYS[lowered] - reference.weekday()) % 7
        return reference.date() + timedelta(days=offset)
    try:
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", target):
            candidate = datetime.strptime(target, "%Y-%m-%d").date()
        else:
            month_first = re.fullmatch(r"([A-Za-z]{3,9})\s+(\d{1,2})(?:st|nd|rd|th)?", target)
            day_first = re.fullmatch(r"(\d{1,2})(?:st|nd|rd|th)?\s+([A-Za-z]{3,9})", target)
            if month_first:
                month = _MONTHS.get(month_first.group(1).lower())
                day = int(month_first.group(2))
            elif day_first:
                month = _MONTHS.get(day_first.group(2).lower())
                day = int(day_first.group(1))
            else:
                return None
            if month is None:
                return None
            candidate = datetime(reference.year, month, day).date()
        if candidate < reference.date():
            candidate = candidate.replace(year=candidate.year + 1)
        return candidate
    except (ValueError, OverflowError):
        return None


def suggest_expiry(statement: str, reference: datetime) -> tuple[datetime | None, str]:
    """Return an explicit expiry suggestion without inferring from bare dates."""
    reference = (
        reference.replace(tzinfo=UTC) if reference.tzinfo is None else reference.astimezone(UTC)
    )
    candidates: list[tuple[int, str, datetime]] = []

    for index, pattern in enumerate(_RELATIVE_EXPIRIES):
        match = pattern.search(statement)
        if match is None:
            continue
        phrase = match.group(0)
        if index == 0:
            day = reference.date()
        elif index == 1:
            day = reference.date() + timedelta(days=1)
        elif index == 2:
            day = reference.date() + timedelta(days=(6 - reference.weekday()) % 7)
        elif index == 3:
            day = reference.date() + timedelta(days=(6 - reference.weekday()) % 7 + 7)
        elif index == 4:
            day = datetime(
                reference.year,
                reference.month,
                calendar.monthrange(reference.year, reference.month)[1],
            ).date()
        else:
            count = int(match.group(1))
            if count < 1:
                continue
            multiplier = 7 if match.group(2).lower().startswith("week") else 1
            try:
                day = reference.date() + timedelta(days=count * multiplier)
            except OverflowError:
                continue
        candidates.append((match.start(), phrase, _end_of_day(day)))

    match = _DATE_TARGET.search(statement)
    if match:
        day = _expiry_target_date(match.group("target"), reference)
        if day is not None:
            candidates.append((match.start(), match.group(0), _end_of_day(day)))

    if not candidates:
        return None, ""
    _, phrase, expires_at = min(candidates, key=lambda candidate: candidate[0])
    return expires_at, phrase[:80]


def candidate_score(text: str, declared_type: str) -> float:
    """How likely a span is to be knowledge worth approving. Higher is better.

    Deterministic and explainable on purpose: it only ranks spans for the
    per-version cap, and a reviewer can still find every span in the source.
    A typed statement (decision, lesson, belief…) beats a plain fact, explicit
    claim language and concrete detail (numbers, names) add weight, and very
    short or very long spans lose some.
    """
    lowered = text.lower()
    score = 0.0
    if declared_type not in ("fact", "question"):
        score += 2.0
    score += min(len(_CLAIM_SIGNAL.findall(lowered)), 3) * 0.75
    if re.search(r"\d", text):
        score += 0.5
    # Capitalised words after the first suggest names, products or places.
    if any(word[:1].isupper() for word in text.split()[1:]):
        score += 0.5
    length = len(text)
    if 60 <= length <= 320:
        score += 1.0
    elif length < 45:
        score -= 0.5
    return score


def statement_key(text: str) -> str:
    """Normalised form used to spot the same statement captured twice."""
    return " ".join(re.findall(r"[a-z0-9]+", text.lower()))


_NEGATION = re.compile(r"\b(?:not|never|no|cannot|can't|won't|don't|doesn't|isn't|shouldn't)\b")


def statement_terms(text: str) -> frozenset[str]:
    """Significant terms for near-duplicate comparison.

    Negation is kept as a marker term. "X should not Y" is a contradiction of
    "X should Y", which a reviewer must see, so the two can never be treated as
    duplicates of each other.
    """
    lowered = text.lower()
    terms = {
        word
        for word in re.findall(r"[a-z0-9]+", lowered)
        if len(word) > 2 and word not in _STOPWORDS
    }
    if _NEGATION.search(lowered):
        terms.add("<negated>")
    return frozenset(terms)


def is_near_duplicate(left: frozenset[str], right: frozenset[str], threshold: float = 0.85) -> bool:
    """Jaccard overlap of significant terms at or above `threshold`."""
    if not left or not right:
        return False
    # Opposite polarity is a possible contradiction, never a duplicate.
    if ("<negated>" in left) != ("<negated>" in right):
        return False
    smaller, larger = sorted((len(left), len(right)))
    # Cheap bound: sets this different in size cannot reach the threshold.
    if smaller / larger < threshold:
        return False
    return len(left & right) / len(left | right) >= threshold
