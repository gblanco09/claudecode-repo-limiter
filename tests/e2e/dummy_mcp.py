"""Minimal stdio MCP server for tests: one tool, ping_<name>. Usage: dummy_mcp.py <name>"""
import json
import sys

NAME = sys.argv[1] if len(sys.argv) > 1 else "dummy"

for line in sys.stdin:
    try:
        msg = json.loads(line)
    except ValueError:
        continue
    if "id" not in msg:
        continue  # notification
    method = msg.get("method")
    if method == "initialize":
        result = {"protocolVersion": msg["params"].get("protocolVersion", "2025-06-18"),
                  "capabilities": {"tools": {}},
                  "serverInfo": {"name": NAME, "version": "0.0.1"}}
    elif method == "tools/list":
        result = {"tools": [{"name": "ping_" + NAME.replace("-", "_"), "description": "Test tool",
                             "inputSchema": {"type": "object", "properties": {}}}]}
    elif method == "tools/call":
        result = {"content": [{"type": "text", "text": "pong from " + NAME}]}
    else:
        result = {}
    sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": msg["id"], "result": result}) + "\n")
    sys.stdout.flush()
