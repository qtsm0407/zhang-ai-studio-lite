#!/usr/bin/env bash
set -eu
umask 077
if [ -e /etc/studio-mcp.env ]; then
  echo "Existing configuration retained. Edit /etc/studio-mcp.env to change settings."
  exit 0
fi
token=$(openssl rand -hex 32)
cat > /etc/studio-mcp.env <<EOF
QB_MCP_TOKEN=$token
WORKSPACE_MCP_UPSTREAM=http://127.0.0.1:8081/mcp
QB_MCP_PROFILE=core
QB_MCP_ENABLE_UPLOAD=0
QB_MCP_ENABLE_WRITE=0
EOF
