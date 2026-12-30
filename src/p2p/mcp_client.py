"""Long-lived MCP stdio client with code-enforced per-agent allow-list and audit logging."""

from __future__ import annotations

import asyncio
import json
import os
import sys
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from mcp import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client

from p2p.guardrails import ToolNotAllowedError, assert_tool_allowed


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


class MCPToolClient:
    """Thread-safe synchronous facade over a single long-lived MCP stdio session."""

    def __init__(self, env_overrides: dict[str, str] | None = None) -> None:
        self._env_overrides = dict(env_overrides or {})
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self._session: ClientSession | None = None
        self._ready_event = threading.Event()
        self._stop_event: asyncio.Event | None = None
        self._startup_error: Exception | None = None
        self._lock = threading.Lock()
        self._subprocess_model_calls = 0

    def start(self) -> None:
        """Start the background event loop thread and establish the stdio MCP session."""
        with self._lock:
            if self._session is not None:
                return
            self._ready_event.clear()
            self._startup_error = None
            self._thread = threading.Thread(
                target=self._run_loop, name="mcp-stdio-client", daemon=True
            )
            self._thread.start()
            self._ready_event.wait(timeout=30.0)
            if self._startup_error is not None:
                raise self._startup_error
            if self._session is None:
                raise TimeoutError("Timed out starting MCP stdio server session.")

    def _run_loop(self) -> None:
        loop = asyncio.new_event_loop()
        self._loop = loop
        asyncio.set_event_loop(loop)
        try:
            loop.run_until_complete(self._session_lifecycle())
        except Exception as exc:
            self._startup_error = exc
            self._ready_event.set()
        finally:
            loop.close()

    async def _session_lifecycle(self) -> None:
        server_script = Path(__file__).with_name("mcp_server.py")
        src_dir = str(Path(__file__).resolve().parents[1])

        env = dict(os.environ)
        existing_pythonpath = env.get("PYTHONPATH", "")
        env["PYTHONPATH"] = (
            f"{src_dir}{os.pathsep}{existing_pythonpath}" if existing_pythonpath else src_dir
        )
        env["PYTHONUNBUFFERED"] = "1"
        env.update(self._env_overrides)

        params = StdioServerParameters(
            command=sys.executable,
            args=[str(server_script)],
            env=env,
        )
        self._stop_event = asyncio.Event()

        async with stdio_client(params) as (read_stream, write_stream):
            async with ClientSession(read_stream, write_stream) as session:
                await session.initialize()
                self._session = session
                self._ready_event.set()
                await self._stop_event.wait()
        self._session = None

    def close(self) -> None:
        """Close the stdio MCP session and join the background thread."""
        with self._lock:
            if self._loop is not None and self._stop_event is not None:
                self._loop.call_soon_threadsafe(self._stop_event.set)
            if self._thread is not None:
                self._thread.join(timeout=10.0)
                self._thread = None
            self._loop = None
            self._session = None

    def __enter__(self) -> MCPToolClient:
        self.start()
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()

    def _ensure_started(self) -> tuple[asyncio.AbstractEventLoop, ClientSession]:
        if self._session is None or self._loop is None:
            self.start()
        assert self._loop is not None and self._session is not None
        return self._loop, self._session

    def list_tools(self) -> list[str]:
        """Return the sorted list of tool names exposed by the MCP server."""
        loop, session = self._ensure_started()
        future = asyncio.run_coroutine_threadsafe(session.list_tools(), loop)
        response = future.result(timeout=15.0)
        return sorted(tool.name for tool in response.tools)

    def consume_subprocess_model_calls(self) -> int:
        """Return and reset accumulated LLM calls reported by MCP server tools."""
        with self._lock:
            count = self._subprocess_model_calls
            self._subprocess_model_calls = 0
            return count

    def call_tool(
        self,
        agent_name: str,
        tool_name: str,
        arguments: dict[str, Any] | None = None,
        audit_log: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        """Enforce agent allow-list in code, invoke MCP tool over stdio, and parse JSON."""
        args = dict(arguments or {})
        try:
            assert_tool_allowed(agent_name, tool_name)
        except ToolNotAllowedError as exc:
            if audit_log is not None:
                audit_log.append(
                    {
                        "timestamp": _utc_now_iso(),
                        "actor": agent_name,
                        "action": "tool_call_refused",
                        "status": "refused",
                        "details": {"tool": tool_name, "reason": str(exc)},
                    }
                )
            raise

        loop, session = self._ensure_started()
        future = asyncio.run_coroutine_threadsafe(
            session.call_tool(tool_name, arguments=args), loop
        )
        result = future.result(timeout=90.0)

        parsed = self._parse_tool_result(result)
        is_error = bool(getattr(result, "isError", False))

        if audit_log is not None:
            audit_log.append(
                {
                    "timestamp": _utc_now_iso(),
                    "actor": agent_name,
                    "action": f"mcp_tool:{tool_name}",
                    "status": "error" if is_error else "ok",
                    "details": {
                        "arguments": {
                            k: v for k, v in args.items() if k not in ("lines", "vendor_selection")
                        },
                        "ok": False
                        if is_error
                        else (
                            parsed.get("ok", parsed.get("found", True))
                            if isinstance(parsed, dict)
                            else True
                        ),
                    },
                }
            )
        if is_error:
            raise RuntimeError(
                f"MCP tool '{tool_name}' failed: {parsed.get('raw_text', parsed)}"
            )

        if tool_name == "research_suppliers" and isinstance(parsed, dict):
            sub_calls = int(parsed.get("model_calls_used", 0) or 0)
            if sub_calls > 0:
                with self._lock:
                    self._subprocess_model_calls += sub_calls
        return parsed

    @staticmethod
    def _parse_tool_result(result: Any) -> dict[str, Any]:
        structured = getattr(result, "structuredContent", None)
        if isinstance(structured, dict):
            if "result" in structured and isinstance(structured["result"], dict) and len(structured) == 1:
                return structured["result"]
            return structured

        content = getattr(result, "content", None) or []
        texts = [
            getattr(item, "text", "")
            for item in content
            if getattr(item, "text", None) is not None
        ]
        joined = "\n".join(t for t in texts if t).strip()
        if not joined:
            return {}
        try:
            data = json.loads(joined)
            return data if isinstance(data, dict) else {"value": data}
        except json.JSONDecodeError:
            return {"raw_text": joined, "is_error": bool(getattr(result, "isError", False))}
