"""Google read-only pullers, one per service.

Each puller lists what changed since the job's cursor, reads it as plain text
and returns it with a new cursor. Pullers never write: the sync runner turns
what they return into source versions and proposals. Every request goes through
`_get`, and every service needs only its own read-only scope.
"""

from __future__ import annotations

import base64
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import quote

from .. import connectors
from ..connectors import ConnectorError

MAX_ITEMS = 25
FIRST_SYNC_DAYS = 30
# Calendar refuses an updatedMin far in the past, so its first look-back is shorter.
CALENDAR_FIRST_SYNC_DAYS = 14
GMAIL_LIST_CAP = 500
MAX_SHEET_TABS = 5
MAX_TASK_LISTS = 10

DRIVE = "https://www.googleapis.com/drive/v3/files"
GMAIL = "https://gmail.googleapis.com/gmail/v1/users/me/messages"
DOC = "application/vnd.google-apps.document"
SHEET = "application/vnd.google-apps.spreadsheet"
SLIDES = "application/vnd.google-apps.presentation"
NATIVE = (DOC, SHEET, SLIDES)


@dataclass(frozen=True)
class SyncedDoc:
    external_id: str
    title: str
    content: str
    # The provider's own change marker; a different value means fetch again.
    modified: str


@dataclass(frozen=True)
class Pull:
    docs: list[SyncedDoc]
    cursor: str


def _get(url: str, token: str, params: dict | None = None, *, as_text: bool = False) -> Any:
    """Single provider chokepoint (mocked in tests)."""
    response = connectors._http_get(url, token, params=params)
    if as_text:
        return response.text
    try:
        return response.json()
    except ValueError as exc:
        raise ConnectorError("Provider sent an unreadable response") from exc


def _since(cursor: str, now: datetime, days: int = FIRST_SYNC_DAYS) -> str:
    if cursor:
        return cursor
    return (now - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")


def _lines(*pairs: tuple[str, Any]) -> str:
    return "\n".join(f"{label}: {value}" for label, value in pairs if value)


def _gmail_text(part: dict) -> str:
    data = (part.get("body") or {}).get("data")
    if part.get("mimeType") == "text/plain" and data:
        return base64.urlsafe_b64decode(data + "=" * (-len(data) % 4)).decode("utf-8", "replace")
    for child in part.get("parts") or []:
        text = _gmail_text(child)
        if text:
            return text
    return ""


def pull_gmail(token: str, cursor: str, now: datetime) -> Pull:
    query = f"after:{cursor}" if cursor else f"newer_than:{FIRST_SYNC_DAYS}d"
    ids: list[str] = []
    page = ""
    while len(ids) < GMAIL_LIST_CAP:
        params: dict[str, Any] = {"q": query, "maxResults": 100}
        if page:
            params["pageToken"] = page
        listing = _get(GMAIL, token, params)
        ids += [m["id"] for m in listing.get("messages") or []]
        page = listing.get("nextPageToken") or ""
        if not page:
            break
    # Gmail lists newest first; take the oldest so the cursor only moves forward.
    oldest_first = list(reversed(ids[:GMAIL_LIST_CAP]))[:MAX_ITEMS]
    newest = int(cursor or 0)
    docs = []
    for message_id in oldest_first:
        message = _get(f"{GMAIL}/{message_id}", token, {"format": "full"})
        payload = message.get("payload") or {}
        headers = {h["name"].lower(): h["value"] for h in payload.get("headers") or []}
        sent = int(message.get("internalDate") or 0)
        newest = max(newest, sent // 1000)
        body = _gmail_text(payload) or message.get("snippet", "")
        header = _lines(
            ("From", headers.get("from")),
            ("To", headers.get("to")),
            ("Date", headers.get("date")),
            ("Subject", headers.get("subject")),
        )
        docs.append(
            SyncedDoc(
                external_id=f"gmail:{message_id}",
                title=headers.get("subject") or "(no subject)",
                content=f"{header}\n\n{body}".strip(),
                modified=str(message.get("internalDate") or ""),
            )
        )
    return Pull(docs, str(newest) if newest else cursor)


def _drive_changed(token: str, cursor: str, now: datetime, mime: str = "") -> list[dict]:
    # ">=" so files sharing the cursor's timestamp are not skipped; the runner
    # drops ones it already has by their change marker.
    query = ["trashed = false", f"modifiedTime >= '{_since(cursor, now)}'"]
    if mime:
        query.append(f"mimeType = '{mime}'")
    else:
        # Docs, Sheets and Slides have their own switches and scopes.
        query += [f"mimeType != '{native}'" for native in NATIVE]
    listing = _get(
        DRIVE,
        token,
        {
            "q": " and ".join(query),
            "orderBy": "modifiedTime",
            "pageSize": MAX_ITEMS,
            "fields": "files(id,name,mimeType,modifiedTime)",
        },
    )
    return (listing.get("files") or [])[:MAX_ITEMS]


def _newest(files: list[dict], cursor: str, key: str) -> str:
    return max([cursor, *(str(f.get(key) or "") for f in files)])


def pull_drive(token: str, cursor: str, now: datetime) -> Pull:
    files = _drive_changed(token, cursor, now)
    docs = []
    for file in files:
        if not file.get("mimeType", "").startswith("text/"):
            continue
        text = _get(f"{DRIVE}/{file['id']}", token, {"alt": "media"}, as_text=True)
        docs.append(
            SyncedDoc(
                f"drive:{file['id']}", file.get("name", ""), text, file.get("modifiedTime", "")
            )
        )
    return Pull(docs, _newest(files, cursor, "modifiedTime"))


def _doc_text(elements: list[dict]) -> str:
    out: list[str] = []
    for element in elements or []:
        paragraph = element.get("paragraph")
        if paragraph:
            out.append(
                "".join(
                    (run.get("textRun") or {}).get("content", "")
                    for run in paragraph.get("elements") or []
                )
            )
        for row in (element.get("table") or {}).get("tableRows") or []:
            for cell in row.get("tableCells") or []:
                out.append(_doc_text(cell.get("content") or []))
    return "".join(out)


def pull_docs(token: str, cursor: str, now: datetime) -> Pull:
    files = _drive_changed(token, cursor, now, DOC)
    docs = []
    for file in files:
        document = _get(f"https://docs.googleapis.com/v1/documents/{file['id']}", token)
        text = _doc_text((document.get("body") or {}).get("content") or [])
        title = document.get("title") or file.get("name", "")
        docs.append(SyncedDoc(f"docs:{file['id']}", title, text, file.get("modifiedTime", "")))
    return Pull(docs, _newest(files, cursor, "modifiedTime"))


def pull_sheets(token: str, cursor: str, now: datetime) -> Pull:
    files = _drive_changed(token, cursor, now, SHEET)
    base = "https://sheets.googleapis.com/v4/spreadsheets"
    docs = []
    for file in files:
        meta = _get(f"{base}/{file['id']}", token, {"fields": "sheets.properties.title"})
        parts = []
        for sheet in (meta.get("sheets") or [])[:MAX_SHEET_TABS]:
            tab = (sheet.get("properties") or {}).get("title", "")
            values = _get(f"{base}/{file['id']}/values/{quote(repr_range(tab), safe='')}", token)
            rows = ["\t".join(str(cell) for cell in row) for row in values.get("values") or []]
            parts.append(f"## {tab}\n" + "\n".join(rows))
        docs.append(
            SyncedDoc(
                f"sheets:{file['id']}",
                file.get("name", ""),
                "\n\n".join(parts),
                file.get("modifiedTime", ""),
            )
        )
    return Pull(docs, _newest(files, cursor, "modifiedTime"))


def repr_range(tab: str) -> str:
    """A whole-tab A1 range; quotes inside a tab name are doubled."""
    return "'" + tab.replace("'", "''") + "'"


def pull_slides(token: str, cursor: str, now: datetime) -> Pull:
    files = _drive_changed(token, cursor, now, SLIDES)
    docs = []
    for file in files:
        deck = _get(f"https://slides.googleapis.com/v1/presentations/{file['id']}", token)
        slides = []
        for number, slide in enumerate(deck.get("slides") or [], start=1):
            texts = [
                (run.get("textRun") or {}).get("content", "")
                for element in slide.get("pageElements") or []
                for run in ((element.get("shape") or {}).get("text") or {}).get("textElements")
                or []
            ]
            slides.append(f"Slide {number}\n" + "".join(texts).strip())
        title = deck.get("title") or file.get("name", "")
        docs.append(
            SyncedDoc(
                f"slides:{file['id']}", title, "\n\n".join(slides), file.get("modifiedTime", "")
            )
        )
    return Pull(docs, _newest(files, cursor, "modifiedTime"))


def _when(value: dict | None) -> str:
    value = value or {}
    return str(value.get("dateTime") or value.get("date") or "")


def pull_calendar(token: str, cursor: str, now: datetime) -> Pull:
    listing = _get(
        "https://www.googleapis.com/calendar/v3/calendars/primary/events",
        token,
        {
            "updatedMin": _since(cursor, now, CALENDAR_FIRST_SYNC_DAYS),
            "orderBy": "updated",
            "singleEvents": "true",
            "showDeleted": "false",
            "maxResults": MAX_ITEMS,
        },
    )
    events = (listing.get("items") or [])[:MAX_ITEMS]
    docs = []
    for event in events:
        attendees = ", ".join(a.get("email", "") for a in event.get("attendees") or [])
        header = _lines(
            ("Event", event.get("summary")),
            ("Starts", _when(event.get("start"))),
            ("Ends", _when(event.get("end"))),
            ("Where", event.get("location")),
            ("Organizer", (event.get("organizer") or {}).get("email")),
            ("Attendees", attendees),
        )
        docs.append(
            SyncedDoc(
                f"calendar:{event['id']}",
                event.get("summary") or "Calendar event",
                f"{header}\n\n{event.get('description') or ''}".strip(),
                event.get("updated", ""),
            )
        )
    return Pull(docs, _newest(events, cursor, "updated"))


def pull_contacts(token: str, cursor: str, now: datetime) -> Pull:
    listing = _get(
        "https://people.googleapis.com/v1/people/me/connections",
        token,
        {
            "personFields": "names,emailAddresses,phoneNumbers,organizations,biographies,metadata",
            "pageSize": 100,
            "sortOrder": "LAST_MODIFIED_DESCENDING",
        },
    )
    docs = []
    for person in listing.get("connections") or []:
        name = ((person.get("names") or [{}])[0]).get("displayName", "")
        organization = (person.get("organizations") or [{}])[0]
        content = _lines(
            ("Name", name),
            ("Email", ", ".join(e.get("value", "") for e in person.get("emailAddresses") or [])),
            ("Phone", ", ".join(p.get("value", "") for p in person.get("phoneNumbers") or [])),
            ("Organization", organization.get("name")),
            ("Title", organization.get("title")),
            ("Notes", ((person.get("biographies") or [{}])[0]).get("value")),
        )
        sources = (person.get("metadata") or {}).get("sources") or [{}]
        docs.append(
            SyncedDoc(
                f"contacts:{person.get('resourceName', '')}",
                name or "Contact",
                content,
                str(sources[0].get("updateTime") or person.get("etag") or ""),
            )
        )
    return Pull(docs, cursor)


def pull_tasks(token: str, cursor: str, now: datetime) -> Pull:
    base = "https://tasks.googleapis.com/tasks/v1"
    lists = _get(f"{base}/users/@me/lists", token, {"maxResults": 20}).get("items") or []
    found: list[tuple[dict, str]] = []
    for task_list in lists[:MAX_TASK_LISTS]:
        listing = _get(
            f"{base}/lists/{quote(task_list['id'], safe='')}/tasks",
            token,
            {
                "updatedMin": _since(cursor, now),
                "showCompleted": "true",
                "showHidden": "true",
                "maxResults": 100,
            },
        )
        found += [(task, task_list.get("title", "")) for task in listing.get("items") or []]
    found.sort(key=lambda pair: pair[0].get("updated", ""))
    taken = found[:MAX_ITEMS]
    docs = [
        SyncedDoc(
            f"tasks:{task['id']}",
            task.get("title") or "Task",
            (
                _lines(
                    ("Task", task.get("title")),
                    ("List", list_title),
                    ("Status", task.get("status")),
                    ("Due", task.get("due")),
                )
                + f"\n\n{task.get('notes') or ''}"
            ).strip(),
            task.get("updated", ""),
        )
        for task, list_title in taken
    ]
    return Pull(docs, _newest([task for task, _ in taken], cursor, "updated"))


PULLERS: dict[str, Callable[[str, str, datetime], Pull]] = {
    "gmail": pull_gmail,
    "drive": pull_drive,
    "calendar": pull_calendar,
    "docs": pull_docs,
    "sheets": pull_sheets,
    "slides": pull_slides,
    "contacts": pull_contacts,
    "tasks": pull_tasks,
}


def pull(service: str, token: str, cursor: str, now: datetime | None = None) -> Pull:
    puller = PULLERS.get(service)
    if puller is None:
        raise ConnectorError(f"No Google puller for {service}")
    return puller(token, cursor, now or datetime.now(UTC))
