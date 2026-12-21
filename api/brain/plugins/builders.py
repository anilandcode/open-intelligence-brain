"""Fixed request-body builders and result shapers for manifest HTTP tools."""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import re
from collections.abc import Callable
from email.message import EmailMessage
from email.policy import SMTP
from typing import Any

from . import google


class ToolArgumentError(ValueError):
    """An argument is invalid or unsafe to render into a provider request."""


def _canonical(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()


def _mail(args: dict, *, draft: bool) -> tuple[str, dict]:
    for key in ("subject", "thread_id"):
        value = args.get(key, "")
        if isinstance(value, str) and ("\r" in value or "\n" in value):
            raise ToolArgumentError(f"{key}: CR/LF is not allowed")
    if any("\r" in address or "\n" in address for address in args["to"]):
        raise ToolArgumentError("to: CR/LF is not allowed")
    message = EmailMessage()
    message["To"] = ", ".join(args["to"])
    message["Subject"] = args["subject"]
    message.set_content(args["body"], subtype="plain", charset="utf-8")
    raw = base64.urlsafe_b64encode(message.as_bytes(policy=SMTP)).decode().rstrip("=")
    payload: dict[str, Any] = {"raw": raw}
    if args.get("thread_id"):
        payload["threadId"] = args["thread_id"]
    if draft:
        payload = {"message": payload}
    return "application/json", payload


def _gmail_draft(args: dict) -> tuple[str, dict]:
    return _mail(args, draft=True)


def _gmail_message(args: dict) -> tuple[str, dict]:
    return _mail(args, draft=False)


def _calendar_event(args: dict) -> tuple[str, dict]:
    body: dict[str, Any] = {
        "summary": args["summary"],
        "description": args.get("description", ""),
        "start": {"dateTime": args["start"]},
        "end": {"dateTime": args["end"]},
        "attendees": [{"email": email} for email in args.get("attendees", [])],
        "location": args.get("location", ""),
    }
    return "application/json", body


def _drive_doc(args: dict) -> tuple[str, bytes]:
    boundary = "brain-" + hashlib.sha256(_canonical(args)).hexdigest()[:32]
    metadata = json.dumps(
        {"name": args["title"], "mimeType": "application/vnd.google-apps.document"},
        ensure_ascii=False,
        separators=(",", ":"),
    )
    body = (
        (
            f"--{boundary}\r\n"
            "Content-Type: application/json; charset=UTF-8\r\n\r\n"
            f"{metadata}\r\n"
            f"--{boundary}\r\n"
            "Content-Type: text/plain; charset=UTF-8\r\n\r\n"
        ).encode()
        + args["content"].encode("utf-8")
        + f"\r\n--{boundary}--\r\n".encode()
    )
    return f"multipart/related; boundary={boundary}", body


BUILDERS: dict[str, Callable[[dict], tuple[str, bytes | dict]]] = {
    "gmail.draft": _gmail_draft,
    "gmail.message": _gmail_message,
    "calendar.event": _calendar_event,
    "drive.doc": _drive_doc,
}


def _json_result(value: Any) -> dict:
    return value if isinstance(value, dict) else {"value": value}


def _gmail_result(value: Any) -> dict:
    raw_payload = value.get("payload") if isinstance(value, dict) else None
    payload = raw_payload if isinstance(raw_payload, dict) else {}
    headers = {
        str(header.get("name", "")).lower(): str(header.get("value", ""))
        for header in payload.get("headers") or []
        if isinstance(header, dict)
    }
    try:
        text = google._gmail_text(payload)
    except (AttributeError, TypeError, ValueError, binascii.Error):
        text = ""
    text = text or str(value.get("snippet") or "")
    return {
        "subject": headers.get("subject", ""),
        "from": headers.get("from", ""),
        "to": headers.get("to", ""),
        "date": headers.get("date", ""),
        "text": text[:20_000],
    }


def _docs_result(value: Any) -> dict:
    document = value if isinstance(value, dict) else {}
    body = document.get("body")
    try:
        text = google._doc_text((body if isinstance(body, dict) else {}).get("content") or [])
    except (AttributeError, TypeError, ValueError):
        text = ""
    return {"title": str(document.get("title") or ""), "text": text}


RESULTS: dict[str, Callable[[Any], dict]] = {
    "json": _json_result,
    "gmail.message": _gmail_result,
    "docs.text": _docs_result,
}


def safe_result_name(name: str) -> bool:
    return bool(re.fullmatch(r"[a-z][a-z0-9.]{0,63}", name))
