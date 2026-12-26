from typing import Any

from fastapi import HTTPException
from sqlalchemy.orm import Session

from ..access import AccessDenied, ReadScope, WorkspaceAccess, read_actor, require_scope
from ..config import Settings
from ..mcp_server import get_knowledge_scoped, search_brain_scoped, search_sources_scoped
from ..plugins import tools as tool_runtime
from ..plugins.registry import ToolUnavailable, resolve_tool
from .sandbox import CodeError, remaining

_ARITY = {
    "tools.find": 1,
    "tools.schema": 1,
    "tools.call": 3,
    "knowledge.get": 1,
    "knowledge.search": 2,
    "sources.search": 2,
}


def _string(value: Any, minimum: int, maximum: int) -> str:
    if not isinstance(value, str) or not minimum <= len(value) <= maximum or "\x00" in value:
        raise CodeError("Invalid bridge string argument")
    try:
        value.encode()
    except UnicodeError:
        raise CodeError("Invalid bridge string argument") from None
    return value


class BrainBridge:
    def __init__(self, db: Session, access: WorkspaceAccess, settings: Settings, deadline: float):
        self.db = db
        self.access = access
        self.settings = settings
        self.deadline = deadline
        self.scope = ReadScope.of(access)
        self.actor = read_actor(access)
        self.tools_invoked: list[str] = []
        self.staged_action_ids: list[str] = []
        self.screening_flags: set[str] = set()
        self.had_provider_read = False
        self.read_count = 0
        self.staged_write_count = 0

    def _read(self):
        if self.read_count >= self.settings.code_mode_max_reads:
            raise CodeError("Read limit exceeded")
        self.read_count += 1

    def dispatch(self, method: str, args: list) -> Any:
        remaining(self.deadline)
        if len(args) != _ARITY.get(method):
            raise CodeError("Invalid bridge arguments")
        try:
            if method == "tools.find":
                self._read()
                require_scope(self.access, "tools:run")
                filters = args[0]
                if not isinstance(filters, dict) or filters.keys() - {"query", "plugin"}:
                    raise CodeError("Expected a query/plugin filters object")
                return tool_runtime.list_available_tools(
                    self.db,
                    self.access,
                    query=_string(filters.get("query", ""), 0, 200),
                    plugin=_string(filters.get("plugin", ""), 0, 40),
                )
            if method == "tools.schema":
                self._read()
                require_scope(self.access, "tools:run")
                return tool_runtime.available_tool_schema(
                    self.db, self.access, _string(args[0], 1, 64)
                )
            if method == "tools.call":
                return self._call(*args)
            if method == "knowledge.get":
                self._read()
                return get_knowledge_scoped(
                    _string(args[0], 1, 64), self.scope, actor=self.actor, db=self.db
                ).model_dump(mode="json")
            if method in {"knowledge.search", "sources.search"}:
                self._read()
                query, limit = args
                if type(limit) is not int or not 1 <= limit <= 30:
                    raise CodeError("Search limit must be an integer between 1 and 30")
                search = (
                    search_brain_scoped if method == "knowledge.search" else search_sources_scoped
                )
                return search(
                    _string(query, 2, 500), limit, self.scope, actor=self.actor, db=self.db
                ).model_dump(mode="json")
        except HTTPException as exc:
            self.db.rollback()
            raise CodeError(str(exc.detail)) from None
        except (ValueError, PermissionError, AccessDenied) as exc:
            self.db.rollback()
            raise CodeError(str(exc)) from None
        raise CodeError("Unknown bridge method")

    def _call(self, name: Any, connection: Any, arguments: Any) -> dict:
        tool_name = _string(name, 1, 64)
        connection_id = _string(connection, 1, 64)
        if not isinstance(arguments, dict):
            raise CodeError("Expected a tool arguments object")
        # Bound rejected lookups as well as successful calls.
        try:
            resolved = resolve_tool(self.db, self.access.workspace_id, tool_name)
        except ToolUnavailable as exc:
            self._read()
            raise CodeError(exc.code) from None
        if resolved.spec.risk == "read":
            self._read()
            require_scope(self.access, "tools:run")
            self.tools_invoked.append(tool_name)
            result = tool_runtime.run_read(
                self.db, self.access, tool_name, connection_id, arguments
            )
            self.had_provider_read = True
            self.screening_flags.update(result["screening"]["flags"])
            return result["data"]
        if self.staged_write_count >= self.settings.code_mode_max_staged_writes:
            raise CodeError("Staged write limit exceeded")
        self.staged_write_count += 1
        self.tools_invoked.append(tool_name)
        action = tool_runtime.stage_http_action(
            self.db, self.access, tool_name, connection_id, arguments, resolved=resolved
        )
        self.staged_action_ids.append(action.id)
        return {"staged_action_id": action.id, "status": "PENDING"}
