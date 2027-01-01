"""Open Intelligence Brain CLI.

Developer command-line interface for Open Intelligence Brain:
Search, ask, ingest, review, and govern agent memory directly from the terminal.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

from .client import Brain, BrainError
from .oauth import OAuthCallbackServer

# ANSI styling
USE_COLOR = sys.stdout.isatty() and "NO_COLOR" not in os.environ


def color(text: str, code: str) -> str:
    if not USE_COLOR:
        return text
    return f"\033[{code}m{text}\033[0m"


def bold(text: str) -> str:
    return color(text, "1")


def dim(text: str) -> str:
    return color(text, "2")


def green(text: str) -> str:
    return color(text, "32")


def yellow(text: str) -> str:
    return color(text, "33")


def red(text: str) -> str:
    return color(text, "31")


def cyan(text: str) -> str:
    return color(text, "36")


def magenta(text: str) -> str:
    return color(text, "35")


def _terminal_safe(value: Any) -> str:
    """Strip ESC and other C0/C1 controls (keeping newline and tab) from display text."""
    return "".join(
        character
        for character in str(value)
        if character in "\n\t"
        or not (ord(character) < 0x20 or 0x7F <= ord(character) <= 0x9F)
    )


def _terminal_safe_data(value: Any) -> Any:
    if isinstance(value, str):
        return _terminal_safe(value)
    if isinstance(value, dict):
        return {
            _terminal_safe_data(key): _terminal_safe_data(item)
            for key, item in value.items()
        }
    if isinstance(value, (list, tuple)):
        return type(value)(_terminal_safe_data(item) for item in value)
    return value


def get_client(args: argparse.Namespace) -> Brain:
    base_url = args.url or os.environ.get("OPENBRAIN_URL", "http://localhost:8000")
    session = os.environ.get("BRAIN_SESSION")
    if session:
        workspace = args.workspace or os.environ.get("OPENBRAIN_WORKSPACE")
        return Brain(base_url=base_url, session=session, workspace_id=workspace)
    api_key = args.token or os.environ.get("OPENBRAIN_TOKEN", "local-dev-token")
    workspace = args.workspace or os.environ.get("OPENBRAIN_WORKSPACE")
    return Brain(base_url=base_url, api_key=api_key, workspace_id=workspace)


def cmd_status(args: argparse.Namespace) -> int:
    client = get_client(args)
    start = time.perf_counter()
    try:
        health = client.health()
        latency_ms = (time.perf_counter() - start) * 1000
    except (BrainError, OSError) as exc:
        if args.json:
            print(json.dumps({"status": "unreachable", "error": str(exc)}))
        else:
            print(f"{bold('Open Intelligence Brain')}: {red('OFFLINE')}")
            print(f"Target URL: {client.base_url}")
            print(f"Error: {_terminal_safe(exc)}")
        return 1

    policy = None
    try:
        policy = client.get_policy()
    except BrainError:
        policy = None

    if args.json:
        print(
            json.dumps(
                {
                    "status": "online",
                    "health": health,
                    "url": client.base_url,
                    "latency_ms": round(latency_ms, 2),
                    "workspace": client.workspace_id,
                    "policy": policy,
                },
                indent=2,
            )
        )
        return 0

    policy = _terminal_safe_data(policy)
    print(
        f"{bold('Open Intelligence Brain')} v2.20.0: {green('● ONLINE')} {dim(f'({latency_ms:.1f}ms)')}"
    )
    print(f"  {dim('URL:')}       {client.base_url}")
    print(f"  {dim('Workspace:')} {client.workspace_id}")
    if policy:
        auto_status = (
            green("Enabled")
            if policy.get("auto_approve_enabled")
            else yellow("Disabled (Human review)")
        )
        print(f"  {dim('Auto-Gov:')}  {auto_status}")
        print(
            f"  {dim('Mode:')}      {policy.get('capture_approval_mode', 'always_review')}"
        )
        if policy.get("auto_approve_enabled"):
            print(f"  {dim('Allowed:')}   {policy.get('auto_approve_types')}")
            print(f"  {dim('Max Sens:')}  {policy.get('auto_approve_max_sensitivity')}")
    return 0


def cmd_search(args: argparse.Namespace) -> int:
    client = get_client(args)
    try:
        results = client.search(
            query=args.query,
            limit=args.limit,
            as_of=args.as_of,
            known_at=args.known_at,
            include_superseded=args.include_superseded,
        )
    except BrainError as exc:
        print(f"{red('Search failed')}: {_terminal_safe(exc)}", file=sys.stderr)
        return 1

    if args.json:
        print(json.dumps(results, indent=2))
        return 0
    results = _terminal_safe_data(results)

    if not results:
        print(f"{yellow('No knowledge atoms matched query:')} {args.query!r}")
        return 0

    query_label = f" for {bold(repr(args.query))}" if args.query else ""
    as_of_label = f" {dim(f'[as of {args.as_of}]')}" if args.as_of else ""
    print(
        f"{bold('Found')} {green(str(len(results)))} {bold('canonical facts')}{query_label}{as_of_label}:"
    )
    print()

    for item in results:
        kid = item.get("id", "")
        statement = item.get("statement", "")
        ktype = item.get("type", "fact")
        excerpt = item.get("source_excerpt", "")
        superseded_by = item.get("superseded_by")
        valid_from = item.get("valid_from")

        status_tag = red("[SUPERSEDED]") if superseded_by else green("[ACTIVE]")
        type_badge = cyan(f"[{ktype.upper()}]")

        print(f"  {bold(kid)} {type_badge} {status_tag}")
        print(f"    {bold(statement)}")
        if excerpt and excerpt != statement:
            print(f"    {dim('Source:')} {dim(excerpt[:120])}")
        if valid_from:
            print(f"    {dim('Valid From:')} {valid_from}")
        if superseded_by:
            print(f"    {yellow('Superseded By:')} {superseded_by}")
        print()
    return 0


def cmd_ask(args: argparse.Namespace) -> int:
    client = get_client(args)
    try:
        res = client.ask(args.question)
    except BrainError as exc:
        print(f"{red('Ask failed')}: {_terminal_safe(exc)}", file=sys.stderr)
        return 1

    if args.json:
        print(json.dumps(res, indent=2))
        return 0

    res = _terminal_safe_data(res)
    answer = res.get("answer", "")
    grounded = res.get("grounded", False)
    citations = res.get("citations", [])

    status_tag = green("● GROUNDED") if grounded else yellow("⚠ UNGROUNDED / ABSTAINED")
    print(f"{bold('Status:')} {status_tag}")
    print()
    print(f"{bold('Answer:')}")
    print(answer)
    print()

    if citations:
        print(f"{bold('Citations')} ({len(citations)}):")
        for cit in citations:
            kid = cit.get("id", "")
            stmt = cit.get("statement", "")
            print(f"  • {cyan(kid)}: {stmt}")
    return 0


def cmd_ingest(args: argparse.Namespace) -> int:
    client = get_client(args)
    target = args.target

    # Determine if target is a file or literal text
    path = Path(target)
    if path.is_file():
        content = path.read_text(encoding="utf-8")
        title = args.title or path.name
    else:
        content = target
        title = args.title or (content.strip().split("\n")[0][:60] or "Captured Note")

    try:
        res = client.add(
            content=content,
            title=title,
            kind=args.kind,
            sensitivity=args.sensitivity,
        )
    except BrainError as exc:
        print(f"{red('Ingestion failed')}: {_terminal_safe(exc)}", file=sys.stderr)
        return 1

    if args.json:
        print(json.dumps(res, indent=2))
        return 0

    source_id = res.get("id", "")
    res = _terminal_safe_data(res)
    title = res.get("title", "")
    chash = res.get("content_hash", "")
    proposals_count = res.get("proposals_count", 0)

    try:
        all_proposals = client.proposals(status="proposed")
        proposals = _terminal_safe_data(
            [p for p in all_proposals if p.get("source_id") == source_id]
        )
    except BrainError:
        proposals = []

    print(f"{green('✔ Ingested source:')} {bold(res.get('id', ''))} — {title}")
    if chash:
        print(f"  {dim('Hash:')}        {chash[:16]}...")
    print(
        f"  {dim('Proposals:')}   {len(proposals) or proposals_count} extracted candidates"
    )
    print()

    auto_approved_count = 0
    for p in proposals:
        pid = p.get("id", "")
        stmt = p.get("statement", "")
        ptype = p.get("type", "fact")
        pstatus = p.get("status", "proposed")
        conflict_id = p.get("conflict_with_id")
        conflict_note = p.get("conflict_note")

        if pstatus == "approved":
            auto_approved_count += 1
            print(
                f"  {green('✔ [AUTO-APPROVED]')} {cyan(f'[{ptype.upper()}]')} {bold(stmt)}"
            )
        elif conflict_id:
            print(
                f"  {yellow('⚠ [CONFLICT RADAR]')} {cyan(f'[{ptype.upper()}]')} {bold(stmt)}"
            )
            print(f"    {red('Conflict with:')} {conflict_id}")
            print(f"    {dim('Radar note:')}    {conflict_note}")
        else:
            print(
                f"  {magenta('? [PENDING REVIEW]')} {cyan(f'[{ptype.upper()}]')} {bold(stmt)}"
            )
            print(f"    {dim('Proposal ID:')}  {pid}")

    if auto_approved_count > 0:
        print()
        print(
            f"{green(f'Deterministic policy auto-approved {auto_approved_count} proposal(s).')}"
        )
    elif proposals:
        print()
        print(f"{dim('Review pending items with:')} {bold('openbrain review')}")
    return 0


def cmd_import_chats(args: argparse.Namespace) -> int:
    client = get_client(args)
    try:
        if args.all or args.conversation_ids:
            result = client.import_chats(
                args.file,
                conversation_ids=args.conversation_ids,
                all=args.all,
                include_assistant=args.include_assistant,
                sensitivity=args.sensitivity,
            )
            if args.json:
                print(json.dumps(result, indent=2))
                return 0
            result = _terminal_safe_data(result)
            print(
                f"{green('✔ Chat import complete:')} "
                f"{len(result.get('created', []))} source part(s) created, "
                f"{len(result.get('skipped', []))} skipped."
            )
            for source in result.get("created", []):
                print(
                    f"  {cyan(source.get('source_id', ''))} — "
                    f"{_safe_chat_label(source.get('title', ''))} "
                    f"({source.get('proposals', 0)} proposals)"
                )
            for skipped in result.get("skipped", []):
                print(
                    f"  {yellow('Skipped')} "
                    f"{_safe_chat_label(skipped.get('external_id', ''))}: "
                    f"{skipped.get('reason', '')}"
                )
            return 0

        preview = client.preview_chat_import(args.file)
        if args.json:
            print(json.dumps(preview, indent=2))
            return 0
        preview = _terminal_safe_data(preview)
        print(f"{bold('Chat export preview')} — {preview.get('provider', 'unknown')}")
        print("ID | TITLE | CREATED | USER TURNS | ASSISTANT TURNS | CHARS")
        for row in preview.get("conversations", []):
            values = [
                row.get("external_id", ""),
                row.get("title", ""),
                row.get("created_at") or "",
                row.get("user_turns", 0),
                row.get("assistant_turns", 0),
                row.get("chars", 0),
            ]
            safe = [_safe_chat_label(value) for value in values]
            print(" | ".join(safe))
        print(
            f"\n{preview.get('total', 0)} conversation(s) found. "
            "Nothing was imported. Rerun with --select ID or --all."
        )
        return 0
    except (BrainError, OSError) as exc:
        print(f"{red('Chat import failed')}: {_terminal_safe(exc)}", file=sys.stderr)
        return 1


def _safe_chat_label(value: Any) -> str:
    printable = "".join(
        character for character in str(value) if character.isprintable()
    )
    return " ".join(printable.split())


def cmd_review(args: argparse.Namespace) -> int:
    client = get_client(args)

    # Single approve / reject commands
    if args.approve:
        try:
            res = _terminal_safe_data(client.approve(args.approve))
            print(
                f"{green('✔ Approved proposal')} {bold(args.approve)} -> {cyan(res.get('id', ''))}"
            )
            return 0
        except BrainError as exc:
            print(f"{red('Failed to approve')}: {_terminal_safe(exc)}", file=sys.stderr)
            return 1

    if args.reject:
        try:
            res = client.reject(args.reject, reason=args.reason or "Rejected via CLI")
            print(f"{yellow('✖ Rejected proposal')} {bold(args.reject)}")
            return 0
        except BrainError as exc:
            print(f"{red('Failed to reject')}: {_terminal_safe(exc)}", file=sys.stderr)
            return 1

    try:
        pending = client.proposals(status=args.status)
    except BrainError as exc:
        print(
            f"{red('Failed to list proposals')}: {_terminal_safe(exc)}", file=sys.stderr
        )
        return 1

    if args.json:
        print(json.dumps(pending, indent=2))
        return 0
    pending_ids = [p["id"] for p in pending]
    pending = _terminal_safe_data(pending)

    if not pending:
        print(f"{green('✔ Inbox zero!')} No proposals awaiting review.")
        return 0

    if args.batch_approve:
        pids = pending_ids
        print(f"Batch approving {len(pids)} proposals...")
        client.batch_approve(pids)
        print(f"{green(f'✔ Approved {len(pids)} proposals.')}")
        return 0

    if not args.interactive and not sys.stdin.isatty():
        # Non-interactive list
        print(f"{bold('Pending Proposals')} ({len(pending)}):")
        print()
        for p in pending:
            conflict_tag = red(" [CONFLICT]") if p.get("conflict_with_id") else ""
            ptype = p.get("type", "").upper()
            print(f"  {bold(p['id'])} {cyan(f'[{ptype}]')}{conflict_tag}")
            print(f"    {bold(p.get('statement', ''))}")
            if p.get("conflict_note"):
                print(f"    {yellow('Radar:')} {p['conflict_note']}")
            print()
        return 0

    # Interactive review loop
    print(f"{bold('Open Intelligence Brain')} — Interactive Proposal Review")
    print(
        f"Reviewing {len(pending)} candidate facts. Actions: [a]pprove, [r]eject, [s]kip, [q]uit"
    )
    print("=" * 70)
    print()

    for idx, (pid, p) in enumerate(zip(pending_ids, pending), 1):
        stmt = p.get("statement", "")
        ptype = p.get("type", "fact")
        rationale = p.get("rationale", "")
        conflict_id = p.get("conflict_with_id")
        conflict_note = p.get("conflict_note")
        critic_notes = p.get("critic_notes", "")

        print(
            f"{dim(f'[{idx}/{len(pending)}]')} {bold(p['id'])} {cyan(f'[{ptype.upper()}]')}"
        )
        print(f"  {bold('Statement:')} {stmt}")
        if rationale:
            print(f"  {dim('Rationale:')} {rationale}")
        if conflict_id:
            print(f"  {yellow('⚠ CONFLICT RADAR:')} Contradicts {bold(conflict_id)}")
            print(f"    {yellow(conflict_note)}")
        if critic_notes and critic_notes != "[]":
            print(f"  {magenta('Critic notes:')} {critic_notes}")

        while True:
            try:
                choice = input(f"{bold('Action [a/r/s/q]? ')}").strip().lower()
            except (EOFError, KeyboardInterrupt):
                print("\nReview session ended.")
                return 0

            if choice in ("a", "approve"):
                try:
                    res = _terminal_safe_data(client.approve(pid))
                    print(f"  {green('✔ Approved')} -> {cyan(res.get('id', ''))}\n")
                except BrainError as exc:
                    print(f"  {red('Error approving:')} {_terminal_safe(exc)}\n")
                break
            elif choice in ("r", "reject"):
                try:
                    client.reject(pid, reason="Rejected via CLI interactive review")
                    print(f"  {yellow('✖ Rejected')}\n")
                except BrainError as exc:
                    print(f"  {red('Error rejecting:')} {_terminal_safe(exc)}\n")
                break
            elif choice in ("s", "skip"):
                print(f"  {dim('Skipped')}\n")
                break
            elif choice in ("q", "quit", "exit"):
                print("Review session stopped.")
                return 0
            else:
                print("  Invalid choice. Enter 'a', 'r', 's', or 'q'.")

    print(f"{green('All proposals in batch processed!')}")
    return 0


def cmd_profile(args: argparse.Namespace) -> int:
    client = get_client(args)
    if args.rebuild:
        profile = client.rebuild_profile(limit=args.limit, user_id=args.user_id)
    else:
        profile = client.get_profile(limit=args.limit, user_id=args.user_id)

    if args.json:
        print(json.dumps(profile, indent=2))
        return 0
    profile = _terminal_safe_data(profile)

    static_items = profile.get("static") or []
    dynamic_items = profile.get("dynamic") or []
    version = profile.get("version", 1)
    generator = profile.get("generator", "deterministic")
    built_at = profile.get("built_at", "")
    print(
        f"{bold('Owner Profile')} {dim(f'(v{version} · {generator} · built {built_at})')}"
    )
    if not static_items and not dynamic_items:
        print(f"  {dim('No approved canonical knowledge yet.')}")
        return 0

    print(f"\n{bold(cyan('Static'))} {dim(f'({len(static_items)})')}")
    if static_items:
        for entry in static_items:
            kid = entry.get("knowledge_id", "")
            print(f"  - {entry.get('text', '')} {dim(f'[{kid}]')}")
    else:
        print(f"  {dim('(none)')}")

    print(f"\n{bold(magenta('Dynamic'))} {dim(f'({len(dynamic_items)})')}")
    if dynamic_items:
        for entry in dynamic_items:
            kid = entry.get("knowledge_id", "")
            print(f"  - {entry.get('text', '')} {dim(f'[{kid}]')}")
    else:
        print(f"  {dim('(none)')}")
    return 0


def cmd_policy(args: argparse.Namespace) -> int:
    client = get_client(args)
    if args.action == "get":
        policy = client.get_policy()
        if args.json:
            print(json.dumps(policy, indent=2))
        else:
            print(f"{bold('Workspace Policy')} ({client.workspace_id}):")
            for k, v in _terminal_safe_data(policy).items():
                print(f"  {dim(f'{k}:'):<32} {v}")
        return 0

    if args.action == "set":
        updates: dict[str, Any] = {}
        if args.capture_approval_mode is not None:
            updates["capture_approval_mode"] = args.capture_approval_mode
        if args.auto_approve is not None:
            updates["auto_approve_enabled"] = args.auto_approve.lower() in (
                "true",
                "1",
                "yes",
            )
        if args.types is not None:
            updates["auto_approve_types"] = args.types
        if args.max_sensitivity is not None:
            updates["auto_approve_max_sensitivity"] = args.max_sensitivity
        if args.clean_critic is not None:
            updates["require_clean_critic"] = args.clean_critic.lower() in (
                "true",
                "1",
                "yes",
            )
        if args.zero_conflicts is not None:
            updates["require_zero_conflicts"] = args.zero_conflicts.lower() in (
                "true",
                "1",
                "yes",
            )

        if not updates:
            print(f"{yellow('No policy updates specified.')}")
            return 1

        policy = client.update_policy(**updates)
        if "detail" in policy:
            if args.json:
                print(json.dumps(policy, indent=2))
            else:
                print(f"Policy update failed: {_terminal_safe(policy['detail'])}")
            return 1
        if args.json:
            print(json.dumps(policy, indent=2))
        else:
            print(f"{green('✔ Policy updated successfully:')}")
            for k, v in updates.items():
                print(f"  {dim(f'{k}:')} {v}")
        return 0
    return 1


def cmd_reindex(args: argparse.Namespace) -> int:
    client = get_client(args)
    try:
        res = client.reindex()
        if args.json:
            print(json.dumps(res, indent=2))
        else:
            res = _terminal_safe_data(res)
            print(
                f"{green('✔ Reindexing triggered:')} {res.get('message', 'Complete')}"
            )
            print(f"  {dim('Embedded count:')} {res.get('embedded_count', 0)}")
            print(f"  {dim('FTS synced:')}    {res.get('fts_synced', True)}")
        return 0
    except BrainError as exc:
        print(f"{red('Reindex failed')}: {_terminal_safe(exc)}", file=sys.stderr)
        return 1


def cmd_agents_list(args: argparse.Namespace) -> int:
    client = get_client(args)
    try:
        tokens = client.list_tokens()
    except BrainError as exc:
        print(
            f"{red('Agent token listing failed')}: {_terminal_safe(exc)}",
            file=sys.stderr,
        )
        return 1
    if args.json:
        print(json.dumps(tokens, indent=2))
        return 0
    if not tokens:
        print("No agent tokens.")
        return 0
    for token in _terminal_safe_data(tokens):
        label = token.get("name") or token.get("principal_preview", token.get("id", ""))
        ceiling = token.get("max_sensitivity") or "role default"
        state = "revoked" if token.get("revoked_at") else "active"
        print(
            f"{bold(label)} [{token.get('role', 'member')}, {ceiling}, {state}] "
            f"{dim(token.get('principal_preview', ''))}"
        )
    return 0


def cmd_agents_create(args: argparse.Namespace) -> int:
    client = get_client(args)
    scopes = (
        [scope.strip() for scope in args.scopes.split(",") if scope.strip()]
        if args.scopes
        else None
    )
    try:
        token = client.create_token(
            name=args.name,
            role=args.role,
            scopes=scopes,
            max_sensitivity=args.max_sensitivity,
            expires_in_hours=args.expires_in_hours,
        )
    except BrainError as exc:
        print(
            f"{red('Agent token creation failed')}: {_terminal_safe(exc)}",
            file=sys.stderr,
        )
        return 1
    if args.json:
        print(json.dumps(token, indent=2))
    else:
        token = _terminal_safe_data(token)
        print("Save this token now; it cannot be shown again.")
        print(f"Name: {token.get('name', args.name)}")
        print(f"Token: {token.get('principal', '')}")
    return 0


def cmd_agents_revoke(args: argparse.Namespace) -> int:
    client = get_client(args)
    try:
        client.revoke_token(args.credential_id)
    except BrainError as exc:
        print(
            f"{red('Agent token revocation failed')}: {_terminal_safe(exc)}",
            file=sys.stderr,
        )
        return 1
    if args.json:
        print(json.dumps({"revoked": args.credential_id}))
    else:
        print(f"{green('✔ Revoked agent token:')} {bold(args.credential_id)}")
    return 0


def cmd_agents_activity(args: argparse.Namespace) -> int:
    client = get_client(args)
    try:
        activity = client.agent_activity(actor=args.actor, limit=args.limit)
    except BrainError as exc:
        print(
            f"{red('Agent activity fetch failed')}: {_terminal_safe(exc)}",
            file=sys.stderr,
        )
        return 1
    if args.json:
        print(json.dumps(activity, indent=2))
    else:
        for event in _terminal_safe_data(activity):
            print(
                f"{event.get('created_at', '')} {event.get('actor') or 'unknown'} "
                f"[{event.get('context', '')}] {event.get('query', '')}"
            )
            print(f"  {event.get('statement', '')}")
    return 0


def cmd_export(args: argparse.Namespace) -> int:
    if args.passphrase is not None and not args.passphrase:
        print(
            f"{red('Export failed')}: the passphrase is empty; omit --passphrase for a "
            "plaintext export",
            file=sys.stderr,
        )
        return 1
    client = get_client(args)
    try:
        res = client.export_backup(passphrase=args.passphrase)
    except BrainError as exc:
        print(f"{red('Export failed')}: {_terminal_safe(exc)}", file=sys.stderr)
        return 1

    out_path = args.output
    if not out_path:
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        ext = "oib" if args.passphrase else "json"
        out_path = f"brain_backup_{ts}.{ext}"

    Path(out_path).write_text(json.dumps(res, indent=2), encoding="utf-8")
    print(f"{green('✔ Workspace exported successfully:')} {bold(out_path)}")
    if args.passphrase:
        print(f"  {magenta('Encryption:')} Fernet + PBKDF2 (Passphrase protected)")
    return 0


def cmd_graph(args: argparse.Namespace) -> int:
    client = get_client(args)
    try:
        res = client.graph(include_superseded=args.include_superseded)
    except BrainError as exc:
        print(f"{red('Graph fetch failed')}: {_terminal_safe(exc)}", file=sys.stderr)
        return 1

    if args.json:
        print(json.dumps(res, indent=2))
        return 0

    res = _terminal_safe_data(res)
    nodes = res.get("nodes", res.get("documents", []))
    edges = res.get("edges", [])

    print(f"{bold('Knowledge Graph')} ({len(nodes)} nodes, {len(edges)} edges):")
    print()
    for n in nodes[:25]:
        nid = n.get("id", "")
        label = n.get("label", n.get("title", ""))
        ntype = n.get("type", "")
        superseded = n.get("superseded", False)
        status_tag = red("[SUPERSEDED]") if superseded else green("[APPROVED]")
        print(f"  • {bold(nid)} {cyan(f'[{ntype}]')} {status_tag} {label}")

    if edges:
        print()
        print(f"{bold('Relationships / Edges:')}")
        for e in edges[:25]:
            src = e.get("source", "")
            tgt = e.get("target", "")
            rel = e.get("relationType", e.get("type", "rel"))
            rel_color = magenta if rel == "updates" else cyan
            print(f"  {src} --{rel_color(f'[{rel}]')}--> {tgt}")
    return 0


def cmd_delete_source(args: argparse.Namespace) -> int:
    client = get_client(args)
    try:
        if args.preview:
            res = client.deletion_preview(args.source_id)
            if args.json:
                print(json.dumps(res, indent=2))
                return 0
            res = _terminal_safe_data(res)
            blocked = res.get("blocked", False)
            status_str = red("BLOCKED") if blocked else green("SAFE TO DELETE")
            print(
                f"{bold('Deletion Preview')} for {cyan(args.source_id)}: {status_str}"
            )
            print(f"  {dim('Canonical items:')}     {res.get('canonical_items', 0)}")
            print(
                f"  {dim('Knowledge revisions:')} {res.get('knowledge_revisions', 0)}"
            )
            print(f"  {dim('Proposals:')}           {res.get('proposals', 0)}")
            print(f"  {dim('Source versions:')}     {res.get('source_versions', 0)}")
            print(f"  {dim('Reason:')}              {res.get('reason', '')}")
            return 0

        res = client.delete_source(args.source_id)
        if args.json:
            print(json.dumps(res, indent=2))
        else:
            print(f"{green('✔ Deleted source:')} {bold(args.source_id)}")
            print(f"  {dim('Detail:')} {_terminal_safe(res.get('detail', ''))}")
        return 0
    except BrainError as exc:
        print(
            f"{red('Source deletion failed')}: {_terminal_safe(exc)}", file=sys.stderr
        )
        return 1


def _api_error_message(exc: BrainError) -> str:
    detail = exc.detail
    if isinstance(detail, dict):
        detail = detail.get("detail", detail)
    message = (
        detail
        if isinstance(detail, str) and detail
        else json.dumps(detail, ensure_ascii=False)
        if detail is not None
        else str(exc)
    )
    if exc.status_code is not None:
        message = f"HTTP {exc.status_code}: {message}"
    if exc.status_code == 429 and exc.retry_after:
        message = f"{message} (Retry-After: {exc.retry_after})"
    return _terminal_safe(message)


def _connected_request(
    args: argparse.Namespace,
    operation: Any,
    render: Any = None,
) -> int:
    try:
        result = operation(get_client(args))
    except BrainError as exc:
        print(_api_error_message(exc), file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(result, indent=2, ensure_ascii=False))
    elif render is not None:
        render(_terminal_safe_data(result))
    else:
        print(json.dumps(_terminal_safe_data(result), indent=2, ensure_ascii=False))
    return 0


def _print_table(headers: list[str], rows: list[list[Any]]) -> None:
    if not rows:
        print("No entries.")
        return
    values = [[_terminal_safe(value) for value in row] for row in rows]
    widths = [
        max(len(header), *(len(row[index]) for row in values))
        for index, header in enumerate(headers)
    ]
    print(
        "  ".join(header.ljust(widths[index]) for index, header in enumerate(headers))
    )
    print("  ".join("-" * width for width in widths))
    for row in values:
        print(
            "  ".join(row[index].ljust(widths[index]) for index in range(len(headers)))
        )


def _render_run(run: dict[str, Any], indent: int = 0) -> None:
    pad = "  " * indent
    reason = f" ({run['stop_reason']})" if run.get("stop_reason") else ""
    print(
        f"{pad}{run['agent_key']} {run['id']} {run['status']}{reason} "
        f"steps {run['steps_used']}/{run['step_budget']} attempts {run['attempt_count']}"
        f"{_run_worker(run)}"
    )
    for child in run.get("children", []):
        _render_run(child, indent + 1)


def _run_worker(run: dict[str, Any]) -> str:
    if run.get("executor") != "external":
        return ""
    if run.get("status") == "running" and run.get("leased_by"):
        progress = f": {run['progress']}" if run.get("progress") else ""
        return f" [outside worker {run['leased_by']}{progress}]"
    if run.get("status") == "pending":
        reserved = (
            f" for {run['assigned_client']}" if run.get("assigned_client") else ""
        )
        return f" [offered to outside workers{reserved}]"
    return " [outside worker]"


def _render_run_detail(run: dict[str, Any]) -> None:
    _render_run(run)
    routing = run.get("routing") or {}
    if routing.get("reason"):
        print(f"Routing: {routing['reason']}")
    parallel = routing.get("parallel") or {}
    if parallel.get("sub_runs"):
        print(
            f"Parallel: {parallel['sub_runs']} sub-runs, "
            f"up to {parallel['parallelism']} at once"
        )
    for fallback in routing.get("fallbacks", []):
        print(f"Fallback: {fallback}")
    output = run.get("output") or {}
    if output.get("verdict"):
        print(f"Verdict: {output['verdict']}")
    draft = output.get("verified_draft") or output.get("draft")
    if draft:
        print(f"Unreviewed draft:\n{draft}")


def cmd_runs_agents(args: argparse.Namespace) -> int:
    def render(agents: list[dict[str, Any]]) -> None:
        _print_table(
            ["Agent", "Version", "Enabled", "Ceiling", "Tool classes"],
            [
                [
                    agent["key"],
                    agent["version"],
                    "yes" if agent["enabled"] else "no",
                    agent["max_sensitivity"],
                    ", ".join(agent["tool_classes"]),
                ]
                for agent in agents
            ],
        )

    return _connected_request(
        args, lambda client: client.list_agent_definitions(), render
    )


def cmd_runs_agent_set(args: argparse.Namespace) -> int:
    enabled = None if args.enabled is None else args.enabled == "on"
    return _connected_request(
        args,
        lambda client: client.update_agent_definition(
            args.agent,
            enabled=enabled,
            max_sensitivity=args.max_sensitivity,
            external_allowed=None if args.external is None else args.external == "on",
        ),
        lambda agent: print(
            f"{agent['key']}: {'enabled' if agent['enabled'] else 'disabled'}, "
            f"ceiling {agent['max_sensitivity']}"
        ),
    )


def cmd_runs_dispatch(args: argparse.Namespace) -> int:
    return _connected_request(
        args,
        lambda client: client.dispatch_agent_run(
            args.job_id,
            question=args.question,
            agent=args.agent,
            client=args.client,
            idempotency_key=args.idempotency_key,
            step_budget=args.step_budget,
            time_budget_seconds=args.time_budget,
            spend_budget=args.spend_budget,
            fanout_budget=args.fanout_budget,
            max_attempts=args.max_attempts,
            external_agents=args.external or None,
            external_client=args.external_client,
            external_claim_timeout_seconds=args.external_claim_timeout,
            parallelism=args.parallelism,
        ),
        _render_run_detail,
    )


def _load_json_arg(value: str | None, name: str) -> Any:
    if value is None:
        return None
    text = Path(value[1:]).read_text() if value.startswith("@") else value
    try:
        return json.loads(text)
    except json.JSONDecodeError as exc:
        raise SystemExit(f"--{name} must be JSON or @file: {exc}") from exc


def cmd_work_list(args: argparse.Namespace) -> int:
    def render(rows: list[dict[str, Any]]) -> None:
        if not rows:
            print("No work is offered to outside workers.")
            return
        for row in rows:
            holder = f" by {row['worker']}" if row.get("worker") else ""
            reserved = (
                f" for {row['assigned_client']}" if row.get("assigned_client") else ""
            )
            progress = f": {row['progress']}" if row.get("progress") else ""
            print(
                f"{row['work_id']} {row['agent']} {row['state']}{holder}{reserved} "
                f"attempt {row['attempt_count']}/{row['max_attempts']}{progress}"
            )
            print(f"  {row['question']}")

    return _connected_request(
        args, lambda client: client.list_agent_work(limit=args.limit), render
    )


def cmd_work_claim(args: argparse.Namespace) -> int:
    def render(reply: dict[str, Any]) -> None:
        work = reply.get("work")
        if not work:
            print(f"Nothing to claim ({reply.get('offered', 0)} offered).")
            return
        print(
            f"Claimed {work['work_id']} ({work['agent']}, attempt "
            f"{work['attempt']}/{work['max_attempts']}) on run {work['run_id']}"
        )
        print(f"Question: {work['question']}")
        print(f"Lease token (shown once): {work['lease_token']}")
        print(
            f"Heartbeat every {work['heartbeat_seconds']}s; lease expires "
            f"{work['lease_expires_at']}"
        )
        print(f"Instructions: {work['instructions']}")
        for row in work.get("candidates", []):
            print(f"  candidate {row['knowledge_id']}: {row['statement']}")

    return _connected_request(
        args,
        lambda client: client.claim_agent_work(
            args.worker_id,
            client=args.client,
            agents=args.agent or None,
            job_id=args.job,
            run_id=args.run,
            lease_seconds=args.lease_seconds,
        ),
        render,
    )


def cmd_work_heartbeat(args: argparse.Namespace) -> int:
    return _connected_request(
        args,
        lambda client: client.heartbeat_agent_work(
            args.work_id,
            args.lease_token,
            progress=args.progress,
            lease_seconds=args.lease_seconds,
        ),
        lambda lease: print(
            f"{lease['work_id']} {lease['status']}; lease expires "
            f"{lease['lease_expires_at']}"
        ),
    )


def _render_work_result(reply: dict[str, Any]) -> None:
    again = " (already recorded)" if reply.get("duplicate") else ""
    reason = f" ({reply['reason']})" if reply.get("reason") else ""
    print(f"{reply['work_id']} {reply['status']}{reason}{again}")
    for item in reply.get("dropped", []):
        print(f"Dropped: {item}")


def cmd_work_result(args: argparse.Namespace) -> int:
    output = _load_json_arg(args.output, "output")
    steps = _load_json_arg(args.steps, "steps")
    return _connected_request(
        args,
        lambda client: client.submit_agent_work_result(
            args.work_id,
            args.lease_token,
            output=output,
            status="failed" if args.failed else "completed",
            error=args.error,
            steps=steps,
        ),
        _render_work_result,
    )


def cmd_work_release(args: argparse.Namespace) -> int:
    return _connected_request(
        args,
        lambda client: client.release_agent_work(
            args.work_id, args.lease_token, reason=args.reason
        ),
        _render_work_result,
    )


def cmd_runs_list(args: argparse.Namespace) -> int:
    def render(runs: list[dict[str, Any]]) -> None:
        for run in runs:
            _render_run(run)

    return _connected_request(
        args,
        lambda client: client.list_agent_runs(limit=args.limit, job_id=args.job),
        render,
    )


def cmd_runs_inspect(args: argparse.Namespace) -> int:
    return _connected_request(
        args, lambda client: client.inspect_agent_run(args.run_id), _render_run_detail
    )


def cmd_runs_cancel(args: argparse.Namespace) -> int:
    return _connected_request(
        args, lambda client: client.cancel_agent_run(args.run_id), _render_run_detail
    )


def cmd_runs_deliver(args: argparse.Namespace) -> int:
    return _connected_request(
        args,
        lambda client: client.stage_agent_run_delivery(
            args.run_id,
            tool_name=args.tool,
            account_alias=args.account,
            connection_id=args.connection_id,
            payload=args.payload,
            draft_field=args.draft_field,
        ),
        lambda action: print(
            f"Staged {action['tool_name']} as {action['id']} ({action['status']}); "
            "it runs only after a person approves it."
        ),
    )


def cmd_jobs_list(args: argparse.Namespace) -> int:
    def list_jobs(client: Brain) -> list[dict[str, Any]]:
        jobs = client.list_jobs(limit=args.limit)
        return (
            [job for job in jobs if job["status"] == args.status]
            if args.status
            else jobs
        )

    def render(jobs: list[dict[str, Any]]) -> None:
        _print_table(
            ["ID", "Status", "Version", "Last client", "Title"],
            [
                [
                    job["id"],
                    job["status"],
                    job["version"],
                    job["last_client"],
                    job["title"],
                ]
                for job in jobs
            ],
        )

    return _connected_request(args, list_jobs, render)


def _render_job(job: dict[str, Any]) -> None:
    print(f"{job['title']} ({job['id']}, v{job['version']}, {job['status']})")
    print(f"Goal: {job['goal']}")


def _render_job_detail(detail: dict[str, Any]) -> None:
    _render_job(detail["job"])
    checkpoint = detail["latest_checkpoint"]
    if checkpoint is None:
        print("No checkpoint yet.")
        return
    print(
        f"Latest checkpoint (unreviewed, {checkpoint['client']}): {checkpoint['summary']}"
    )


def cmd_jobs_create(args: argparse.Namespace) -> int:
    return _connected_request(
        args,
        lambda client: client.create_job(
            args.title,
            args.goal,
            client=args.client,
            sensitivity=args.sensitivity,
            capture_transcripts=args.capture_transcripts,
        ),
        _render_job,
    )


def cmd_jobs_inspect(args: argparse.Namespace) -> int:
    return _connected_request(
        args, lambda client: client.inspect_job(args.job_id), _render_job_detail
    )


def cmd_jobs_resume(args: argparse.Namespace) -> int:
    return _connected_request(
        args,
        lambda client: client.resume_job(
            args.job_id, limit=args.limit, max_chars=args.max_chars, client=args.client
        ),
        lambda pack: print(pack["brief"]),
    )


def cmd_timeline(args: argparse.Namespace) -> int:
    def render(events):
        for event in events:
            print(f"{event[args.clock]} · {event['event_type']} · {event['summary']}")
        if not events:
            print("No timeline events.")

    return _connected_request(
        args,
        lambda client: client.timeline(
            args.job_id,
            event_type=args.event_type,
            clock=args.clock,
            since=args.since,
            until=args.until,
            limit=args.limit,
        ),
        render,
    )


def cmd_jobs_capture_source(args: argparse.Namespace) -> int:
    return _connected_request(
        args,
        lambda client: client.capture_job_source(
            args.job_id,
            title=args.title,
            content=args.content,
            kind=args.kind,
            sensitivity=args.sensitivity,
            client=args.client,
            occurred_at=args.occurred_at,
        ),
        lambda result: print(f"Captured source: {result['source_id']}"),
    )


def cmd_jobs_capture_transcript(args: argparse.Namespace) -> int:
    return _connected_request(
        args,
        lambda client: client.capture_job_transcript(
            args.job_id,
            title=args.title,
            content=args.content,
            sensitivity=args.sensitivity,
            client=args.client,
            occurred_at=args.occurred_at,
            retention_days=args.retention_days,
        ),
        lambda result: print(f"Captured transcript: {result['source_id']}"),
    )


def cmd_redact_source(args: argparse.Namespace) -> int:
    return _connected_request(
        args,
        lambda client: client.redact_source(args.source_id),
        lambda _: print(f"Redacted source: {args.source_id}"),
    )


def cmd_jobs_checkpoint(args: argparse.Namespace) -> int:
    return _connected_request(
        args,
        lambda client: client.checkpoint_job(
            args.job_id,
            expected_version=args.expected_version,
            summary=args.summary,
            client=args.client,
            status=args.status,
            next_steps=args.next_step,
            decisions=args.decision,
            open_questions=args.open_question,
            unreviewed_drafts=args.unreviewed_draft,
            metadata=args.metadata,
            artifacts=args.artifact,
        ),
        _render_job_detail,
    )


def _json_object(value: str) -> dict[str, Any]:
    try:
        data = json.loads(value)
    except json.JSONDecodeError as exc:
        raise argparse.ArgumentTypeError(f"invalid JSON object: {exc.msg}") from exc
    if not isinstance(data, dict):
        raise argparse.ArgumentTypeError("expected a JSON object")
    return data


def _render_plugins(rows: list[dict[str, Any]]) -> None:
    _print_table(
        ["ID", "Name", "Enabled", "Services"],
        [
            [
                row.get("id", ""),
                row.get("name", ""),
                "yes" if row.get("enabled") else "no",
                ", ".join(
                    service.get("id", "")
                    for service in row.get("services", [])
                    if service.get("enabled")
                ),
            ]
            for row in rows
        ],
    )


def cmd_plugins_list(args: argparse.Namespace) -> int:
    return _connected_request(args, lambda client: client.plugins(), _render_plugins)


def cmd_plugins_enable(args: argparse.Namespace) -> int:
    services = args.service or None
    return _connected_request(
        args,
        lambda client: client.set_plugin(
            args.plugin_id, enabled=True, services=services
        ),
        lambda plugin: print(f"Enabled {plugin.get('id', args.plugin_id)}"),
    )


def cmd_plugins_disable(args: argparse.Namespace) -> int:
    return _connected_request(
        args,
        lambda client: client.set_plugin(args.plugin_id, enabled=False),
        lambda plugin: print(f"Disabled {plugin.get('id', args.plugin_id)}"),
    )


def cmd_plugins_oauth_app(args: argparse.Namespace) -> int:
    if args.oauth_action == "set":
        secret_input = sys.stdin.read().rstrip("\r\n") if args.secret_stdin else ""
        client_secret = secret_input or None
        return _connected_request(
            args,
            lambda client: client.set_plugin_oauth_app(
                args.plugin_id, args.client_id, client_secret
            ),
            lambda app: print(
                f"Saved OAuth app for {args.plugin_id} "
                f"({app.get('source', 'none')}; secret saved: "
                f"{'yes' if app.get('has_secret') else 'no'})"
            ),
        )
    if args.oauth_action == "delete":
        return _connected_request(
            args,
            lambda client: client.delete_plugin_oauth_app(args.plugin_id),
            lambda _: print(f"Removed OAuth app for {args.plugin_id}"),
        )
    return _connected_request(
        args,
        lambda client: client.plugin_oauth_app(args.plugin_id),
        lambda app: print(
            f"OAuth app for {args.plugin_id}: source={app.get('source', 'none')}, "
            f"client_id={app.get('client_id') or ''}, "
            f"secret saved={'yes' if app.get('has_secret') else 'no'}"
        ),
    )


def cmd_connections(args: argparse.Namespace) -> int:
    def render(rows: list[dict[str, Any]]) -> None:
        _print_table(
            ["ID", "Alias", "Status", "Credential"],
            [
                [
                    row.get("id", ""),
                    row.get("alias", ""),
                    row.get("status", ""),
                    row.get("credential_state", ""),
                ]
                for row in rows
            ],
        )

    return _connected_request(
        args, lambda client: client.connections(args.plugin_id), render
    )


_OAUTH_CALLBACK_TIMEOUT = 600
_OAUTH_CALLBACK_ERRORS = {
    "denied": "Provider consent was denied.",
    "missing_code": "The provider did not return an authorization code.",
    "state_expired": "The authorization request expired.",
    "invalid_state": "The authorization request is no longer valid.",
}
_OAUTH_CONFIRM_ERRORS = {
    (403, "not_initiator"): "Use the same Brain credential that started OAuth.",
    (409, "consent_pending"): "Provider consent is still pending.",
    (409, "invalid_confirmation"): "The browser confirmation was rejected.",
}


def _connect_oauth(client: Brain, args: argparse.Namespace) -> dict[str, Any]:
    try:
        with OAuthCallbackServer() as server:
            result = client.start_oauth(
                args.plugin_id, args.alias, cli_redirect_port=server.server_port
            )
            url = result.get("authorize_url") if isinstance(result, dict) else None
            states = []
            try:
                if isinstance(url, str):
                    states = parse_qs(urlsplit(url).query, keep_blank_values=True).get(
                        "state", []
                    )
            except ValueError:
                pass
            if len(states) != 1 or not 1 <= len(states[0]) <= 200:
                raise BrainError("The OAuth authorization URL has no valid state.")
            print(
                f"Open this authorization URL:\n{url}\n"
                "Complete the provider sign-in in a browser on this machine.",
                file=sys.stderr if args.json else sys.stdout,
                flush=True,
            )
            callback = server.wait_for_callback(_OAUTH_CALLBACK_TIMEOUT)
    except OSError as exc:
        raise BrainError(f"OAuth loopback listener failed: {exc}") from exc
    if callback is None:
        raise BrainError("Timed out waiting for OAuth browser confirmation.")
    confirmation, error = callback
    if error:
        message = _OAUTH_CALLBACK_ERRORS.get(
            error, "The provider returned an OAuth error."
        )
        raise BrainError(f"OAuth failed: {message}")
    if not confirmation:
        raise BrainError("The OAuth callback did not include a valid confirmation.")
    try:
        return client.confirm_oauth(args.plugin_id, states[0], confirmation)
    except BrainError as exc:
        detail = (
            exc.detail.get("detail") if isinstance(exc.detail, dict) else exc.detail
        )
        if isinstance(detail, str):
            message = _OAUTH_CONFIRM_ERRORS.get((exc.status_code, detail))
            if message:
                raise BrainError(
                    message,
                    status_code=exc.status_code,
                    detail=f"{detail}: {message} Run connect --oauth again.",
                ) from exc
        raise


def cmd_connect(args: argparse.Namespace) -> int:
    def render(connection: dict[str, Any]) -> None:
        print(
            f"Connected {args.plugin_id} as {connection.get('alias', args.alias)} "
            f"({connection.get('id', '')})"
        )

    if args.oauth:
        return _connected_request(
            args, lambda client: _connect_oauth(client, args), render
        )
    token = sys.stdin.read().strip()
    if not token:
        print("No provider token was read from stdin.", file=sys.stderr)
        return 1
    return _connected_request(
        args,
        lambda client: client.connect_token(args.plugin_id, args.alias, token),
        render,
    )


def cmd_disconnect(args: argparse.Namespace) -> int:
    return _connected_request(
        args,
        lambda client: client.revoke_connection(args.plugin_id, args.connection_id),
        lambda _: print(f"Disconnected {args.connection_id}"),
    )


def cmd_sync_list(args: argparse.Namespace) -> int:
    def render(rows: list[dict[str, Any]]) -> None:
        _print_table(
            ["ID", "Plugin", "Service", "Status", "Items"],
            [
                [
                    row.get("id", ""),
                    row.get("plugin_id", ""),
                    row.get("service", ""),
                    row.get("status", ""),
                    row.get("items_synced", 0),
                ]
                for row in rows
            ],
        )

    return _connected_request(args, lambda client: client.sync_jobs(), render)


def cmd_sync_run(args: argparse.Namespace) -> int:
    return _connected_request(
        args,
        lambda client: client.run_sync_job(args.job_id),
        lambda job: print(f"Queued sync job {job.get('id', args.job_id)}"),
    )


def cmd_sync_push(args: argparse.Namespace) -> int:
    if args.mode == "on":
        operation = lambda client: client.start_push(args.job_id)
        message = f"Enabled push for {args.job_id}"
    else:
        operation = lambda client: client.stop_push(args.job_id)
        message = f"Disabled push for {args.job_id}"
    return _connected_request(args, operation, lambda _: print(message))


def cmd_triggers_list(args: argparse.Namespace) -> int:
    def render(rows: list[dict[str, Any]]) -> None:
        _print_table(
            ["ID", "Job", "Service", "Status", "Expires"],
            [
                [
                    row.get("id", ""),
                    row.get("sync_job_id", ""),
                    row.get("service", ""),
                    row.get("status", ""),
                    row.get("expires_at", ""),
                ]
                for row in rows
            ],
        )

    return _connected_request(args, lambda client: client.triggers(), render)


def cmd_tools_find(args: argparse.Namespace) -> int:
    def render(rows: list[dict[str, Any]]) -> None:
        _print_table(
            ["Name", "Risk", "Approval", "Usable connections"],
            [
                [
                    row.get("name", ""),
                    row.get("risk", ""),
                    "yes" if row.get("needs_approval") else "no",
                    ", ".join(
                        f"{connection.get('alias', '')} ({connection.get('id', '')})"
                        for connection in row.get("connections", [])
                    ),
                ]
                for row in rows
            ],
        )

    return _connected_request(
        args,
        lambda client: client.find_tools(args.query, args.plugin or ""),
        render,
    )


def cmd_tools_schema(args: argparse.Namespace) -> int:
    return _connected_request(args, lambda client: client.tool_schema(args.name))


def _parse_tool_arguments(args: argparse.Namespace) -> dict[str, Any]:
    if args.args_json is not None and args.args_file is not None:
        raise ValueError("choose either --args or --args-file")
    if (args.args_json is not None or args.args_file is not None) and args.key_values:
        raise ValueError("choose JSON arguments or key=value arguments")
    if args.args_json is not None:
        parsed = json.loads(args.args_json)
    elif args.args_file is not None:
        parsed = json.loads(Path(args.args_file).read_text(encoding="utf-8"))
    else:
        parsed = {}
        for item in args.key_values:
            key, separator, raw_value = item.partition("=")
            if not separator or not key:
                raise ValueError(f"expected KEY=VALUE, got {item!r}")
            try:
                value = json.loads(raw_value)
            except json.JSONDecodeError:
                value = raw_value
            parsed[key] = value
    if not isinstance(parsed, dict):
        raise TypeError("tool arguments must be a JSON object")
    return parsed


def _render_tool_result(result: dict[str, Any]) -> None:
    if result.get("untrusted"):
        print(bold("UNTRUSTED PROVIDER CONTENT"))
        flags = result.get("screening", {}).get("flags", [])
        if flags:
            print(f"Screening flags: {', '.join(flags)}")
        print(json.dumps(result.get("data", {}), indent=2, ensure_ascii=False))
    elif result.get("id") and result.get("status"):
        action_id = result["id"]
        print(f"Staged {action_id} — waiting for approval")
        print(f"Approve with: openbrain actions approve {action_id}")
    else:
        print(json.dumps(result, indent=2, ensure_ascii=False))


def cmd_tools_run(args: argparse.Namespace) -> int:
    try:
        arguments = _parse_tool_arguments(args)
    except (OSError, TypeError, ValueError) as exc:
        print(f"Invalid tool arguments: {_terminal_safe(exc)}", file=sys.stderr)
        return 1
    return _connected_request(
        args,
        lambda client: client.run_tool(args.name, args.connection_id, arguments),
        _render_tool_result,
    )


def cmd_tool_calls(args: argparse.Namespace) -> int:
    return _connected_request(args, lambda client: client.tool_calls(args.limit))


def cmd_actions_list(args: argparse.Namespace) -> int:
    def render(rows: list[dict[str, Any]]) -> None:
        _print_table(
            ["ID", "Tool", "Risk", "Status", "Payload SHA-256"],
            [
                [
                    row.get("id", ""),
                    row.get("tool_name", ""),
                    row.get("risk", ""),
                    row.get("status", ""),
                    row.get("payload_sha256", ""),
                ]
                for row in rows
            ],
        )

    return _connected_request(
        args, lambda client: client.staged_actions(args.status), render
    )


def _print_action_summary(action: dict[str, Any], stream: Any) -> None:
    print(f"Staged action: {action.get('id', '')}", file=stream)
    print(f"Tool: {action.get('tool_name', '')}", file=stream)
    print(f"Risk: {action.get('risk', '')}", file=stream)
    print(f"Connection: {action.get('connection_id', '')}", file=stream)
    print(f"Payload SHA-256: {action.get('payload_sha256', '')}", file=stream)
    print("Staged request summary:", file=stream)
    payload = json.dumps(action.get("payload", {}), indent=2, ensure_ascii=False)
    print(
        "".join(
            f"\\u{ord(character):04x}" if 0x7F <= ord(character) <= 0x9F else character
            for character in payload
        ),
        file=stream,
    )


def cmd_actions_approve(args: argparse.Namespace) -> int:
    client = get_client(args)
    try:
        actions = client.staged_actions()
        action = next((row for row in actions if row.get("id") == args.action_id), None)
        if action is None:
            print("staged_action_not_found", file=sys.stderr)
            return 1
        _print_action_summary(
            {
                **_terminal_safe_data(action),
                "payload": action.get("payload", {}),
            },
            sys.stderr if args.json else sys.stdout,
        )
        if not args.yes:
            if not sys.stdin.isatty():
                print(
                    "Refusing approval without an interactive confirmation; pass --yes.",
                    file=sys.stderr,
                )
                return 1
            sys.stderr.write("Approve this staged action? [y/N] ")
            sys.stderr.flush()
            answer = sys.stdin.readline().strip().lower()
            if answer not in {"y", "yes"}:
                print("Approval cancelled.", file=sys.stderr)
                return 1
        result = client.approve_action(
            args.action_id, payload_sha256=action.get("payload_sha256") or None
        )
    except BrainError as exc:
        print(_api_error_message(exc), file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(result, indent=2, ensure_ascii=False))
    else:
        print(f"Approved {args.action_id}: {_terminal_safe(result.get('status', ''))}")
    return 0


def cmd_actions_reject(args: argparse.Namespace) -> int:
    return _connected_request(
        args,
        lambda client: client.reject_action(args.action_id),
        lambda action: print(
            f"Rejected {action.get('id', args.action_id)}: {action.get('status', '')}"
        ),
    )


def cmd_grants_list(args: argparse.Namespace) -> int:
    def render(rows: list[dict[str, Any]]) -> None:
        _print_table(
            ["ID", "Credential", "Connection", "Tool"],
            [
                [
                    row.get("id", ""),
                    row.get("credential_id", ""),
                    row.get("connection_id", ""),
                    row.get("tool_name", ""),
                ]
                for row in rows
            ],
        )

    return _connected_request(args, lambda client: client.tool_grants(), render)


def cmd_grants_add(args: argparse.Namespace) -> int:
    return _connected_request(
        args,
        lambda client: client.grant_tools(
            args.credential_id, args.connection_id, args.tool_names
        ),
        lambda rows: print(f"Granted {len(rows)} tool(s)"),
    )


def cmd_grants_revoke(args: argparse.Namespace) -> int:
    return _connected_request(
        args,
        lambda client: client.revoke_grant(args.grant_id),
        lambda _: print(f"Revoked grant {args.grant_id}"),
    )


def cmd_webhooks_list(args: argparse.Namespace) -> int:
    def render(rows: list[dict[str, Any]]) -> None:
        _print_table(
            ["ID", "Name", "Channel", "Format", "Status"],
            [
                [
                    row.get("id", ""),
                    row.get("name", ""),
                    row.get("channel", ""),
                    row.get("format", ""),
                    row.get("status", ""),
                ]
                for row in rows
            ],
        )

    return _connected_request(args, lambda client: client.webhooks(), render)


def cmd_webhooks_create(args: argparse.Namespace) -> int:
    def render(webhook: dict[str, Any]) -> None:
        print(f"Webhook URL: {webhook.get('url', '')}")
        print(f"Secret (shown once): {webhook.get('secret', '')}")
        print("Store this secret securely; it will not be shown again.")

    result = _connected_request(
        args,
        lambda client: client.create_webhook(args.name, args.channel, args.format),
        render,
    )
    if args.json and result == 0:
        print("The webhook secret will not be shown again.", file=sys.stderr)
    return result


def cmd_webhooks_delete(args: argparse.Namespace) -> int:
    return _connected_request(
        args,
        lambda client: client.delete_webhook(args.webhook_id),
        lambda _: print(f"Deleted webhook {args.webhook_id}"),
    )


def cmd_mcp_servers_list(args: argparse.Namespace) -> int:
    def render(rows: list[dict[str, Any]]) -> None:
        _print_table(
            ["ID", "Slug", "Name", "Auth", "Status", "Tools"],
            [
                [
                    row.get("id", ""),
                    row.get("slug", ""),
                    row.get("name", ""),
                    row.get("auth_type", ""),
                    row.get("status", ""),
                    len(row.get("tools", [])),
                ]
                for row in rows
            ],
        )

    return _connected_request(args, lambda client: client.mcp_servers(), render)


def cmd_mcp_servers_add(args: argparse.Namespace) -> int:
    return _connected_request(
        args,
        lambda client: client.add_mcp_server(
            args.name, args.slug, args.server_url, args.auth_type
        ),
        lambda server: print(
            f"Imported {server.get('name', args.name)} ({server.get('id', '')}); "
            f"connect as {server.get('plugin_id', f'mcp-{args.slug}')}"
        ),
    )


def cmd_mcp_servers_refresh(args: argparse.Namespace) -> int:
    return _connected_request(
        args,
        lambda client: client.refresh_mcp_server(args.server_id),
        lambda server: print(
            f"Refreshed {server.get('name', args.server_id)}: "
            f"{len(server.get('tools', []))} tool(s)"
        ),
    )


def cmd_mcp_servers_tool(args: argparse.Namespace) -> int:
    status = "enabled" if args.enable else "disabled" if args.disable else None
    if status is None and args.risk is None:
        print("Choose --enable, --disable, or --risk.", file=sys.stderr)
        return 1
    return _connected_request(
        args,
        lambda client: client.set_mcp_tool(
            args.server_id, args.tool_id, status=status, risk=args.risk
        ),
        lambda tool: print(
            f"{tool.get('name', args.tool_id)}: {tool.get('status', '')}, "
            f"risk {tool.get('risk', '')}"
        ),
    )


def cmd_mcp_servers_remove(args: argparse.Namespace) -> int:
    return _connected_request(
        args,
        lambda client: client.delete_mcp_server(args.server_id),
        lambda _: print(f"Removed MCP server {args.server_id}"),
    )


def cmd_rules_list(args: argparse.Namespace) -> int:
    def render(rows: list[dict[str, Any]]) -> None:
        _print_table(
            ["ID", "Name", "Pattern", "Effect", "Applies to", "Enabled"],
            [
                [
                    row.get("id", ""),
                    row.get("name", ""),
                    row.get("tool_pattern", ""),
                    row.get("effect", ""),
                    row.get("applies_to", ""),
                    "yes" if row.get("enabled") else "no",
                ]
                for row in rows
            ],
        )

    return _connected_request(args, lambda client: client.tool_policies(), render)


def cmd_rules_add(args: argparse.Namespace) -> int:
    domains = (
        [domain for domain in args.domains.split(",") if domain]
        if args.domains
        else None
    )
    applies_to = "agent_keys" if args.agent_keys_only else "all"
    return _connected_request(
        args,
        lambda client: client.create_tool_policy(
            args.pattern,
            args.effect,
            recipient_domains=domains,
            applies_to=applies_to,
            name=args.pattern,
        ),
        lambda rule: print(
            f"Created rule {rule.get('id', '')} for {rule.get('tool_pattern', args.pattern)}"
        ),
    )


def cmd_rules_remove(args: argparse.Namespace) -> int:
    return _connected_request(
        args,
        lambda client: client.delete_tool_policy(args.policy_id),
        lambda _: print(f"Removed rule {args.policy_id}"),
    )


def cmd_vault_status(args: argparse.Namespace) -> int:
    return _connected_request(args, lambda client: client.vault_status())


def _render_model_providers(rows: list[dict[str, Any]]) -> None:
    _print_table(
        ["#", "ID", "Name", "Format", "Model", "Base URL", "Keys", "Enabled"],
        [
            [
                index,
                row.get("id", ""),
                row.get("name", ""),
                row.get("kind", ""),
                row.get("model", ""),
                row.get("base_url", ""),
                ",".join(key["id"] for key in row.get("keys", [])) or "-",
                "yes" if row.get("enabled") else "no",
            ]
            for index, row in enumerate(rows, start=1)
        ],
    )


def _render_local_agents(rows: list[dict[str, Any]]) -> None:
    def state(value: Any) -> str:
        return "unknown" if value is None else ("yes" if value else "no")

    _print_table(
        ["Kind", "Agent", "Installed", "Signed in", "Version", "Models"],
        [
            [
                row.get("kind", ""),
                row.get("label", ""),
                state(row.get("installed")),
                state(row.get("signed_in")),
                row.get("version") or "-",
                ",".join(row.get("models", [])[:5]) or "-",
            ]
            for row in rows
        ],
    )


def cmd_models(args: argparse.Namespace) -> int:
    action = args.models_action
    api_key = ""
    if action in {"add", "key-add"} and args.key_stdin:
        api_key = sys.stdin.read().strip()
        if not api_key:
            print("No API key was read from stdin.", file=sys.stderr)
            return 1

    def one(row: dict[str, Any]) -> None:
        _render_model_providers([row])

    if action == "list":
        return _connected_request(
            args, lambda client: client.model_providers(), _render_model_providers
        )
    if action == "agents":
        return _connected_request(
            args, lambda client: client.local_agents(), _render_local_agents
        )
    if action == "add":
        return _connected_request(
            args,
            lambda client: client.add_model_provider(
                args.name,
                args.base_url,
                args.model,
                [api_key] if api_key else [],
                args.kind,
            ),
            one,
        )
    if action == "order":
        return _connected_request(
            args,
            lambda client: client.order_model_providers(args.provider_ids),
            _render_model_providers,
        )
    if action in {"enable", "disable"}:
        return _connected_request(
            args,
            lambda client: client.update_model_provider(
                args.provider_id, enabled=action == "enable"
            ),
            one,
        )
    if action == "remove":
        return _connected_request(
            args,
            lambda client: client.delete_model_provider(args.provider_id),
            lambda _: print(f"Removed {args.provider_id}"),
        )
    if action == "key-add":
        return _connected_request(
            args,
            lambda client: client.add_model_provider_key(
                args.provider_id, api_key, args.label
            ),
            one,
        )
    if action == "key-remove":
        return _connected_request(
            args,
            lambda client: client.delete_model_provider_key(
                args.provider_id, args.key_id
            ),
            lambda _: print(f"Removed {args.key_id}"),
        )
    return _connected_request(
        args, lambda client: client.test_model_provider(args.provider_id)
    )


def build_parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument(
        "--url",
        default=argparse.SUPPRESS,
        help="API base URL (default: OPENBRAIN_URL or http://localhost:8000)",
    )
    common.add_argument(
        "--token",
        default=argparse.SUPPRESS,
        help="Access token (default: OPENBRAIN_TOKEN or local-dev-token; BRAIN_SESSION takes precedence)",
    )
    common.add_argument(
        "--workspace",
        default=argparse.SUPPRESS,
        help="Workspace ID (default: OPENBRAIN_WORKSPACE)",
    )
    common.add_argument(
        "--json",
        action="store_true",
        default=argparse.SUPPRESS,
        help="Output raw JSON",
    )
    common.add_argument(
        "--no-color",
        action="store_true",
        default=argparse.SUPPRESS,
        help="Disable ANSI color output",
    )
    common_without_url = argparse.ArgumentParser(add_help=False)
    common_without_url.add_argument(
        "--token", default=argparse.SUPPRESS, help="Access token"
    )
    common_without_url.add_argument(
        "--workspace", default=argparse.SUPPRESS, help="Workspace ID"
    )
    common_without_url.add_argument(
        "--json",
        action="store_true",
        default=argparse.SUPPRESS,
        help="Output raw JSON",
    )
    common_without_url.add_argument(
        "--no-color",
        action="store_true",
        default=argparse.SUPPRESS,
        help="Disable ANSI color output",
    )

    parser = argparse.ArgumentParser(
        prog="openbrain",
        description="Open Intelligence Brain CLI — Governed agent memory system.",
        parents=[common],
    )
    sub = parser.add_subparsers(dest="command", required=True)

    # status
    p_status = sub.add_parser(
        "status",
        aliases=["health"],
        parents=[common],
        help="Check server health and policy",
    )
    p_status.set_defaults(func=cmd_status)

    # search
    p_search = sub.add_parser(
        "search", parents=[common], help="Search canonical knowledge"
    )
    p_search.add_argument("query", nargs="?", default="", help="Query string")
    p_search.add_argument("--limit", type=int, default=10, help="Max results")
    p_search.add_argument(
        "--as-of", help="Historical ISO-8601 timestamp for time travel"
    )
    p_search.add_argument("--known-at", help="ISO-8601 snapshot of what the Brain knew")
    p_search.add_argument(
        "--include-superseded", action="store_true", help="Include superseded facts"
    )
    p_search.set_defaults(func=cmd_search)

    p_timeline = sub.add_parser(
        "timeline", parents=[common], help="Read episodic history"
    )
    p_timeline.add_argument("--job-id")
    p_timeline.add_argument("--event-type")
    p_timeline.add_argument(
        "--clock", choices=["occurred_at", "recorded_at"], default="occurred_at"
    )
    p_timeline.add_argument("--since")
    p_timeline.add_argument("--until")
    p_timeline.add_argument("--limit", type=int)
    p_timeline.set_defaults(func=cmd_timeline)

    # ask
    p_ask = sub.add_parser(
        "ask",
        parents=[common],
        help="Ask a grounded question against canonical knowledge",
    )
    p_ask.add_argument("question", help="Question to ask")
    p_ask.set_defaults(func=cmd_ask)

    # ingest
    p_ingest = sub.add_parser(
        "ingest",
        aliases=["add"],
        parents=[common],
        help="Ingest a file or note into review queue",
    )
    p_ingest.add_argument("target", help="File path or raw text string")
    p_ingest.add_argument("--title", help="Optional title for the source")
    p_ingest.add_argument(
        "--kind", default="note", help="Source kind (note, decision, interview)"
    )
    p_ingest.add_argument(
        "--sensitivity",
        default="internal",
        help="Sensitivity ceiling (public, internal, restricted)",
    )
    p_ingest.set_defaults(func=cmd_ingest)

    p_import_chats = sub.add_parser(
        "import-chats",
        parents=[common],
        help="Preview or import ChatGPT and Claude conversation exports",
    )
    p_import_chats.add_argument("file", help="ChatGPT or Claude JSON/ZIP export")
    selection = p_import_chats.add_mutually_exclusive_group()
    selection.add_argument(
        "--all", action="store_true", help="Import every conversation"
    )
    selection.add_argument(
        "--select",
        nargs="+",
        dest="conversation_ids",
        metavar="ID",
        help="Import the listed conversation IDs",
    )
    p_import_chats.add_argument(
        "--include-assistant",
        action="store_true",
        help="Include assistant text as attributed transcript turns",
    )
    p_import_chats.add_argument(
        "--sensitivity",
        choices=("private", "internal", "public"),
        default="private",
        help="Source sensitivity (default: private)",
    )
    p_import_chats.set_defaults(func=cmd_import_chats)

    # review
    p_review = sub.add_parser(
        "review", parents=[common], help="Review and govern pending proposals"
    )
    p_review.add_argument("--status", default="proposed", help="Filter proposal status")
    p_review.add_argument("--approve", help="Approve proposal ID")
    p_review.add_argument("--reject", help="Reject proposal ID")
    p_review.add_argument("--reason", help="Reason for rejection")
    p_review.add_argument(
        "--batch-approve", action="store_true", help="Approve all pending proposals"
    )
    p_review.add_argument(
        "-i",
        "--interactive",
        action="store_true",
        help="Launch interactive review session",
    )
    p_review.set_defaults(func=cmd_review)

    # policy
    p_policy = sub.add_parser(
        "policy", parents=[common], help="Inspect or update auto-approval policy"
    )
    p_policy.add_argument("action", choices=["get", "set"], help="get or set")
    p_policy.add_argument(
        "--capture-approval-mode",
        choices=["always_review", "by_sensitivity", "trusted_keys", "auto_approve_all"],
        help="Capture approval mode",
    )
    p_policy.add_argument("--auto-approve", help="true or false")
    p_policy.add_argument(
        "--types", help="Allowed types: comma-separated e.g. note,fact,evidence"
    )
    p_policy.add_argument(
        "--max-sensitivity", help="Sensitivity ceiling: public, internal, restricted"
    )
    p_policy.add_argument("--clean-critic", help="true or false")
    p_policy.add_argument("--zero-conflicts", help="true or false")
    p_policy.set_defaults(func=cmd_policy)

    # reindex
    p_reindex = sub.add_parser(
        "reindex", parents=[common], help="Reindex vector embeddings and FTS"
    )
    p_reindex.set_defaults(func=cmd_reindex)

    # agent access
    p_agents = sub.add_parser(
        "agents", parents=[common], help="Manage agent access and read activity"
    )
    agents_sub = p_agents.add_subparsers(dest="agents_action", required=True)
    p_agents_list = agents_sub.add_parser(
        "list", parents=[common], help="List credential previews"
    )
    p_agents_list.set_defaults(func=cmd_agents_list)
    p_agents_create = agents_sub.add_parser(
        "create", parents=[common], help="Create an API credential"
    )
    p_agents_create.add_argument("--name", required=True, help="Credential name")
    p_agents_create.add_argument(
        "--role", choices=["member", "admin", "owner"], default="member"
    )
    p_agents_create.add_argument("--scopes", help="Comma-separated operation scopes")
    p_agents_create.add_argument(
        "--max-sensitivity",
        choices=["public", "internal", "private"],
        help="Optional read ceiling",
    )
    p_agents_create.add_argument(
        "--expires-in-hours", type=int, help="Credential lifetime (1–8760 hours)"
    )
    p_agents_create.set_defaults(func=cmd_agents_create)
    p_agents_revoke = agents_sub.add_parser(
        "revoke", parents=[common], help="Revoke a credential by ID"
    )
    p_agents_revoke.add_argument("credential_id")
    p_agents_revoke.set_defaults(func=cmd_agents_revoke)
    p_agents_activity = agents_sub.add_parser(
        "activity", parents=[common], help="Show recent agent reads"
    )
    p_agents_activity.add_argument("--actor", help="Filter by actor label")
    p_agents_activity.add_argument("--limit", type=int, default=100)
    p_agents_activity.set_defaults(func=cmd_agents_activity)

    p_jobs = sub.add_parser(
        "jobs", parents=[common], help="Hand off shared-context jobs"
    )
    jobs_sub = p_jobs.add_subparsers(dest="jobs_action", required=True)
    p_jobs_list = jobs_sub.add_parser(
        "list", parents=[common], help="List recent visible jobs"
    )
    p_jobs_list.add_argument(
        "--limit", type=int, default=30, help="Maximum recent jobs to fetch"
    )
    p_jobs_list.add_argument(
        "--status",
        choices=["active", "paused", "completed", "canceled"],
        help="Filter fetched jobs by status",
    )
    p_jobs_list.set_defaults(func=cmd_jobs_list)
    p_jobs_create = jobs_sub.add_parser("create", parents=[common], help="Create a job")
    p_jobs_create.add_argument("--title", required=True)
    p_jobs_create.add_argument("--goal", required=True)
    p_jobs_create.add_argument(
        "--client", default="openbrain-cli", help="Client attribution label"
    )
    p_jobs_create.add_argument(
        "--sensitivity", choices=["public", "internal", "private"]
    )
    p_jobs_create.add_argument(
        "--capture-transcripts", action="store_true", default=None
    )
    p_jobs_create.set_defaults(func=cmd_jobs_create)
    p_jobs_inspect = jobs_sub.add_parser(
        "inspect", parents=[common], help="Inspect a job"
    )
    p_jobs_inspect.add_argument("job_id")
    p_jobs_inspect.set_defaults(func=cmd_jobs_inspect)
    p_jobs_resume = jobs_sub.add_parser(
        "resume", parents=[common], help="Print a job handoff brief"
    )
    p_jobs_resume.add_argument("job_id")
    p_jobs_resume.add_argument(
        "--limit", type=int, help="Maximum cited knowledge items"
    )
    p_jobs_resume.add_argument("--max-chars", type=int, help="Maximum brief length")
    p_jobs_resume.add_argument("--client", help="Client attribution label")
    p_jobs_resume.set_defaults(func=cmd_jobs_resume)
    p_jobs_checkpoint = jobs_sub.add_parser(
        "checkpoint", parents=[common], help="Save unreviewed job state"
    )
    p_jobs_checkpoint.add_argument("job_id")
    p_jobs_checkpoint.add_argument("--expected-version", required=True, type=int)
    p_jobs_checkpoint.add_argument("--summary", required=True)
    p_jobs_checkpoint.add_argument(
        "--status", choices=["active", "paused", "completed", "canceled"]
    )
    p_jobs_checkpoint.add_argument(
        "--client", default="openbrain-cli", help="Client attribution label"
    )
    p_jobs_checkpoint.add_argument("--next-step", action="append")
    p_jobs_checkpoint.add_argument("--decision", action="append")
    p_jobs_checkpoint.add_argument("--open-question", action="append")
    p_jobs_checkpoint.add_argument("--unreviewed-draft", action="append")
    p_jobs_checkpoint.add_argument("--metadata", type=_json_object, metavar="JSON")
    p_jobs_checkpoint.add_argument(
        "--artifact", action="append", type=_json_object, metavar="JSON"
    )
    p_jobs_checkpoint.set_defaults(func=cmd_jobs_checkpoint)

    p_jobs_source = jobs_sub.add_parser(
        "capture-source", parents=[common], help="Capture a source on a job"
    )
    p_jobs_source.add_argument(
        "--kind", choices=["note", "research", "interview", "decision", "document"]
    )
    p_jobs_source.set_defaults(func=cmd_jobs_capture_source)
    p_jobs_transcript = jobs_sub.add_parser(
        "capture-transcript",
        parents=[common],
        help="Capture a transcript on a job that has opted in",
    )
    p_jobs_transcript.add_argument("--retention-days", type=int)
    p_jobs_transcript.set_defaults(func=cmd_jobs_capture_transcript)
    for capture in (p_jobs_source, p_jobs_transcript):
        capture.add_argument("job_id")
        capture.add_argument("--title", required=True)
        capture.add_argument("--content", required=True)
        capture.add_argument("--sensitivity", choices=["public", "internal", "private"])
        capture.add_argument(
            "--client", default="openbrain-cli", help="Client attribution label"
        )
        capture.add_argument("--occurred-at", help="ISO-8601 event timestamp")

    p_runs = sub.add_parser(
        "runs", parents=[common], help="Dispatch and inspect built-in agent runs"
    )
    runs_sub = p_runs.add_subparsers(dest="runs_action", required=True)
    p_runs_agents = runs_sub.add_parser(
        "agents", parents=[common], help="List the built-in agents"
    )
    p_runs_agents.set_defaults(func=cmd_runs_agents)
    p_runs_agent_set = runs_sub.add_parser(
        "agent-set", parents=[common], help="Enable, disable, or cap an agent"
    )
    p_runs_agent_set.add_argument("agent")
    p_runs_agent_set.add_argument("--enabled", choices=["on", "off"])
    p_runs_agent_set.add_argument(
        "--max-sensitivity", choices=["public", "internal", "private"]
    )
    p_runs_agent_set.add_argument(
        "--external",
        choices=["on", "off"],
        help="Whether outside workers may run this agent's step",
    )
    p_runs_agent_set.set_defaults(func=cmd_runs_agent_set)
    p_runs_dispatch = runs_sub.add_parser(
        "dispatch", parents=[common], help="Queue agents on a job"
    )
    p_runs_dispatch.add_argument("job_id")
    p_runs_dispatch.add_argument("--question", help="Defaults to the job goal")
    p_runs_dispatch.add_argument(
        "--agent", choices=["auto", "pipeline", "researcher", "summarizer", "verifier"]
    )
    p_runs_dispatch.add_argument(
        "--client", default="openbrain-cli", help="Client attribution label"
    )
    p_runs_dispatch.add_argument(
        "--idempotency-key", help="Repeat-safe key; the same key returns the same run"
    )
    p_runs_dispatch.add_argument("--step-budget", type=int)
    p_runs_dispatch.add_argument("--time-budget", type=int, metavar="SECONDS")
    p_runs_dispatch.add_argument("--spend-budget", type=int)
    p_runs_dispatch.add_argument("--fanout-budget", type=int)
    p_runs_dispatch.add_argument("--max-attempts", type=int)
    p_runs_dispatch.add_argument(
        "--external",
        action="append",
        choices=["researcher", "summarizer"],
        help="Offer this agent's step to outside workers (repeatable)",
    )
    p_runs_dispatch.add_argument(
        "--external-client", help="Reserve offered steps for this client label"
    )
    p_runs_dispatch.add_argument(
        "--external-claim-timeout",
        type=int,
        metavar="SECONDS",
        help="Fall back to the built-in agent if nobody claims in time",
    )
    p_runs_dispatch.add_argument(
        "--parallelism", type=int, help="Independent sub-runs to execute at once"
    )
    p_runs_dispatch.set_defaults(func=cmd_runs_dispatch)
    p_runs_list = runs_sub.add_parser("list", parents=[common], help="List recent runs")
    p_runs_list.add_argument("--limit", type=int, default=30)
    p_runs_list.add_argument("--job", help="Only runs on this job")
    p_runs_list.set_defaults(func=cmd_runs_list)
    p_runs_inspect = runs_sub.add_parser(
        "inspect", parents=[common], help="Show a run tree and its draft"
    )
    p_runs_inspect.add_argument("run_id")
    p_runs_inspect.set_defaults(func=cmd_runs_inspect)
    p_runs_cancel = runs_sub.add_parser(
        "cancel", parents=[common], help="Cancel a run and its child runs"
    )
    p_runs_cancel.add_argument("run_id")
    p_runs_cancel.set_defaults(func=cmd_runs_cancel)
    p_work = runs_sub.add_parser(
        "work", parents=[common], help="Take and complete steps as an outside worker"
    )
    work_sub = p_work.add_subparsers(dest="work_action", required=True)
    p_work_list = work_sub.add_parser(
        "list", parents=[common], help="List offered and claimed steps"
    )
    p_work_list.add_argument("--limit", type=int, default=30)
    p_work_list.set_defaults(func=cmd_work_list)
    p_work_claim = work_sub.add_parser(
        "claim", parents=[common], help="Claim one offered step"
    )
    p_work_claim.add_argument("worker_id", help="A stable name for this worker")
    p_work_claim.add_argument("--client", default="openbrain-cli")
    p_work_claim.add_argument(
        "--agent", action="append", choices=["researcher", "summarizer"]
    )
    p_work_claim.add_argument("--job", help="Only steps on this job")
    p_work_claim.add_argument("--run", help="Only steps of this run")
    p_work_claim.add_argument("--lease-seconds", type=int)
    p_work_claim.set_defaults(func=cmd_work_claim)
    p_work_heartbeat = work_sub.add_parser(
        "heartbeat", parents=[common], help="Keep a claim alive"
    )
    p_work_heartbeat.add_argument("work_id")
    p_work_heartbeat.add_argument("lease_token")
    p_work_heartbeat.add_argument("--progress", help="One line on what is happening")
    p_work_heartbeat.add_argument("--lease-seconds", type=int)
    p_work_heartbeat.set_defaults(func=cmd_work_heartbeat)
    p_work_result = work_sub.add_parser(
        "result", parents=[common], help="Report a step's result"
    )
    p_work_result.add_argument("work_id")
    p_work_result.add_argument("lease_token")
    p_work_result.add_argument("--output", help="Result as JSON, or @file")
    p_work_result.add_argument("--steps", help="Steps taken as a JSON list, or @file")
    p_work_result.add_argument(
        "--failed", action="store_true", help="Report that the step failed"
    )
    p_work_result.add_argument("--error", help="Why it failed")
    p_work_result.set_defaults(func=cmd_work_result)
    p_work_release = work_sub.add_parser(
        "release", parents=[common], help="Hand a claimed step back"
    )
    p_work_release.add_argument("work_id")
    p_work_release.add_argument("lease_token")
    p_work_release.add_argument("--reason")
    p_work_release.set_defaults(func=cmd_work_release)
    p_runs_deliver = runs_sub.add_parser(
        "deliver",
        parents=[common],
        help="Stage a run's verified draft as an external write for approval",
    )
    p_runs_deliver.add_argument("run_id")
    p_runs_deliver.add_argument("--tool", required=True, help="Provider write tool")
    p_runs_deliver.add_argument("--account", help="Connected account alias")
    p_runs_deliver.add_argument("--connection-id", help="Connected account ID")
    p_runs_deliver.add_argument("--payload", type=_json_object, metavar="JSON")
    p_runs_deliver.add_argument(
        "--draft-field", help="Payload field that receives the draft (default: text)"
    )
    p_runs_deliver.set_defaults(func=cmd_runs_deliver)

    # export
    p_export = sub.add_parser(
        "export", parents=[common], help="Export workspace backup"
    )
    p_export.add_argument("-o", "--output", help="Output file path")
    p_export.add_argument("-p", "--passphrase", help="Fernet encryption passphrase")
    p_export.set_defaults(func=cmd_export)

    # profile
    p_profile = sub.add_parser(
        "profile",
        parents=[common],
        help="Read or rebuild the maintained owner profile (static & dynamic facts)",
    )
    p_profile.add_argument(
        "--limit",
        type=int,
        default=25,
        help="Max entries per section (default: 25)",
    )
    p_profile.add_argument(
        "--user-id",
        help="Optional user ID for a user-scoped profile",
    )
    p_profile.add_argument(
        "--rebuild",
        action="store_true",
        help="Rebuild the profile before printing",
    )
    p_profile.set_defaults(func=cmd_profile)

    # graph
    p_graph = sub.add_parser(
        "graph",
        parents=[common],
        help="Inspect knowledge graph and supersession edges",
    )
    p_graph.add_argument(
        "--include-superseded",
        action="store_true",
        help="Include historical supersession nodes",
    )
    p_graph.set_defaults(func=cmd_graph)

    # delete-source
    p_del_src = sub.add_parser(
        "delete-source",
        parents=[common],
        help="Preview or execute reviewed source deletion",
    )
    p_del_src.add_argument("source_id", help="Source ID to preview or delete")
    p_del_src.add_argument(
        "--preview",
        action="store_true",
        help="Preview deletion dependencies without deleting",
    )
    p_del_src.set_defaults(func=cmd_delete_source)

    p_redact_src = sub.add_parser(
        "redact-source",
        parents=[common],
        help="Hide an immutable source without deleting it",
    )
    p_redact_src.add_argument("source_id", help="Source ID to redact")
    p_redact_src.set_defaults(func=cmd_redact_source)

    p_plugins = sub.add_parser(
        "plugins", parents=[common], help="Manage provider plugins"
    )
    plugins_sub = p_plugins.add_subparsers(dest="plugins_action", required=True)
    p_plugins_list = plugins_sub.add_parser(
        "list", parents=[common], help="List available plugins"
    )
    p_plugins_list.set_defaults(func=cmd_plugins_list)
    p_plugins_enable = plugins_sub.add_parser(
        "enable", parents=[common], help="Enable a plugin"
    )
    p_plugins_enable.add_argument("plugin_id")
    p_plugins_enable.add_argument(
        "--service", action="append", help="Enable only the named service (repeatable)"
    )
    p_plugins_enable.set_defaults(func=cmd_plugins_enable)
    p_plugins_disable = plugins_sub.add_parser(
        "disable", parents=[common], help="Disable a plugin"
    )
    p_plugins_disable.add_argument("plugin_id")
    p_plugins_disable.set_defaults(func=cmd_plugins_disable)
    p_plugins_oauth = plugins_sub.add_parser(
        "oauth-app", parents=[common], help="Manage a plugin OAuth app"
    )
    oauth_app_sub = p_plugins_oauth.add_subparsers(dest="oauth_action", required=True)
    p_oauth_app_get = oauth_app_sub.add_parser(
        "get", parents=[common], help="Show OAuth app metadata"
    )
    p_oauth_app_get.add_argument("plugin_id")
    p_oauth_app_get.set_defaults(func=cmd_plugins_oauth_app)
    p_oauth_app_set = oauth_app_sub.add_parser(
        "set", parents=[common], help="Save OAuth app credentials"
    )
    p_oauth_app_set.add_argument("plugin_id")
    p_oauth_app_set.add_argument("--client-id", required=True)
    p_oauth_app_set.add_argument(
        "--secret-stdin", action="store_true", help="Read the client secret from stdin"
    )
    p_oauth_app_set.set_defaults(func=cmd_plugins_oauth_app)
    p_oauth_app_delete = oauth_app_sub.add_parser(
        "delete", parents=[common], help="Remove a console-managed OAuth app"
    )
    p_oauth_app_delete.add_argument("plugin_id")
    p_oauth_app_delete.set_defaults(func=cmd_plugins_oauth_app)

    p_connect = sub.add_parser(
        "connect", parents=[common], help="Connect a provider account"
    )
    p_connect.add_argument("plugin_id")
    p_connect.add_argument("--alias", default="default")
    connect_mode = p_connect.add_mutually_exclusive_group(required=True)
    connect_mode.add_argument(
        "--token-stdin", action="store_true", help="Read the provider token from stdin"
    )
    connect_mode.add_argument(
        "--oauth", action="store_true", help="Connect via browser authorization"
    )
    p_connect.set_defaults(func=cmd_connect)

    p_connections = sub.add_parser(
        "connections", parents=[common], help="List connections for a plugin"
    )
    p_connections.add_argument("plugin_id")
    p_connections.set_defaults(func=cmd_connections)

    p_disconnect = sub.add_parser(
        "disconnect", parents=[common], help="Revoke a provider connection"
    )
    p_disconnect.add_argument("plugin_id")
    p_disconnect.add_argument("connection_id")
    p_disconnect.set_defaults(func=cmd_disconnect)

    p_tools = sub.add_parser(
        "tools", parents=[common], help="Discover and run connected tools"
    )
    tools_sub = p_tools.add_subparsers(dest="tools_action", required=True)
    p_tools_find = tools_sub.add_parser(
        "find", parents=[common], help="Find available tools"
    )
    p_tools_find.add_argument("query", nargs="?", default="")
    p_tools_find.add_argument("--plugin", default="")
    p_tools_find.set_defaults(func=cmd_tools_find)
    p_tools_schema = tools_sub.add_parser(
        "schema", parents=[common], help="Show a tool's input schema"
    )
    p_tools_schema.add_argument("name")
    p_tools_schema.set_defaults(func=cmd_tools_schema)
    p_tools_run = tools_sub.add_parser(
        "run", parents=[common], help="Run a read tool or stage a write"
    )
    p_tools_run.add_argument("name")
    p_tools_run.add_argument("--connection", dest="connection_id", required=True)
    argument_source = p_tools_run.add_mutually_exclusive_group()
    argument_source.add_argument("--args", dest="args_json")
    argument_source.add_argument("--args-file")
    p_tools_run.add_argument(
        "key_values", nargs="*", metavar="KEY=VALUE", help="Tool arguments"
    )
    p_tools_run.set_defaults(func=cmd_tools_run)

    p_actions = sub.add_parser(
        "actions", parents=[common], help="Review staged provider actions"
    )
    actions_sub = p_actions.add_subparsers(dest="actions_action", required=True)
    p_actions_list = actions_sub.add_parser(
        "list", parents=[common], help="List staged actions"
    )
    p_actions_list.add_argument("--status", default="pending")
    p_actions_list.set_defaults(func=cmd_actions_list)
    p_actions_approve = actions_sub.add_parser(
        "approve", parents=[common], help="Approve a staged action"
    )
    p_actions_approve.add_argument("action_id")
    p_actions_approve.add_argument(
        "--yes", action="store_true", help="Approve without an interactive prompt"
    )
    p_actions_approve.set_defaults(func=cmd_actions_approve)
    p_actions_reject = actions_sub.add_parser(
        "reject", parents=[common], help="Reject a staged action"
    )
    p_actions_reject.add_argument("action_id")
    p_actions_reject.set_defaults(func=cmd_actions_reject)

    p_grants = sub.add_parser(
        "grants", parents=[common], help="Manage per-key tool grants"
    )
    grants_sub = p_grants.add_subparsers(dest="grants_action", required=True)
    p_grants_list = grants_sub.add_parser(
        "list", parents=[common], help="List tool grants"
    )
    p_grants_list.set_defaults(func=cmd_grants_list)
    p_grants_add = grants_sub.add_parser(
        "add", parents=[common], help="Grant tools to an API key"
    )
    p_grants_add.add_argument("--key", dest="credential_id", required=True)
    p_grants_add.add_argument("--connection", dest="connection_id", required=True)
    p_grants_add.add_argument("tool_names", nargs="+")
    p_grants_add.set_defaults(func=cmd_grants_add)
    p_grants_revoke = grants_sub.add_parser(
        "revoke", parents=[common], help="Revoke a tool grant"
    )
    p_grants_revoke.add_argument("grant_id")
    p_grants_revoke.set_defaults(func=cmd_grants_revoke)

    p_sync = sub.add_parser("sync", parents=[common], help="Manage provider sync jobs")
    sync_sub = p_sync.add_subparsers(dest="sync_action", required=True)
    p_sync_list = sync_sub.add_parser("list", parents=[common], help="List sync jobs")
    p_sync_list.set_defaults(func=cmd_sync_list)
    p_sync_run = sync_sub.add_parser("run", parents=[common], help="Queue a sync job")
    p_sync_run.add_argument("job_id")
    p_sync_run.set_defaults(func=cmd_sync_run)
    p_sync_push = sync_sub.add_parser(
        "push", parents=[common], help="Enable or stop provider push"
    )
    p_sync_push.add_argument("mode", choices=["on", "off"])
    p_sync_push.add_argument("job_id")
    p_sync_push.set_defaults(func=cmd_sync_push)

    p_triggers = sub.add_parser(
        "triggers", parents=[common], help="Inspect provider triggers"
    )
    triggers_sub = p_triggers.add_subparsers(dest="triggers_action", required=True)
    p_triggers_list = triggers_sub.add_parser(
        "list", parents=[common], help="List provider watch channels"
    )
    p_triggers_list.set_defaults(func=cmd_triggers_list)

    p_webhooks = sub.add_parser(
        "webhooks", parents=[common], help="Manage signed webhooks"
    )
    webhooks_sub = p_webhooks.add_subparsers(dest="webhooks_action", required=True)
    p_webhooks_list = webhooks_sub.add_parser(
        "list", parents=[common], help="List webhooks"
    )
    p_webhooks_list.set_defaults(func=cmd_webhooks_list)
    p_webhooks_create = webhooks_sub.add_parser(
        "create", parents=[common], help="Create a signed webhook"
    )
    p_webhooks_create.add_argument("--name", required=True)
    p_webhooks_create.add_argument("--channel", required=True)
    p_webhooks_create.add_argument(
        "--format", choices=["brain", "github"], default="brain"
    )
    p_webhooks_create.set_defaults(func=cmd_webhooks_create)
    p_webhooks_delete = webhooks_sub.add_parser(
        "delete", parents=[common], help="Disable a webhook"
    )
    p_webhooks_delete.add_argument("webhook_id")
    p_webhooks_delete.set_defaults(func=cmd_webhooks_delete)

    p_mcp = sub.add_parser(
        "mcp-servers", parents=[common], help="Manage remote MCP servers"
    )
    mcp_sub = p_mcp.add_subparsers(dest="mcp_action", required=True)
    p_mcp_list = mcp_sub.add_parser(
        "list", parents=[common], help="List imported MCP servers"
    )
    p_mcp_list.set_defaults(func=cmd_mcp_servers_list)
    p_mcp_add = mcp_sub.add_parser(
        "add", parents=[common_without_url], help="Import a remote MCP server"
    )
    p_mcp_add.add_argument("--name", required=True)
    p_mcp_add.add_argument("--slug", required=True)
    p_mcp_add.add_argument("--url", dest="server_url", required=True)
    p_mcp_add.add_argument(
        "--auth", dest="auth_type", choices=["none", "token", "oauth"], required=True
    )
    p_mcp_add.set_defaults(func=cmd_mcp_servers_add)
    p_mcp_refresh = mcp_sub.add_parser(
        "refresh", parents=[common], help="Refresh a server's tool list"
    )
    p_mcp_refresh.add_argument("server_id")
    p_mcp_refresh.set_defaults(func=cmd_mcp_servers_refresh)
    p_mcp_tool = mcp_sub.add_parser("tool", parents=[common], help="Review an MCP tool")
    p_mcp_tool.add_argument("server_id")
    p_mcp_tool.add_argument("tool_id")
    mcp_tool_state = p_mcp_tool.add_mutually_exclusive_group()
    mcp_tool_state.add_argument("--enable", action="store_true")
    mcp_tool_state.add_argument("--disable", action="store_true")
    p_mcp_tool.add_argument(
        "--risk",
        choices=["read", "write", "destructive", "external-send"],
    )
    p_mcp_tool.set_defaults(func=cmd_mcp_servers_tool)
    p_mcp_remove = mcp_sub.add_parser(
        "remove", parents=[common], help="Disable an imported MCP server"
    )
    p_mcp_remove.add_argument("server_id")
    p_mcp_remove.set_defaults(func=cmd_mcp_servers_remove)

    p_rules = sub.add_parser(
        "rules", parents=[common], help="Manage provider-tool policy rules"
    )
    rules_sub = p_rules.add_subparsers(dest="rules_action", required=True)
    p_rules_list = rules_sub.add_parser(
        "list", parents=[common], help="List tool rules"
    )
    p_rules_list.set_defaults(func=cmd_rules_list)
    p_rules_add = rules_sub.add_parser(
        "add", parents=[common], help="Create a tool rule"
    )
    p_rules_add.add_argument("--pattern", required=True)
    p_rules_add.add_argument(
        "--effect", choices=["deny", "owner_admin_approval"], required=True
    )
    p_rules_add.add_argument("--domains")
    p_rules_add.add_argument("--agent-keys-only", action="store_true")
    p_rules_add.set_defaults(func=cmd_rules_add)
    p_rules_remove = rules_sub.add_parser(
        "remove", parents=[common], help="Delete a tool rule"
    )
    p_rules_remove.add_argument("policy_id")
    p_rules_remove.set_defaults(func=cmd_rules_remove)

    p_models = sub.add_parser(
        "models", parents=[common], help="Manage model providers and fallback order"
    )
    models_sub = p_models.add_subparsers(dest="models_action", required=True)
    for action, summary, arguments in (
        ("list", "Show providers in fallback order", ()),
        ("agents", "Show coding agents installed next to the Brain", ()),
        ("add", "Add a model endpoint", ("name",)),
        ("order", "Set the fallback order", ()),
        ("enable", "Put a provider back in the chain", ("provider_id",)),
        ("disable", "Take a provider out of the chain", ("provider_id",)),
        ("remove", "Delete a provider and its keys", ("provider_id",)),
        ("key-add", "Add a key to a provider's pool", ("provider_id",)),
        ("key-remove", "Delete one key", ("provider_id", "key_id")),
        ("test", "Check each of a provider's keys", ("provider_id",)),
    ):
        parser_action = models_sub.add_parser(action, parents=[common], help=summary)
        for argument in arguments:
            parser_action.add_argument(argument)
        if action == "add":
            parser_action.add_argument(
                "--base-url", default="", help="Endpoint URL; not used by local agents"
            )
            parser_action.add_argument("--model", required=True)
            parser_action.add_argument(
                "--kind",
                choices=(
                    "openai_chat",
                    "openai_responses",
                    "anthropic_messages",
                    "antigravity_cli",
                    "codex_cli",
                    "claude_code",
                ),
                default="openai_chat",
                help="Wire format the endpoint speaks, or a local coding agent",
            )
        if action == "order":
            parser_action.add_argument("provider_ids", nargs="+")
        if action in {"add", "key-add"}:
            parser_action.add_argument(
                "--key-stdin",
                action="store_true",
                required=action == "key-add",
                help="Read the API key from stdin",
            )
        if action == "key-add":
            parser_action.add_argument("--label", default="")
        parser_action.set_defaults(func=cmd_models)

    p_vault = sub.add_parser("vault", parents=[common], help="Inspect vault key status")
    vault_sub = p_vault.add_subparsers(dest="vault_action", required=True)
    p_vault_status = vault_sub.add_parser(
        "status", parents=[common], help="Show vault key identifiers and counts"
    )
    p_vault_status.set_defaults(func=cmd_vault_status)

    parser._defaults.update(
        url=None,
        token=None,
        workspace=None,
        json=False,
        no_color=False,
    )
    return parser


def main() -> None:
    parser = build_parser()
    args = parser.parse_args()
    if args.no_color:
        global USE_COLOR
        USE_COLOR = False
    sys.exit(args.func(args))


if __name__ == "__main__":
    main()
