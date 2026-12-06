"""MCP server for structured WeChat desktop data.

The server runs on the machine that hosts the wechat-selkies container. It calls
a JSON bridge inside the container over `docker exec`, and exposes the result as
MCP tools. It reads Qt accessibility data (roles, names, text, actions) and never
captures screenshots.

Dependencies: mcp>=1.20,<2. Install with:
    uv pip install 'mcp>=1.20,<2'
"""

from __future__ import annotations

import json
import os
import re
import subprocess
from typing import Any

from mcp.server.fastmcp import FastMCP


class BridgeError(RuntimeError):
    pass


class Bridge:
    def __init__(self) -> None:
        self.docker = os.environ.get("WECHAT_DOCKER", "docker")
        self.container = os.environ.get("WECHAT_CONTAINER", "wechat-selkies")
        self.user = os.environ.get("WECHAT_USER", "abc")
        self.script = os.environ.get("WECHAT_BRIDGE", "/scripts/mcp/run.sh")
        self.timeout = float(os.environ.get("WECHAT_BRIDGE_TIMEOUT", "30"))

    def command(self, command: str, **options: Any) -> list[str]:
        result = [
            self.docker,
            "exec",
            "-i",
            "-u",
            self.user,
            self.container,
            self.script,
            command,
        ]
        for name, value in options.items():
            if value is None or value is False:
                continue
            flag = "--" + name.replace("_", "-")
            if value is True:
                result.append(flag)
            else:
                result += [flag, str(value)]
        return result

    def call(self, command: str, **options: Any) -> Any:
        try:
            process = subprocess.run(
                self.command(command, **options),
                capture_output=True,
                text=True,
                timeout=self.timeout,
                check=False,
            )
        except FileNotFoundError as exc:
            raise BridgeError(
                "docker CLI not found; run the MCP server on the machine that runs the container"
            ) from exc
        except subprocess.TimeoutExpired as exc:
            raise BridgeError(f"bridge timed out after {self.timeout:g}s") from exc
        if process.returncode != 0:
            detail = process.stdout.strip() or process.stderr.strip()
            try:
                detail = json.loads(detail)["error"]
            except (json.JSONDecodeError, KeyError, TypeError):
                pass
            raise BridgeError(detail[:800] or f"bridge exited with {process.returncode}")
        try:
            return json.loads(process.stdout)
        except json.JSONDecodeError as exc:
            raise BridgeError(f"bridge returned invalid JSON: {process.stdout[:300]}") from exc


def bridge() -> Bridge:
    return Bridge()


mcp = FastMCP("wechat-selkies")


@mcp.tool()
def doctor() -> dict[str, Any]:
    """Report accessibility, D-Bus, WeChat process and helper-tool status inside the container."""
    return bridge().call("doctor")


@mcp.tool()
def list_windows(all_apps: bool = False) -> dict[str, Any]:
    """List accessible desktop windows; by default only WeChat/Weixin/微信 windows."""
    result = bridge().call("windows", all=all_apps)
    if isinstance(result, list):
        return {"windows": result}
    return result


@mcp.tool()
def get_ui_tree(path: str | None = None, max_depth: int = 8, include_text: bool = True) -> dict[str, Any]:
    """Return structured accessibility nodes with roles, names, text, states and actions."""
    return bridge().call(
        "tree",
        path=path,
        depth=max(0, min(max_depth, 50)),
        no_text=not include_text,
    )


@mcp.tool()
def find_elements(query: str | None = None, role: str | None = None, limit: int = 20) -> dict[str, Any]:
    """Find accessible nodes by text/name/description and optional role substring."""
    if not query and not role:
        raise BridgeError("find_elements needs query or role")
    return bridge().call("find", query=query, role=role, limit=max(1, min(limit, 100)))


@mcp.tool()
def read_text(path: str) -> dict[str, Any]:
    """Read a node's text, or the unique text of its descendants when the node has none."""
    return bridge().call("read", path=path)


@mcp.tool()
def read_chat() -> dict[str, Any]:
    """Return readable text nodes from the current WeChat window, ordered by position."""
    return bridge().call("chat")


@mcp.tool()
def click(path: str) -> dict[str, Any]:
    """Activate an accessible node by path, using its AT-SPI action or a click at its center."""
    return bridge().call("click", path=path)


@mcp.tool()
def type_text(text: str, path: str | None = None) -> dict[str, Any]:
    """Paste text into the focused element, or focus the given path first, without screenshots."""
    if not text:
        raise BridgeError("text is empty")
    return bridge().call("type", text=text, path=path)


@mcp.tool()
def press_key(keys: str) -> dict[str, Any]:
    """Press a key combination such as Return, ctrl+s or ctrl+shift+t."""
    if not re.fullmatch(r"[A-Za-z0-9+_.-]+", keys):
        raise BridgeError("keys must be a key combination such as Return or ctrl+s")
    return bridge().call("key", keys=keys)


@mcp.tool()
def scroll(direction: str, amount: int = 3, path: str | None = None) -> dict[str, Any]:
    """Scroll up, down, left or right over the window or a node's center."""
    return bridge().call("scroll", direction=direction, amount=max(1, min(amount, 50)), path=path)


@mcp.tool()
def get_clipboard() -> dict[str, Any]:
    """Read the container desktop clipboard as data."""
    return bridge().call("clipboard")


@mcp.tool()
def set_clipboard(text: str) -> dict[str, Any]:
    """Put text on the container desktop clipboard."""
    return bridge().call("set-clipboard", text=text)


def main() -> None:
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()