"""Verify the public HTTPS endpoint with the official MCP SDK."""
import asyncio
import getpass
import os
import ssl
import sys
from urllib.parse import urlsplit

import httpx2
from mcp import Client
from mcp.client.streamable_http import streamable_http_client


async def check(url, token, *, mode="auto", context=None):
    target = urlsplit(url)
    if target.scheme != "https" or not target.hostname or target.username or target.query or target.fragment:
        raise ValueError("请提供完整 HTTPS 地址，令牌请单独输入")
    async with httpx2.AsyncClient(headers={"Authorization": "Bearer " + token},
                                  verify=context or ssl.create_default_context(), timeout=60) as http:
        async with Client(streamable_http_client(url, http_client=http), mode=mode) as client:
            tools = await client.list_tools()
            print("已连接", ", ".join(sorted(t.name for t in tools.tools)))
            result = await client.call_tool("topics", {"chapter": 1})
            if result.is_error:
                raise RuntimeError("topics 调用失败")
            print("第一章词表查询成功")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit("用法: python server/check_mcp.py https://math.example.org/api/mcp")
    asyncio.run(check(sys.argv[1], os.environ.get("QB_MCP_TOKEN") or getpass.getpass("MCP 令牌（输入隐藏） ")))
