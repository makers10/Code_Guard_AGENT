"""Zero-dependency JSON-RPC 2.0 stdio MCP server for ai-code-guard."""

from __future__ import annotations

import json
import sys
from collections.abc import Callable
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, TextIO

from ai_code_guard import __version__
from ai_code_guard.backup import create_backup_record, restore_backup
from ai_code_guard.diff_viewer import show_backup_diff, show_diff_in_editor
from ai_code_guard.reviewer import cross_check_review, inspect_changes

_DEFAULT_PROTOCOL_VERSION = "2024-11-05"


@dataclass(frozen=True)
class _ToolSpec:
    name: str
    description: str
    input_schema: dict[str, Any]
    allowed_keys: frozenset[str]
    handler: Callable[[dict[str, Any], Path], Any]


def _jsonrpc_result(req_id: Any, result: Any) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": req_id, "result": result}


def _jsonrpc_error(
    req_id: Any,
    code: int,
    message: str,
    data: Any = None,
) -> dict[str, Any]:
    err: dict[str, Any] = {"code": code, "message": message}
    if data is not None:
        err["data"] = data
    return {"jsonrpc": "2.0", "id": req_id, "error": err}


def _tool_response(payload: Any, is_error: bool = False) -> dict[str, Any]:
    return {
        "content": [{"type": "text", "text": json.dumps(payload, indent=2)}],
        "isError": is_error,
    }


def _reject_unknown_keys(
    args: dict[str, Any],
    allowed: frozenset[str],
    tool_name: str,
) -> None:
    unknown = sorted(set(args) - allowed)
    if unknown:
        raise ValueError(f"Unknown argument(s) for {tool_name}: {', '.join(unknown)}")


def _opt_str(args: dict[str, Any], key: str, default: str | None = None) -> str | None:
    if key not in args or args[key] is None:
        return default
    val = args[key]
    if not isinstance(val, str):
        raise ValueError(f"Argument {key!r} must be a string")
    return val


def _req_str(args: dict[str, Any], key: str) -> str:
    if key not in args or args[key] is None:
        raise ValueError(f"Missing required argument: {key}")
    val = args[key]
    if not isinstance(val, str):
        raise ValueError(f"Argument {key!r} must be a string")
    return val


def _opt_bool(args: dict[str, Any], key: str, default: bool) -> bool:
    if key not in args or args[key] is None:
        return default
    val = args[key]
    if not isinstance(val, bool):
        raise ValueError(f"Argument {key!r} must be a boolean")
    return val


def _opt_str_list(args: dict[str, Any], key: str) -> list[str] | None:
    if key not in args or args[key] is None:
        return None
    val = args[key]
    if not isinstance(val, list) or not all(isinstance(item, str) for item in val):
        raise ValueError(f"Argument {key!r} must be a list of strings")
    return list(val)


def _resolve_repo_arg(args: dict[str, Any], default_repo: Path) -> Path:
    raw = _opt_str(args, "repo_path", None)
    if raw is None or not raw.strip():
        return default_repo
    return Path(raw)


def run_diff_view(
    repo_path: Path,
    left_path: str | Path | None = None,
    right_path: str | Path | None = None,
    backup_id: str | None = None,
    left_stage: str = "original",
    right_stage: str = "after",
    editor: str | None = None,
    dry_run: bool = False,
    backup_dir: Path | None = None,
) -> dict[str, Any]:
    """Route diff viewing to either a backup stage comparison or a two-file comparison."""
    has_backup = backup_id is not None
    has_paths = left_path is not None or right_path is not None

    if has_backup and has_paths:
        raise ValueError(
            "Ambiguous arguments: provide either backup_id or left_path and right_path, not both"
        )

    if has_backup:
        clean_id = str(backup_id).strip()
        if not clean_id:
            raise ValueError("backup_id must not be empty")
        results = show_backup_diff(
            Path(repo_path),
            backup_id=clean_id,
            left_stage=left_stage,
            right_stage=right_stage,
            editor=editor,
            dry_run=dry_run,
            backup_dir=backup_dir,
        )
        return {
            "mode": "backup",
            "backup_id": clean_id,
            "left_stage": left_stage,
            "right_stage": right_stage,
            "results": [asdict(item) for item in results],
        }

    if left_path is None or right_path is None:
        raise ValueError("Provide both left_path and right_path, or provide backup_id")

    result = show_diff_in_editor(
        Path(repo_path),
        Path(left_path),
        Path(right_path),
        editor=editor,
        dry_run=dry_run,
    )
    return asdict(result)


def _handle_inspect_changes(args: dict[str, Any], default_repo: Path) -> dict[str, Any]:
    return inspect_changes(
        repo_path=_resolve_repo_arg(args, default_repo),
        target=_opt_str(args, "target", "working") or "working",
        files=_opt_str_list(args, "files"),
        run_checks=_opt_bool(args, "run_checks", True),
        check_cmd=_opt_str(args, "check_cmd", None),
    )


def _handle_cross_check_review(args: dict[str, Any], default_repo: Path) -> dict[str, Any]:
    result = cross_check_review(
        repo_path=_resolve_repo_arg(args, default_repo),
        target=_opt_str(args, "target", "working") or "working",
        models=_opt_str_list(args, "models"),
        context_notes=_opt_str(args, "context_notes", "") or "",
        run_checks=_opt_bool(args, "run_checks", True),
        do_redact=_opt_bool(args, "do_redact", True),
    )
    return asdict(result)


def _handle_create_backup_record(args: dict[str, Any], default_repo: Path) -> dict[str, Any]:
    files = _opt_str_list(args, "files")
    if files is None:
        raise ValueError("Missing required argument: files")
    backup_dir_raw = _opt_str(args, "backup_dir", None)
    record = create_backup_record(
        repo_path=_resolve_repo_arg(args, default_repo),
        files=files,
        summary=_req_str(args, "summary"),
        why=_req_str(args, "why"),
        model_used=_opt_str(args, "model_used", "local") or "local",
        phase=_opt_str(args, "phase", "complete") or "complete",
        capture_git_head=_opt_bool(args, "capture_git_head", True),
        backup_id=_opt_str(args, "backup_id", None),
        backup_dir=Path(backup_dir_raw) if backup_dir_raw else None,
    )
    return asdict(record)


def _handle_show_diff_in_editor(args: dict[str, Any], default_repo: Path) -> dict[str, Any]:
    backup_dir_raw = _opt_str(args, "backup_dir", None)
    return run_diff_view(
        repo_path=_resolve_repo_arg(args, default_repo),
        left_path=_opt_str(args, "left_path", None),
        right_path=_opt_str(args, "right_path", None),
        backup_id=_opt_str(args, "backup_id", None),
        left_stage=_opt_str(args, "left_stage", "original") or "original",
        right_stage=_opt_str(args, "right_stage", "after") or "after",
        editor=_opt_str(args, "editor", None),
        dry_run=_opt_bool(args, "dry_run", False),
        backup_dir=Path(backup_dir_raw) if backup_dir_raw else None,
    )


def _handle_restore_backup(args: dict[str, Any], default_repo: Path) -> dict[str, Any]:
    backup_id = _req_str(args, "backup_id")
    if not backup_id.strip():
        raise ValueError("backup_id must not be empty")
    backup_dir_raw = _opt_str(args, "backup_dir", None)
    result = restore_backup(
        repo_path=_resolve_repo_arg(args, default_repo),
        backup_id=backup_id,
        target_stage=_opt_str(args, "target_stage", "original") or "original",
        safety_backup=_opt_bool(args, "safety_backup", True),
        backup_dir=Path(backup_dir_raw) if backup_dir_raw else None,
    )
    return asdict(result)


_TOOL_SPECS: tuple[_ToolSpec, ...] = (
    _ToolSpec(
        name="inspect_changes",
        description=(
            "Collect git/working-tree diffs, detect duplicate existing repo helpers, "
            "compute deterministic complexity signals, and run repo test/lint checks."
        ),
        input_schema={
            "type": "object",
            "properties": {
                "repo_path": {"type": "string", "default": "."},
                "target": {"type": "string", "default": "working"},
                "files": {"type": "array", "items": {"type": "string"}},
                "run_checks": {"type": "boolean", "default": True},
                "check_cmd": {"type": "string"},
            },
        },
        allowed_keys=frozenset({"repo_path", "target", "files", "run_checks", "check_cmd"}),
        handler=_handle_inspect_changes,
    ),
    _ToolSpec(
        name="cross_check_review",
        description=(
            "Inspect local changes and optionally fan out a secret-redacted code review "
            "prompt to Gemini, OpenAI, and Anthropic (falling back to local-only mode if unconfigured)."
        ),
        input_schema={
            "type": "object",
            "properties": {
                "repo_path": {"type": "string", "default": "."},
                "target": {"type": "string", "default": "working"},
                "models": {"type": "array", "items": {"type": "string"}},
                "context_notes": {"type": "string", "default": ""},
                "run_checks": {"type": "boolean", "default": True},
                "do_redact": {"type": "boolean", "default": True},
            },
        },
        allowed_keys=frozenset(
            {"repo_path", "target", "models", "context_notes", "run_checks", "do_redact"}
        ),
        handler=_handle_cross_check_review,
    ),
    _ToolSpec(
        name="create_backup_record",
        description=(
            "Create or finalize a dual-stage backup entry with CHANGE_LOG.md, "
            "change.patch, MANIFEST.json, and INDEX.md."
        ),
        input_schema={
            "type": "object",
            "properties": {
                "repo_path": {"type": "string", "default": "."},
                "files": {"type": "array", "items": {"type": "string"}},
                "summary": {"type": "string"},
                "why": {"type": "string"},
                "model_used": {"type": "string", "default": "local"},
                "phase": {
                    "type": "string",
                    "enum": ["before", "after", "complete"],
                    "default": "complete",
                },
                "capture_git_head": {"type": "boolean", "default": True},
                "backup_id": {"type": "string"},
                "backup_dir": {"type": "string"},
            },
            "required": ["files", "summary", "why"],
        },
        allowed_keys=frozenset(
            {
                "repo_path",
                "files",
                "summary",
                "why",
                "model_used",
                "phase",
                "capture_git_head",
                "backup_id",
                "backup_dir",
            }
        ),
        handler=_handle_create_backup_record,
    ),
    _ToolSpec(
        name="show_diff_in_editor",
        description=(
            "Compute unified diff and optionally launch an editor diff view for either "
            "a backup entry (backup_id) or two explicit files (left_path and right_path)."
        ),
        input_schema={
            "type": "object",
            "properties": {
                "repo_path": {"type": "string", "default": "."},
                "left_path": {"type": "string"},
                "right_path": {"type": "string"},
                "backup_id": {"type": "string"},
                "left_stage": {
                    "type": "string",
                    "enum": ["original", "pre_cleanup", "after", "working"],
                    "default": "original",
                },
                "right_stage": {
                    "type": "string",
                    "enum": ["original", "pre_cleanup", "after", "working"],
                    "default": "after",
                },
                "editor": {"type": "string"},
                "dry_run": {"type": "boolean", "default": False},
                "backup_dir": {"type": "string"},
            },
        },
        allowed_keys=frozenset(
            {
                "repo_path",
                "left_path",
                "right_path",
                "backup_id",
                "left_stage",
                "right_stage",
                "editor",
                "dry_run",
                "backup_dir",
            }
        ),
        handler=_handle_show_diff_in_editor,
    ),
    _ToolSpec(
        name="restore_backup",
        description=(
            "Restore files from a backup stage ('original' or 'pre_cleanup'), removing "
            "newly added untracked files and optionally creating a safety backup first."
        ),
        input_schema={
            "type": "object",
            "properties": {
                "repo_path": {"type": "string", "default": "."},
                "backup_id": {"type": "string"},
                "target_stage": {
                    "type": "string",
                    "enum": ["original", "pre_cleanup"],
                    "default": "original",
                },
                "safety_backup": {"type": "boolean", "default": True},
                "backup_dir": {"type": "string"},
            },
            "required": ["backup_id"],
        },
        allowed_keys=frozenset(
            {"repo_path", "backup_id", "target_stage", "safety_backup", "backup_dir"}
        ),
        handler=_handle_restore_backup,
    ),
)

_TOOL_REGISTRY: dict[str, _ToolSpec] = {spec.name: spec for spec in _TOOL_SPECS}


class MCPServer:
    """Line-delimited JSON-RPC 2.0 MCP server exposing ai-code-guard tools."""

    def __init__(self, default_repo_path: Path | None = None) -> None:
        self.default_repo_path = (
            Path(default_repo_path).resolve()
            if default_repo_path is not None
            else Path(".").resolve()
        )

    def list_tools(self) -> list[dict[str, Any]]:
        """Return MCP tool definitions for tools/list."""
        return [
            {
                "name": spec.name,
                "description": spec.description,
                "inputSchema": spec.input_schema,
            }
            for spec in _TOOL_SPECS
        ]

    def call_tool(self, name: str, arguments: dict[str, Any] | None = None) -> Any:
        """Validate arguments and dispatch a registered tool by name."""
        spec = _TOOL_REGISTRY.get(name)
        if spec is None:
            raise ValueError(f"Unknown tool: {name}")
        args = {} if arguments is None else arguments
        if not isinstance(args, dict):
            raise ValueError("Tool arguments must be a JSON object")
        _reject_unknown_keys(args, spec.allowed_keys, name)
        return spec.handler(args, self.default_repo_path)

    def handle_request(self, request: dict[str, Any]) -> dict[str, Any] | None:
        """Process one JSON-RPC 2.0 message, returning None for notifications."""
        if not isinstance(request, dict):
            return _jsonrpc_error(None, -32600, "Invalid Request: expected object")

        if "id" not in request:
            return None

        req_id = request.get("id")
        method = request.get("method")
        if not isinstance(method, str) or not method:
            return _jsonrpc_error(req_id, -32600, "Invalid Request: missing method")

        if method == "notifications/initialized" and req_id is None:
            return None

        raw_params = request.get("params")
        if raw_params is None:
            params: dict[str, Any] = {}
        elif isinstance(raw_params, dict):
            params = raw_params
        else:
            return _jsonrpc_error(req_id, -32602, "Invalid params: expected object")

        if method == "initialize":
            client_proto = params.get("protocolVersion")
            protocol_version = (
                client_proto
                if isinstance(client_proto, str) and client_proto.strip()
                else _DEFAULT_PROTOCOL_VERSION
            )
            return _jsonrpc_result(
                req_id,
                {
                    "protocolVersion": protocol_version,
                    "capabilities": {"tools": {}},
                    "serverInfo": {
                        "name": "ai-code-guard",
                        "version": __version__,
                    },
                },
            )

        if method == "ping":
            return _jsonrpc_result(req_id, {})

        if method == "tools/list":
            return _jsonrpc_result(req_id, {"tools": self.list_tools()})

        if method == "tools/call":
            tool_name = params.get("name")
            if not isinstance(tool_name, str) or not tool_name.strip():
                return _jsonrpc_error(
                    req_id,
                    -32602,
                    "Invalid params: 'name' must be a non-empty string",
                )
            arguments = params.get("arguments")
            if arguments is not None and not isinstance(arguments, dict):
                return _jsonrpc_result(
                    req_id,
                    _tool_response(
                        {
                            "error": "Tool 'arguments' must be a JSON object",
                            "error_type": "TypeError",
                        },
                        is_error=True,
                    ),
                )
            try:
                payload = self.call_tool(tool_name, arguments)
                return _jsonrpc_result(req_id, _tool_response(payload, is_error=False))
            except Exception as exc:
                return _jsonrpc_result(
                    req_id,
                    _tool_response(
                        {"error": str(exc), "error_type": type(exc).__name__},
                        is_error=True,
                    ),
                )

        return _jsonrpc_error(req_id, -32601, f"Method not found: {method}")

    def serve(
        self,
        stdin: TextIO | None = None,
        stdout: TextIO | None = None,
    ) -> int:
        """Run the line-delimited JSON-RPC 2.0 stdio loop until EOF."""
        in_stream = sys.stdin if stdin is None else stdin
        out_stream = sys.stdout if stdout is None else stdout
        if stdin is None:
            ensure_utf8_stream(in_stream)
        if stdout is None:
            ensure_utf8_stream(out_stream)

        for raw_line in in_stream:
            line = raw_line.strip()
            if not line:
                continue
            try:
                message = json.loads(line)
            except json.JSONDecodeError as exc:
                response: dict[str, Any] | None = _jsonrpc_error(
                    None, -32700, f"Parse error: {exc.msg}"
                )
            else:
                if not isinstance(message, dict):
                    response = _jsonrpc_error(
                        None, -32600, "Invalid Request: expected JSON object"
                    )
                else:
                    try:
                        response = self.handle_request(message)
                    except Exception as exc:
                        response = (
                            None
                            if "id" not in message
                            else _jsonrpc_error(
                                message.get("id"), -32603, f"Internal error: {exc}"
                            )
                        )

            if response is not None:
                out_stream.write(json.dumps(response, ensure_ascii=False) + "\n")
                out_stream.flush()

        return 0


def ensure_utf8_stream(stream: TextIO) -> None:
    """Reconfigure stream to UTF-8 with replacement error handling when supported."""
    reconfigure = getattr(stream, "reconfigure", None)
    if callable(reconfigure):
        try:
            reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass


def handle_rpc_request(
    request: dict[str, Any],
    server: MCPServer | None = None,
) -> dict[str, Any] | None:
    """Handle a single JSON-RPC request dictionary using a default or provided MCPServer."""
    active_server = server if server is not None else MCPServer()
    return active_server.handle_request(request)


def run_stdio_server(
    stdin: TextIO | None = None,
    stdout: TextIO | None = None,
    default_repo_path: Path | None = None,
) -> int:
    """Start the line-delimited JSON-RPC 2.0 MCP stdio server."""
    server = MCPServer(default_repo_path=default_repo_path)
    return server.serve(stdin=stdin, stdout=stdout)
