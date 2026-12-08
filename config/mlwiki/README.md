# MLWiki (optional)

The agent's `mlwiki_find_models`, `mlwiki_related_models` and `mlwiki_find_categories` tools call an MLWiki MCP
server over streamable HTTP at `MLWIKI_URL` (for example `http://<host>:8765/mcp`).

The MLWiki server is **not part of this repo** and is not published with it. Without it the agent works: those three
tools return an error string and the model falls back to the knowledge base. Any MCP server that offers tools named
`find_models`, `related_models` and `find_categories` with the same arguments (see `agent/ops_tools.py`) can stand in.
