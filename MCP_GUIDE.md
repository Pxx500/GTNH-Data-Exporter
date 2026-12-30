# MCP guide for agents

The [query workflow guide](python/src/gtnh_data/agent_guide.md) explains tool
selection, query examples and result limits. Connected clients can also read it
at `gtnh-data://guide/query-workflows`.

Omit `detail` for normal queries. Use `detail="extended"` when you need
additional supporting facts, or `detail="diagnostic"` to investigate captured
source and provenance. The default level is `"default"`.

See the [README](README.md#agent-interface) to launch the server and
[FORMAT.md](FORMAT.md) for the dataset contract. Resolve example IDs against
the connected snapshot before using them.

With `mcp --registry`, call `list_snapshots` first and include the selected
`snapshot_id` in every dataset query, including trace-job operations. Agents
can add imported indexes through `register_snapshot` without replacing other
captures or restarting the MCP. See the [registry setup](README.md#several-pack-versions-in-one-mcp).

Use `compare_snapshots` in registry mode to check an output or a specific path
against another capture. To discover paths in both snapshots and locate
changed steps, call `analyze_chain_impact` with `snapshot_id`,
`other_snapshot_id`, `start_id` and `target_id`. Supply resource and process
IDs from the first snapshot only. For empty traces,
inspect `diagnostics` and follow sample process IDs with `inspect_process_source`
to locate native classes, captured registration traces and NBT decisions.
