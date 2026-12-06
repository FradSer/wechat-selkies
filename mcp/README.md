# WeChat Selkies MCP（直接读数据，不截屏）

这套 MCP 让 AI 直接读取容器里微信桌面程序的结构化数据并按元素操作界面，
全程不截屏、不传图像。分两层：

1. **界面数据桥（AT-SPI）**：读取 Qt 无障碍树（角色 / 名称 / 文本 / 状态 / 坐标），
   点击、输入中文、按键、滚动。
2. **数据库读取（可选，需 Key）**：微信 4.x 的聊天库是 SQLCipher 4 加密
   (密码派生: PBKDF2-HMAC-SHA512, 256000 iterations + AES-256-CBC, 80-byte per-page reserve)。
   `db_key_extract.py` 从运行中的微信进程内存里提取并校验 32 字节口令
   （零解密 HMAC 页校验，无误报），拿到 Key 后即可用普通 SQLite 工具
   解密读取 `message_*.db` / `session.db` / `contact.db`。

## 部署

镜像已内置依赖（`at-spi2-core`、`python3-pyatspi`、`xclip`、`xdotool`），
并设置 `QT_ACCESSIBILITY=1`、`QT_LINUX_ACCESSIBILITY_ALWAYS_ON=1`。
重新构建并重启容器：

```bash
docker compose build && docker compose up -d --force-recreate
docker exec -it wechat-selkies /scripts/mcp/run.sh doctor
```

`doctor` 返回 `atspi: ok` 且列出 `wechat_windows` 即界面桥可用。
`AT_SPI_BUS_ADDRESS` 由桥接脚本自动从微信进程会话总线获取，无需手工配置。

## 提取数据库 Key（登录后执行）

```bash
docker exec -it wechat-selkies /scripts/mcp/db_key_extract.py
```

输出 64 个十六进制字符即 32 字节口令（全库共用同一个口令）。
需要账号已登录且 `db_storage` 下已生成数据库。

解密单库（容器内或宿主机均可，需 sqlcipher/python）：

```bash
# 口令先按每库的盐派生出 AES key（SQLCipher 4 算法），或直接用 sqlcipher：
python3 - <<PY
import hashlib, hmac, sys
from pathlib import Path
key = bytes.fromhex("<64hex>")          # 提取到的口令
src = Path("/config/xwechat_files/<wxid>/db_storage/message/message_0.db")
page = src.open("rb").read(4096)
salt = page[:16]
aes_key = hashlib.pbkdf2_hmac("sha512", key, salt, 256000, 32)
print(aes_key.hex())                     # 每库独立 AES key（由口令+盐派生）
PY
```

聊天库结构（4.1.x 实测）：
- `contact.db` 表 `contact(username, alias, remark, nick_name, local_type, ...)`
- `session.db` 表 `SessionTable(username, last_timestamp, summary, ...)`
- `message/message_N.db` 表 `Msg_<md5(username)>` + `Name2Id`
  消息正文在 `message_content`，`WCDB_CT_message_content==4` 表示 zstd 压缩
  （魔数 `28 b5 2f fd`）。
- 群消息的发送者看 `real_sender_id` → `Name2Id` 的隐式 rowid。

## MCP 服务（宿主机）

```bash
cd mcp
uv venv .venv && uv pip install 'mcp>=1.20,<2'
```

Claude Code 的 `.mcp.json` 示例：

```json
{
  "mcpServers": {
    "wechat-selkies": {
      "command": "/path/to/mcp/.venv/bin/python",
      "args": ["/path/to/wechat-selkies/mcp/server.py"],
      "env": { "WECHAT_CONTAINER": "wechat-selkies" }
    }
  }
}
```

| 变量 | 默认 | 说明 |
|------|------|------|
| `WECHAT_CONTAINER` | `wechat-selkies` | `docker exec` 目标容器 |
| `WECHAT_USER` | `abc` | 桌面会话属主用户 |
| `WECHAT_DOCKER` | `docker` | Docker CLI 路径 |
| `WECHAT_BRIDGE` | `/scripts/mcp/run.sh` | 容器内桥接脚本 |
| `WECHAT_BRIDGE_TIMEOUT` | `30` | 桥接超时秒数 |

## 工具

| 工具 | 用途 |
|------|------|
| `doctor` | 无障碍、D-Bus、微信进程与辅助工具状态 |
| `list_windows` | 微信窗口列表（路径、角色、状态） |
| `get_ui_tree` | 结构化节点（角色、名称、文本、状态、动作、坐标） |
| `find_elements` | 按文本/名称/描述与角色搜索元素 |
| `read_text` | 读取节点文本（无文本时聚合子节点） |
| `read_chat` | 当前窗口最大的可读文本块（按屏幕位置排序聚合） |
| `click` | 按 AT-SPI 动作或中心坐标点击元素 |
| `type_text` | 剪贴板 + ctrl+v 输入（支持中文） |
| `press_key` / `scroll` | 按键与滚动 |
| `get_clipboard` / `set_clipboard` | 读写桌面剪贴板 |

元素路径是从桌面根起算的子索引链（如 `0.2.1`），窗口结构变化后需重新查找。
隐藏的 Qt 页面会暴露负坐标或无坐标节点，桥接已过滤；`find_elements` 只返回
有坐标的可见元素时才可点击。

## 安全与边界

- 桥接以桌面用户身份运行，能读取全部会话内容；不要把容器端口或桥接暴露给不可信方。
- 内存提取只应在你自己的账号容器里使用；提取出的口令等同聊天记录读取权。
- 界面桥只能看到已渲染内容；完整历史与搜索走数据库路径。
- 发送消息仍是桌面输入（`type_text` + `press_key Return`），发送前先确认焦点会话。

## 测试

```bash
python3 -m unittest discover -s mcp/tests -v
```

界面桥测试使用假的无障碍树；MCP 协议测试使用内存客户端。
真实容器里用 `doctor`、`get_ui_tree` 验证。
