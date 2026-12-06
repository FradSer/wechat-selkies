#!/usr/bin/env python3
"""Read and drive the WeChat Qt desktop through AT-SPI, without screenshots.

This script runs inside the wechat-selkies container. It exposes a small JSON CLI
so the MCP server on the host can read structured accessibility data and act on
elements by path.

The desktop session uses dbus-launch, so a process started by `docker exec` does
not inherit the session bus address. Before importing pyatspi, this script copies
DISPLAY, DBUS_SESSION_BUS_ADDRESS, AT_SPI_BUS_ADDRESS, XAUTHORITY and
XDG_RUNTIME_DIR from the running WeChat process.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
from typing import Any, Iterable

MAX_NODES = 2000
MAX_TEXT = 20000
WECHAT_NAMES = ("wechat", "weixin", "微信")


class BridgeError(RuntimeError):
    pass


def _read_environ(pid: int) -> dict[str, str]:
    try:
        with open(f"/proc/{pid}/environ", "rb") as handle:
            data = handle.read()
    except OSError:
        return {}
    result: dict[str, str] = {}
    for entry in data.split(b"\0"):
        if b"=" not in entry:
            continue
        name, _, value = entry.partition(b"=")
        result[name.decode("utf-8", "replace")] = value.decode("utf-8", "replace")
    return result


def _wechat_pids() -> list[int]:
    pids: list[int] = []
    try:
        entries = os.listdir("/proc")
    except OSError:
        return pids
    for entry in entries:
        if not entry.isdigit():
            continue
        pid = int(entry)
        try:
            with open(f"/proc/{pid}/comm", encoding="utf-8") as handle:
                comm = handle.read().strip().lower()
            exe = os.readlink(f"/proc/{pid}/exe")
        except OSError:
            continue
        if comm in ("wechat", "weixin") or exe.endswith("/opt/wechat/wechat"):
            pids.append(pid)
    return pids


def _session_environment() -> dict[str, str]:
    candidates = _wechat_pids()
    for pid in candidates:
        environment = _read_environ(pid)
        if environment.get("DBUS_SESSION_BUS_ADDRESS") or environment.get("DISPLAY"):
            return environment
    for name in ("openbox", "openbox-session"):
        try:
            output = subprocess.run(
                ["pgrep", "-u", "abc", "-x", name], capture_output=True, text=True, check=False
            ).stdout.split()
        except OSError:
            output = []
        for value in output:
            environment = _read_environ(int(value))
            if environment.get("DBUS_SESSION_BUS_ADDRESS"):
                return environment
    try:
        entries = os.listdir("/proc")
    except OSError:
        return {}
    for entry in entries:
        if not entry.isdigit():
            continue
        environment = _read_environ(int(entry))
        if environment.get("DISPLAY") and environment.get("DBUS_SESSION_BUS_ADDRESS"):
            return environment
    return {}


def _query_at_spi_bus_address(session_bus: str) -> str | None:
    try:
        output = subprocess.run(
            ["busctl", "--address", session_bus, "call", "org.a11y.Bus",
             "/org/a11y/bus", "org.a11y.Bus", "GetAddress"],
            capture_output=True, text=True, timeout=10, check=False,
        ).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return None
    match = re.fullmatch(r's "(.+)"', output)
    return match.group(1) if match else None


def _inherit_session_environment() -> None:
    environment = _session_environment()
    for name in (
        "DISPLAY",
        "XAUTHORITY",
        "DBUS_SESSION_BUS_ADDRESS",
        "AT_SPI_BUS_ADDRESS",
        "XDG_RUNTIME_DIR",
        "HOME",
    ):
        if name in environment and name not in os.environ:
            os.environ[name] = environment[name]
    os.environ.setdefault("QT_ACCESSIBILITY", "1")
    session_bus = os.environ.get("DBUS_SESSION_BUS_ADDRESS", "")
    if session_bus and not os.environ.get("AT_SPI_BUS_ADDRESS"):
        address = _query_at_spi_bus_address(session_bus)
        if address:
            os.environ["AT_SPI_BUS_ADDRESS"] = address
    if not os.environ.get("AT_SPI_BUS_ADDRESS"):
        runtime = os.environ.get("XDG_RUNTIME_DIR", "/tmp")
        for candidate in (Path(runtime) / "at-spi" / "bus_1", Path.home() / ".cache" / "at-spi"):
            if (candidate / "bus_1").exists() or candidate.name == "bus_1" and candidate.exists():
                os.environ["AT_SPI_BUS_ADDRESS"] = f"unix:path={candidate}"
                break


_pyatspi: Any = None


def atspi() -> Any:
    global _pyatspi
    if _pyatspi is None:
        _inherit_session_environment()
        try:
            import pyatspi
        except ImportError as exc:
            raise BridgeError(
                "pyatspi is missing in the container; rebuild the image so "
                "python3-pyatspi and at-spi2-core are installed"
            ) from exc
        _pyatspi = pyatspi
    return _pyatspi


def _safe(call, default=None):
    try:
        return call()
    except Exception:
        return default


def _attr(obj, name: str, default=None):
    try:
        value = getattr(obj, name)
    except Exception:
        return default
    if callable(value):
        return _safe(value, default)
    return value


def _node_name(node) -> str:
    value = _attr(node, "name")
    if value:
        return value
    for method in ("get_name", "getName"):
        callable_method = getattr(node, method, None)
        if callable(callable_method):
            value = _safe(callable_method, "")
            if value:
                return value
    return ""


def _node_description(node) -> str:
    value = _attr(node, "description")
    if value:
        return value
    for method in ("get_description", "getDescription"):
        callable_method = getattr(node, method, None)
        if callable(callable_method):
            value = _safe(callable_method, "")
            if value:
                return value
    return ""


def _children(node) -> Iterable[Any]:
    count = _safe(node.getChildCount, 0) or 0
    for index in range(count):
        child = _safe(lambda i=index: node.getChildAtIndex(i))
        if child is not None:
            yield child


def _path_text(path: list[int]) -> str:
    return ".".join(str(part) for part in path)


def _parse_path(value: str) -> list[int]:
    if not value or not all(part.isdigit() for part in value.split(".")):
        raise BridgeError("path must be child indexes separated by dots, for example 0.2.1")
    return [int(part) for part in value.split(".")]


def _node_text(node, limit: int = MAX_TEXT) -> str:
    text = _safe(node.queryText)
    if text is None:
        return ""
    count = _attr(text, "characterCount", 0) or 0
    if count <= 0:
        return ""
    value = _safe(lambda: text.getText(0, count), "") or ""
    return value[:limit]


def _node_value(node) -> Any:
    value = _safe(node.queryValue)
    if value is None:
        return None
    return _attr(value, "currentValue")


_COORD_SOURCE: dict[int, str] = {}


def _node_extents(node) -> list[int] | None:
    component = _safe(node.queryComponent)
    if component is None:
        return None
    desktop = getattr(atspi(), "DESKTOP_COORDS", None)
    if desktop is not None:
        extents = _safe(lambda c=desktop: component.getExtents(c))
        if extents is not None and extents.width > 0 and extents.height > 0:
            _COORD_SOURCE[id(node)] = "DESKTOP_COORDS"
            return [int(extents.x), int(extents.y), int(extents.width), int(extents.height)]
    window_coords = getattr(atspi(), "WINDOW_COORDS", None)
    if window_coords is not None:
        extents = _safe(lambda c=window_coords: component.getExtents(c))
        if (
            extents is not None
            and extents.width > 0
            and extents.height > 0
            and extents.x >= 0
            and extents.y >= 0
        ):
            _COORD_SOURCE[id(node)] = "WINDOW_COORDS"
            return [int(extents.x), int(extents.y), int(extents.width), int(extents.height)]
    return None


def _node_actions(node) -> list[str]:
    action = _safe(node.queryAction)
    if action is None:
        return []
    return [
        name
        for index in range(_attr(action, "nActions", 0) or 0)
        if (name := _safe(lambda i=index: action.getName(i), ""))
    ]


def _node_states(node) -> list[str]:
    state = _safe(node.getState)
    if state is None:
        return []
    names = (
        "SHOWING",
        "VISIBLE",
        "FOCUSED",
        "ENABLED",
        "EDITABLE",
        "SELECTED",
        "CHECKED",
        "FOCUSABLE",
    )
    module = atspi()
    result = []
    for name in names:
        value = getattr(module, f"STATE_{name}", None)
        if value is not None and _safe(lambda v=value: state.contains(v), False):
            result.append(name)
    return result


def node_info(node, path: list[int] | None = None, include_text: bool = True) -> dict[str, Any]:
    info: dict[str, Any] = {
        "path": _path_text(path) if path is not None else None,
        "role": _safe(node.getRoleName, ""),
        "name": _node_name(node),
        "description": _node_description(node),
        "actions": _node_actions(node),
        "states": _node_states(node),
    }
    value = _node_value(node)
    if value is not None:
        info["value"] = value
    extents = _node_extents(node)
    if extents is not None:
        info["extents"] = extents
    if include_text:
        text = _node_text(node)
        if text:
            info["text"] = text
    return info


def desktop_root() -> Any:
    return atspi().Registry.getDesktop(0)


def resolve(path: list[int]) -> Any:
    node = desktop_root()
    for index in path:
        node = _safe(lambda i=index: node.getChildAtIndex(i))
        if node is None:
            raise BridgeError(f"no accessible node at path {_path_text(path)}")
    return node


def _is_wechat(app) -> bool:
    name = _node_name(app).lower()
    return any(candidate in name for candidate in WECHAT_NAMES)


def window_entries(all_apps: bool = False) -> list[dict[str, Any]]:
    root = desktop_root()
    entries: list[dict[str, Any]] = []
    for app_index, app in enumerate(_children(root)):
        is_wechat = _is_wechat(app)
        if not all_apps and not is_wechat:
            continue
        for window_index, window in enumerate(_children(app)):
            entries.append(
                {
                    **node_info(window, [app_index, window_index], include_text=False),
                    "app": _node_name(app),
                    "is_wechat": is_wechat,
                }
            )
    if not entries and not all_apps:
        raise BridgeError(
            "no WeChat accessibility window found; ensure WeChat is running and "
            "QT_ACCESSIBILITY=1 was set before it started"
        )
    return entries


def _walk(
    node,
    path: list[int],
    depth: int,
    max_depth: int,
    include_text: bool,
    result: list[dict[str, Any]],
) -> None:
    if len(result) >= MAX_NODES:
        return
    result.append(node_info(node, path, include_text))
    if depth >= max_depth:
        return
    for index, child in enumerate(_children(node)):
        _walk(child, path + [index], depth + 1, max_depth, include_text, result)


def tree(path: str | None, max_depth: int, include_text: bool) -> dict[str, Any]:
    if path:
        node = resolve(_parse_path(path))
        result: list[dict[str, Any]] = []
        _walk(node, _parse_path(path), 0, max_depth, include_text, result)
        return {"nodes": result, "truncated": len(result) >= MAX_NODES}
    return {"windows": window_entries(all_apps=False)}


def _wechat_windows() -> list[tuple[list[int], Any]]:
    root = desktop_root()
    result: list[tuple[list[int], Any]] = []
    for app_index, app in enumerate(_children(root)):
        if not _is_wechat(app):
            continue
        for window_index, window in enumerate(_children(app)):
            result.append(([app_index, window_index], window))
    return result


def _iter_text_nodes(node) -> Iterable[tuple[list[int], Any]]:
    stack = [([], node)]
    visited = 0
    while stack and visited < MAX_NODES * 2:
        path, current = stack.pop()
        visited += 1
        if _node_text(current).strip() or _node_name(current).strip():
            yield path, current
        children = list(_children(current))
        for index in range(len(children) - 1, -1, -1):
            stack.append((path + [index], children[index]))


def find_elements(query: str | None, role: str | None, limit: int) -> dict[str, Any]:
    needle = (query or "").lower()
    role_needle = (role or "").lower()
    matches: list[dict[str, Any]] = []
    visited = 0
    for window_path, window in _wechat_windows():
        stack = [(window_path, window)]
        while stack and len(matches) < limit and visited < MAX_NODES * 2:
            path, node = stack.pop()
            visited += 1
            info = node_info(node, path, include_text=True)
            haystack = " ".join(
                str(info.get(key, "")) for key in ("name", "description", "text", "value")
            ).lower()
            if (not needle or needle in haystack) and (
                not role_needle or role_needle in str(info.get("role", "")).lower()
            ):
                matches.append(info)
            for index, child in enumerate(_children(node)):
                stack.append((path + [index], child))
    return {"matches": matches, "truncated": len(matches) >= limit}


def read_node(path: str) -> dict[str, Any]:
    parsed = _parse_path(path)
    node = resolve(parsed)
    text = _node_text(node)
    if not text.strip():
        parts: list[str] = []
        seen: set[str] = set()
        for child_path, child in _iter_text_nodes(node):
            value = _node_text(child).strip() or _node_name(child).strip()
            if value and value not in seen:
                seen.add(value)
                parts.append(value)
        text = "\n".join(parts) or _node_name(node)
    return {**node_info(node, parsed, include_text=False), "text": text[:MAX_TEXT]}


def read_chat() -> dict[str, Any]:
    segments: list[dict[str, Any]] = []
    seen: set[str] = set()
    for window_path, window in _wechat_windows():
        for path, node in _iter_text_nodes(window):
            text = _node_text(node).strip() or _node_name(node).strip()
            if len(text) < 2 or text in seen:
                continue
            seen.add(text)
            extents = _node_extents(node) or [0, 0, 0, 0]
            segments.append(
                {
                    "path": _path_text(window_path + path),
                    "role": _safe(node.getRoleName, ""),
                    "name": _node_name(node),
                    "extents": extents,
                    "text": text,
                }
            )
    if not segments:
        raise BridgeError(
            "no readable chat text found; the message list may render text in a "
            "custom widget. Run doctor or inspect get_ui_tree"
        )
    segments.sort(key=lambda item: (item["extents"][1], item["extents"][0]))
    combined = "\n".join(segment["text"] for segment in segments)
    return {
        "path": segments[0]["path"],
        "segments": segments[:200],
        "characters": len(combined),
        "text": combined[:MAX_TEXT],
    }


def _run(command: list[str], text: str | None = None) -> str:
    try:
        process = subprocess.run(
            command,
            input=text.encode("utf-8") if text is not None else None,
            capture_output=True,
            timeout=15,
            check=False,
        )
    except FileNotFoundError as exc:
        raise BridgeError(f"{command[0]} is missing in the container") from exc
    except subprocess.TimeoutExpired as exc:
        raise BridgeError(f"{command[0]} timed out") from exc
    if process.returncode != 0:
        detail = process.stderr.decode("utf-8", "replace").strip()
        raise BridgeError(f"{command[0]} failed: {detail[:300]}")
    return process.stdout.decode("utf-8", "replace")


def _focus(path: str | None) -> None:
    if not path:
        return
    node = resolve(_parse_path(path))
    component = _safe(node.queryComponent)
    if component is None or not _safe(component.grabFocus, False):
        raise BridgeError(f"cannot focus {path}")


_COORD_SOURCE: dict[int, str] = {}


def _window_origin() -> list[int] | None:
    for window_path, window in _wechat_windows():
        extents = _node_extents(window)
        if extents is not None and extents[2] > 0:
            return extents
    return None


def _clickable_extents(node) -> tuple[list[int], Any] | None:
    extents = _node_extents(node)
    if extents is not None:
        return extents, node
    for child in _children(node):
        found = _clickable_extents(child)
        if found is not None:
            return found
    return None


def _absolutize(node, extents: list[int]) -> list[int]:
    x, y, width, height = extents
    source = _COORD_SOURCE.get(id(node), "DESKTOP_COORDS")
    if source == "WINDOW_COORDS":
        origin = _window_origin()
        if origin is not None:
            x += origin[0]
            y += origin[1]
    return [x, y, width, height]


def _click_center(path: str) -> tuple[int, int, str]:
    node = resolve(_parse_path(path))
    found = _clickable_extents(node)
    if found is None:
        raise BridgeError(f"node {path} has no click action and no visible extents")
    extents, owner = found
    x, y, width, height = _absolutize(owner, extents)
    return x + width // 2, y + height // 2, f"{x},{y},{width}x{height}"


def click(path: str) -> dict[str, Any]:
    parsed = _parse_path(path)
    node = resolve(parsed)
    action = _safe(node.queryAction)
    for index in range(_attr(action, "nActions", 0) or 0):
        name = (_safe(lambda i=index: action.getName(i), "") or "").lower()
        if name in ("click", "press", "activate"):
            if _safe(lambda i=index: action.doAction(i), False):
                return {"clicked": path, "method": f"at-spi:{name}"}
    if "setfocus" in [a.lower() for a in _node_actions(node)]:
        component = _safe(node.queryComponent)
        if component is not None and _safe(component.grabFocus, False):
            x, y, source = _click_center(path)
            _run(["xdotool", "mousemove", str(x), str(y), "click", "1"])
            return {"clicked": path, "method": "focus+xdotool", "coordinate": [x, y], "extents": source}
    x, y, source = _click_center(path)
    _run(["xdotool", "mousemove", str(x), str(y), "click", "1"])
    return {"clicked": path, "method": "xdotool", "coordinate": [x, y], "extents": source}


def type_text(text: str, path: str | None = None) -> dict[str, Any]:
    if not text:
        raise BridgeError("text is empty")
    _focus(path)
    _run(["xclip", "-selection", "clipboard", "-loops", "3", "-silent"], text)
    _run(["xdotool", "key", "--clearmodifiers", "ctrl+v"])
    time.sleep(0.2)
    return {"typed": len(text), "method": "clipboard+ctrl+v", "path": path}


def press_key(keys: str) -> dict[str, Any]:
    if not re.fullmatch(r"[A-Za-z0-9+_.-]+", keys):
        raise BridgeError("keys must be a key combination such as Return or ctrl+s")
    _run(["xdotool", "key", "--clearmodifiers", keys])
    return {"pressed": keys}


def scroll(direction: str, amount: int = 3, path: str | None = None) -> dict[str, Any]:
    button = {"up": "4", "down": "5", "left": "6", "right": "7"}.get(direction)
    if button is None:
        raise BridgeError("direction must be up, down, left or right")
    if amount < 1 or amount > 50:
        raise BridgeError("amount must be between 1 and 50")
    command = ["xdotool"]
    if path:
        node = resolve(_parse_path(path))
        extents = _node_extents(node)
        if extents is None:
            raise BridgeError(f"node {path} has no visible extents")
        x, y, width, height = _absolutize(node, extents)
        command += ["mousemove", str(x + width // 2), str(y + height // 2)]
    command += ["click", "--repeat", str(amount), button]
    _run(command)
    return {"direction": direction, "amount": amount, "path": path}


def clipboard() -> dict[str, Any]:
    return {"text": _run(["xclip", "-selection", "clipboard", "-o"])}


def set_clipboard(text: str) -> dict[str, Any]:
    _run(["xclip", "-selection", "clipboard", "-loops", "3", "-silent"], text)
    return {"characters": len(text)}


def _wechat_data_dir() -> str | None:
    for path in ("/config/xwechat_files", "/config/Documents/xwechat_files"):
        if os.path.isdir(path):
            return path
    return None


def doctor() -> dict[str, Any]:
    report: dict[str, Any] = {
        "display": os.environ.get("DISPLAY"),
        "dbus_session_bus": bool(os.environ.get("DBUS_SESSION_BUS_ADDRESS")),
        "at_spi_bus": bool(os.environ.get("AT_SPI_BUS_ADDRESS")),
        "qt_accessibility": os.environ.get("QT_ACCESSIBILITY"),
        "wechat_pids": _wechat_pids(),
        "tools": {},
    }
    for tool in ("xdotool", "xclip"):
        report["tools"][tool] = bool(
            subprocess.run(["which", tool], capture_output=True, check=False).returncode == 0
        )
    try:
        module = atspi()
        root = module.Registry.getDesktop(0)
        report["atspi"] = "ok"
        report["applications"] = [
            {"name": _node_name(app), "role": _safe(app.getRoleName, "")}
            for app in _children(root)
        ]
        report["wechat_windows"] = window_entries(all_apps=False)
    except BridgeError as exc:
        report["atspi"] = f"error: {exc}"
    report["wechat_data_dir"] = _wechat_data_dir()
    return report


COMMANDS = {
    "doctor": doctor,
    "windows": window_entries,
    "tree": tree,
    "find": find_elements,
    "read": read_node,
    "chat": read_chat,
    "click": click,
    "type": type_text,
    "key": press_key,
    "scroll": scroll,
    "clipboard": clipboard,
    "set-clipboard": set_clipboard,
}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=sorted(COMMANDS))
    parser.add_argument("--path")
    parser.add_argument("--depth", type=int, default=8)
    parser.add_argument("--query")
    parser.add_argument("--role")
    parser.add_argument("--limit", type=int, default=20)
    parser.add_argument("--text")
    parser.add_argument("--keys")
    parser.add_argument("--direction")
    parser.add_argument("--amount", type=int, default=3)
    parser.add_argument("--all", action="store_true")
    parser.add_argument("--no-text", action="store_true")
    args = parser.parse_args(argv)

    try:
        if args.command == "windows":
            payload = window_entries(all_apps=args.all)
        elif args.command == "tree":
            payload = tree(args.path, max(0, min(args.depth, 50)), not args.no_text)
        elif args.command == "find":
            if not args.query and not args.role:
                raise BridgeError("find needs --query or --role")
            payload = find_elements(args.query, args.role, max(1, min(args.limit, 100)))
        elif args.command == "read":
            if not args.path:
                raise BridgeError("read needs --path")
            payload = read_node(args.path)
        elif args.command == "chat":
            payload = read_chat()
        elif args.command == "click":
            if not args.path:
                raise BridgeError("click needs --path")
            payload = click(args.path)
        elif args.command == "type":
            payload = type_text(args.text or "", args.path)
        elif args.command == "key":
            payload = press_key(args.keys or "")
        elif args.command == "scroll":
            payload = scroll(args.direction or "", args.amount, args.path)
        elif args.command == "clipboard":
            payload = clipboard()
        elif args.command == "set-clipboard":
            payload = set_clipboard(args.text or "")
        else:
            payload = doctor()
    except BridgeError as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=False))
        return 1
    print(json.dumps(payload, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())