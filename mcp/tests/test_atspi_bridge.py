"""Run with: python3 -m unittest discover -s mcp/tests -v."""

from pathlib import Path
import sys
import unittest
from unittest.mock import patch

MCP_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(MCP_DIR))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "root/scripts/mcp"))

import atspi_bridge as bridge  # noqa: E402


class FakeText:
    def __init__(self, text):
        self.text = text

    @property
    def characterCount(self):
        return len(self.text)

    def getText(self, start, end):
        return self.text[start:end]


class FakeState:
    def __init__(self, *states):
        self.states = set(states)

    def contains(self, value):
        return value in self.states


class FakeComponent:
    def __init__(self, x, y, width, height):
        self.rect = type("Rect", (), {"x": x, "y": y, "width": width, "height": height})()

    def getExtents(self, _coords):
        return self.rect

    def grabFocus(self):
        return True


class FakeAction:
    def __init__(self, names):
        self.names = names
        self.done = []

    @property
    def nActions(self):
        return len(self.names)

    def getName(self, index):
        return self.names[index]

    def doAction(self, index):
        self.done.append(self.names[index])
        return True


class FakeNode:
    def __init__(
        self,
        role="unknown",
        name="",
        text="",
        children=(),
        states=(),
        actions=(),
        extents=None,
    ):
        self.role = role
        self.name = name
        self.text = text
        self.children = list(children)
        self.states = FakeState(*states)
        self.action = FakeAction(list(actions))
        self.component = FakeComponent(*extents) if extents else None

    def getChildCount(self):
        return len(self.children)

    def getChildAtIndex(self, index):
        return self.children[index]

    def getRoleName(self):
        return self.role

    def getName(self):
        return self.name

    def getDescription(self):
        return ""

    def queryText(self):
        return FakeText(self.text) if self.text else None

    def queryValue(self):
        return None

    def queryComponent(self):
        return self.component

    def queryAction(self):
        return self.action

    def getState(self):
        return self.states


class RealLikeNode(FakeNode):
    """Mimic gi.repository.Atspi: property names, snake_case getters, no camelCase getters."""

    def __getattribute__(self, name):
        if name in ("getName", "getDescription"):
            raise AttributeError(name)
        return super().__getattribute__(name)


class FakeRegistry:
    def __init__(self, root):
        self.root = root

    def getDesktop(self, _index):
        return self.root


class FakeModule:
    DESKTOP_COORDS = 0
    STATE_SHOWING = "showing"
    STATE_VISIBLE = "visible"
    STATE_FOCUSED = "focused"
    STATE_ENABLED = "enabled"
    STATE_EDITABLE = "editable"
    STATE_SELECTED = "selected"
    STATE_CHECKED = "checked"
    STATE_FOCUSABLE = "focusable"

    def __init__(self, root):
        self.Registry = FakeRegistry(root)


class BridgeTests(unittest.TestCase):
    def setUp(self):
        self.input = FakeNode(role="text", name="input", text="", actions=("activate",), extents=(10, 10, 100, 20))
        self.messages = FakeNode(
            role="text",
            name="messages",
            text="Alice: 你好\nBob: 明天见",
            extents=(0, 40, 300, 400),
        )
        self.window = FakeNode(
            role="frame",
            name="微信",
            children=[self.messages, self.input],
            extents=(0, 0, 400, 500),
            states=("showing",),
        )
        self.app = FakeNode(role="application", name="wechat", children=[self.window])
        self.desktop = FakeNode(role="desktop", name="desktop", children=[self.app])
        self.fake = FakeModule(self.desktop)
        self.original = bridge._pyatspi
        bridge._pyatspi = self.fake

    def tearDown(self):
        bridge._pyatspi = self.original

    def test_list_windows_returns_wechat_window_with_path(self):
        windows = bridge.window_entries()
        self.assertEqual(len(windows), 1)
        self.assertEqual(windows[0]["path"], "0.0")
        self.assertEqual(windows[0]["name"], "微信")
        self.assertTrue(windows[0]["is_wechat"])

    def test_resolve_and_read_node(self):
        node = bridge.resolve([0, 0, 0])
        self.assertEqual(node, self.messages)
        result = bridge.read_node("0.0.0")
        self.assertIn("你好", result["text"])
        self.assertEqual(result["path"], "0.0.0")

    def test_tree_contains_roles_paths_and_text(self):
        result = bridge.tree("0.0", max_depth=2, include_text=True)
        roles = {node["role"] for node in result["nodes"]}
        self.assertIn("frame", roles)
        self.assertIn("text", roles)
        self.assertTrue(any("你好" in node.get("text", "") for node in result["nodes"]))

    def test_find_elements_matches_text(self):
        result = bridge.find_elements("明天", None, 5)
        self.assertEqual(len(result["matches"]), 1)
        self.assertEqual(result["matches"][0]["path"], "0.0.0")

    def test_read_chat_returns_largest_text_block(self):
        result = bridge.read_chat()
        self.assertIn("明天见", result["text"])
        paths = {segment["path"] for segment in result["segments"]}
        self.assertIn("0.0.0", paths)

    def test_click_prefers_accessibility_action(self):
        result = bridge.click("0.0.1")
        self.assertEqual(result["method"], "at-spi:activate")
        self.assertEqual(self.input.action.done, ["activate"])

    def test_click_falls_back_to_coordinate(self):
        self.input.action = FakeAction([])
        with patch.object(bridge, "_run") as run:
            result = bridge.click("0.0.1")
        self.assertEqual(result["method"], "xdotool")
        self.assertEqual(result["coordinate"], [60, 20])
        run.assert_called_once()

    def test_type_text_uses_clipboard_and_ctrl_v(self):
        with patch.object(bridge, "_run") as run:
            result = bridge.type_text("你好", "0.0.1")
        self.assertEqual(result["method"], "clipboard+ctrl+v")
        self.assertEqual(run.call_count, 2)
        self.assertIn("xclip", run.call_args_list[0].args[0])
        self.assertIn("ctrl+v", run.call_args_list[1].args[0])

    def test_invalid_path_is_rejected(self):
        with self.assertRaises(bridge.BridgeError):
            bridge.resolve([99])

    def test_key_combination_is_validated(self):
        with self.assertRaises(bridge.BridgeError):
            bridge.press_key("ctrl+s; rm -rf /")
        with patch.object(bridge, "_run") as run:
            self.assertEqual(bridge.press_key("ctrl+s"), {"pressed": "ctrl+s"})
        run.assert_called_once()

    def test_no_wechat_window_reports_actionable_error(self):
        bridge._pyatspi = FakeModule(FakeNode(role="desktop", children=[]))
        with self.assertRaisesRegex(bridge.BridgeError, "QT_ACCESSIBILITY"):
            bridge.window_entries()

    def test_node_info_accepts_property_only_atspi_objects(self):
        node = RealLikeNode(role="label", name="微信")
        info = bridge.node_info(node, [0, 0], include_text=False)
        self.assertEqual(info["name"], "微信")
        self.assertEqual(info["description"], "")

    def test_doctor_prefers_current_xwechat_files_root(self):
        with patch.object(bridge.os.path, "isdir", side_effect=lambda path: path == "/config/xwechat_files"):
            self.assertEqual(bridge._wechat_data_dir(), "/config/xwechat_files")


if __name__ == "__main__":
    unittest.main()