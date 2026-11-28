"""Real MCP HTTP discovery, scoped search, reads and owner denial."""

import json

from integration import PRIVATE, Harness


def main():
    h = Harness()
    h.save = lambda: (PRIVATE / "tools.json").write_text(
        json.dumps(h.report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    account = json.loads((PRIVATE / "test-account.json").read_text(encoding="utf-8"))
    auth = h.call("POST", "/api/auth/login", json=account)
    h.client.headers.update(
        {
            "Authorization": "Bearer " + auth["token"],
            "MCP-Protocol-Version": "2025-06-18",
            "Accept": "application/json, text/event-stream",
        }
    )
    report = json.loads((PRIVATE / "integration.json").read_text(encoding="utf-8"))
    budget = h.call("GET", "/api/budget")
    counter = iter(range(1, 30))

    def rpc(method, params=None):
        return h.call(
            "POST",
            "/api/mcp",
            json={"jsonrpc": "2.0", "id": next(counter), "method": method, "params": params or {}},
        )["result"]

    init = rpc(
        "initialize",
        {
            "protocolVersion": "2025-06-18",
            "clientInfo": {"name": "verification", "version": "1"},
            "capabilities": {},
        },
    )
    h.check("MCP negotiated version", init["protocolVersion"] == "2025-06-18")
    notification = h.client.post("/api/mcp", json={"jsonrpc": "2.0", "method": "notifications/initialized"})
    h.check("MCP initialized notification accepted", notification.status_code == 202)
    tools = rpc("tools/list")["tools"]
    h.check("MCP discovers four read tools", len(tools) == 4)
    result = rpc(
        "tools/call",
        {
            "name": "search_course",
            "arguments": {"courseId": report["course"], "query": "更新数据库再删除缓存"},
        },
    )
    hits = json.loads(result["content"][0]["text"]) if not result["isError"] else []
    h.check(
        "MCP real authorized hybrid search",
        bool(hits) and all(hit["owner"] == auth["user"]["id"] for hit in hits),
    )
    result = rpc(
        "tools/call", {"name": "read_transcript", "arguments": {"assetId": report["assets"][0]["id"]}}
    )
    h.check(
        "MCP reads current corrected revision",
        not result["isError"] and "人工核对" in result["content"][0]["text"],
    )
    result = rpc("tools/call", {"name": "read_transcript", "arguments": {"assetId": "not-owned"}})
    h.check("MCP ownership denial is a tool error", result["isError"])
    response = h.client.post(
        "/api/mcp",
        headers={"Origin": "https://untrusted.example"},
        json={"jsonrpc": "2.0", "id": 12, "method": "tools/list"},
    )
    h.check("MCP rejects external origin", response.status_code == 403)
    h.check(
        "read-only MCP uses no model calls", h.call("GET", "/api/budget")["new_calls"] == budget["new_calls"]
    )
    h.save()


if __name__ == "__main__":
    main()
