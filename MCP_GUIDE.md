# MCP guide for agents

The [query workflow guide](python/src/gtnh_data/agent_guide.md) explains tool
selection, query examples and result limits. Connected clients can also read it
at `gtnh-data://guide/query-workflows`.

Tools accept `detail="summary"`, `"standard"` or `"diagnostic"`. Summary is
the default. Use diagnostic when you need captured source or provenance details.

See the [README](README.md#agent-interface) to launch the server and
[FORMAT.md](FORMAT.md) for the dataset contract. Resolve example IDs against
the connected snapshot before using them.

With `mcp --registry`, call `list_snapshots` first and include the selected
`snapshot_id` in every dataset query, including trace-job operations. Agents
can add imported indexes through `register_snapshot` without replacing other
captures or restarting the MCP. See the [registry setup](README.md#several-pack-versions-in-one-mcp).
