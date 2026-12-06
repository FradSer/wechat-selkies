#!/bin/bash
set -euo pipefail

# The container's WeChat session owns the accessibility bus. The bridge inherits
# DISPLAY and the session bus address from the running WeChat process itself.
exec /usr/bin/python3 /scripts/mcp/atspi_bridge.py "$@"