# GTNH query workflows for agents

Use the connected snapshot to answer a specific question. Start with a small
lookup, select exact identities, then choose the analysis that proves what the
user asked. Dataset operations are shared with the GUI and CLI. Tool schemas
are the authority for current arguments and bounds.

Read this guide once through the MCP resource
`gtnh-data://guide/query-workflows`. Successful tools put their data once in
`structuredContent`. The text content is a short receipt, not another result.

All MCP tools accept `detail="default"`, `"extended"` or `"diagnostic"`.
Omit `detail` for normal queries. Recipe inspection retains identities, inputs,
outputs and conditions. The trace view controls which records are included. Use extended
when you need additional material and acquisition evidence. Use diagnostic to
investigate captured source and provenance details where available. It does not
invent missing evidence.
Metadata may use response-local references, and repeated diagnostic rows may
appear as column tables. Detail changes MCP presentation only. Dataset, HTTP
and CLI results are unaffected.

MCP responses may omit captured recipe condition defaults `enabled=true`,
`fake=false` and `hidden=false`. `presentation.condition_defaults` lists the
omitted values and the process IDs they apply to within this response. Only
explicitly captured values shared by all occurrences of a recipe are listed.
Opposite values, nulls and numeric values remain explicit. Other missing fields
remain unknown. Apply the listed values to reconstruct the captured conditions,
including at diagnostic detail.

For example, search with `find_resources(q="iron dust", limit=5)`, then inspect
a selected ID:

```json
{"name":"get_resource","arguments":{"id":"SELECTED_ID","detail":"diagnostic"}}
```

In registry mode, include `snapshot_id` in both calls.

## Choose a snapshot

With `mcp --database`, all queries use the configured capture.

With `mcp --registry`, first call `list_snapshots`. Select a capture by its
name, pack information and date, then retain its exact `snapshot_id`. Include
that ID in every dataset query and trace-job operation. There is no shared
active selection. Item IDs, recipe IDs, profiles and jobs belong to one
snapshot. Resolve names again when changing snapshots.

For example, a registry lookup has this shape:

```text
find_resources(snapshot_id="ID_FROM_LIST_SNAPSHOTS", q="iron dust", limit=5)
```

The JSON examples below show single-snapshot calls. In registry mode, add
`snapshot_id` to their `arguments` objects.

To add a capture, import it with the CLI, then call
`register_snapshot(database_path="ABSOLUTE_PATH_TO_INDEX",
name="PACK_VERSION_AND_VARIANT")`. The path must exist on the server computer.
The registry stores its own index copy and any compatible prepared flow index.
Allow time and disk space for the copy. Existing snapshot IDs cannot be
replaced. Re-registering the same snapshot reuses its entry. Profiles remain
separate and are not copied. New registrations are visible without restarting
registry servers.

Before material search, check `flow_index_status` and use `rebuild_flow_index`
if needed. Trace jobs belong to the MCP process that started them and do not
survive its restart.

## Choose the operation

| Question | Tools | What the result establishes |
|---|---|---|
| Which capture is connected, and what is covered? | `status` | Snapshot identity, manifest, counts and named capture coverage. A large count is not pack-wide completeness |
| Which item or fluid does the user mean? | `find_resources`, then `get_resource` if needed | Separate registry, metadata and typed-NBT identities, with acquisition hints. Names and unification preferences do not merge identities |
| Which recipes make or use this resource? | `find_processes`, then `get_process` for selected IDs | Captured declarations, AND input slots, OR choices, outputs and conditions. Diagnostic detail adds captured provenance. Input lookup reports unresolved matching |
| What does a group accept? | `get_group` | Captured group membership. Exact matching still depends on the choice's mode, wildcard metadata and NBT sensitivity |
| How can the item enter the system? | `inspect_acquisition`, `find_sources`, `get_source`, `find_environments` | Bounded structural evidence and configured sources, including generator links and dimension context. Missing evidence is not absolute unobtainability |
| Can A contribute to B through known recipes? | `trace_processes` | Ordered dependency paths with recipe summaries, warnings and limits. A path does not supply all its side inputs or prove quantities |
| Which input accepts this item and which output continues the path? | `get_processes` | Ordered declarations with optional zero-based slot, choice and output indices for each transition |
| Can I inspect results while material search is running? | `start_trace_search`, `get_trace_search`, `pause_trace_search`, `continue_trace_search`, `close_trace_search` | A process-local continuation of the same frontier, with validated candidate snapshots and explicit lifecycle |
| Is material-flow search prepared for this snapshot? | `flow_index_status`, optionally `rebuild_flow_index` | Read derived-index readiness or explicitly rebuild its sidecar offline. Preparation changes search data, not captured recipe facts |
| What returns a chosen main-path byproduct? | `plan_recycling` | Bounded C-to-D alternatives, exact net recovery and external inputs, tied to a chosen main path |
| Can several selected recycling paths run together? | `plan_material_roles` | Joint accounting for explicit secondary paths and run counts, sharing the main surplus and one ordered startup witness |
| What are all required external inputs for a target? | `plan_to_bases` | Whole-recipe balanced plans under an explicit saved base-resource profile, with net imports and separate startup requirements |
| Is a regenerative network cheaper than this recipe? | `audit_energy` | Exact verified bounded network witnesses that net-consume the primary feed, compared at equal target quantity using nominal recipe EU |
| Does a resource-return loop gain or lose anything? | `find_loops`, optionally `inspect_chemistry` | Bounded loop witnesses, returned-resource ratios and separate source-backed chemical accounting. Gain is not automatically free or autonomous |
| Which catalog or recipe-cost differences merit inspection? | `analyze_statistics`, then `get_process` | Scoped descriptive distributions and comparable captured-predicate cost spreads. Findings are candidates, not confirmed bugs |
| How should the search boundary change? | `list_boundary_profiles`, `get_boundary_profile`, `get_scope_catalog`, `find_resource_groups` | Read existing user assumptions and available exclusion identifiers |
| Should those assumptions be persisted? | `save_boundary_profile`, `delete_boundary_profile` | These two tools mutate user sidecars. Use them only when a profile change is intended, with the observed revision |

There is no exposed generic SQL tool or separate `plan_network` MCP tool.
Use `plan_to_bases` or `audit_energy` for balanced network analysis. Do not
build another client-side solver by stitching trace spines together.

## Inspect a chain before changing a recipe

1. Use `find_resources(q="iron dust", include_acquisition=false)` to resolve IDs
   without computing acquisition hints. Omit the flag for source investigations.
2. Call `trace_processes` with the exact endpoints. Check `route`, `paths`,
   `truncated` and `limit_reasons`. Choose one path from this snapshot.
3. Pass its two arrays to `get_processes(ids=path.process_ids, path_resource_ids=path.resource_ids)`.
   For each `items[i].transition.matching_inputs` entry, inspect
   `items[i].item.inputs[slot_index].choices[choice_index].match` for group,
   wildcard and NBT semantics. Read the corresponding output indices and chances.
   A match may be a presence requirement. `potential_flow` requires a possible
   consumption and a possible output. Unknown chances remain possible. Check
   unresolved predicates, other inputs, conditions and projection issues before
   drawing conclusions about actual execution. Use `detail="diagnostic"` on
   this call for captured provenance.

Use 1 to 50 distinct process IDs per call. Split a longer path or a repeated
process into consecutive batches and repeat the boundary resource between them.
An empty path has no recipe to inspect. Omit `path_resource_ids` to inspect
unrelated recipes together. Every ID must exist in the selected snapshot.

## Find the native code behind a process

Call `inspect_process_source(id=...)` on a process from a path, lookup or
failed search. Use `search_terms` to locate candidate code in the matching
mod revision. Check the role in `artifact`. A registry host can contain
another mod's recipes. A display handler explains an NEI view. Neither
identifies where the recipe was registered. `verified_manifest` identifies a
captured JAR entry and digest, without inspecting local source or JAR files.
When present, `registration.traces` may describe recipe copies. Preserve their
scope. If registration was not captured, do not infer a file or line number.

For dynamic crafting, inspect `output_decision.native_output_evidence` and
`declared_outputs`. Top-level tag keys describe the template. Use
`get_resource` for full typed values. An unresolved template can differ from
the result of running the recipe.

## Investigate an empty trace

Read `route`, `limit_reasons` and `diagnostics` together. A bounded search
can miss a route. Correct request conflicts in `blockers` first. Otherwise
inspect `start_inputs` and `target_outputs` for up to three examples each.
Use `has_more` and follow up with `find_processes`. A local tier exclusion
or unresolved output describes that sample alone. Literal references under
`unresolved_start_reference_samples` do not establish ingredient matches.
These checks do not prove which intermediate step is missing.

## Compare recipe changes between registered snapshots

In registry mode, take both IDs from `list_snapshots`. Use `compare_snapshots`
with `snapshot_id` as the original capture and `other_snapshot_id` as the
comparison capture. Supply all resource and process IDs from the original.

- Pass `output_id` alone to compare captured producers. Check
  `only_here_count`, `only_there_count` and the corresponding sample IDs.
  An edited recipe can appear on both sides. Inspect each ID in its own snapshot.
- Alternatively pass one trace path as `process_ids` and `path_resource_ids`.
  Split paths longer than 20 processes at a shared boundary resource.
  `declaration_found` means the same declaration still accepts this step.
  `other_transitions` lists candidates for that pair, including possible
  changes in quantities, conditions or eligibility. They need not be edits of
  the original. Check `get_processes` before relying on any candidate.

The comparison preserves typed NBT, group membership and duplicate counts.
Ordered choices and opaque condition values compare literally. Differences
can reflect exporter or coverage changes. A missing exact identity, a producer
limit or a missing transition cannot establish that the pack has no alternative
route. Run a fresh trace in the second snapshot to find other paths.

## Check the impact of a mod update on a chain

Use registry tool `analyze_chain_impact` with `snapshot_id`, `other_snapshot_id`,
`start_id` and `target_id`. Resolve the endpoints in the first capture only.
Material search requires a prepared index in both captures. Use `path_selection`
to select material, diverse or shortest paths explicitly.

1. Read `forward` for paths selected in the first snapshot and `reverse` for
   paths selected in the other snapshot. Both follow the original direction
   from start to target. Each step is checked against the opposite catalog,
   independently of which paths that search selected.
2. Check `route_status`, `limit_reasons`, `path_counts` and `omitted_findings`.
   An absent endpoint prevents the second search. `incomplete` indicates a
   comparison limit. `missing_transition` means an identity or a direct step
   was absent. Longer routes may still exist.
3. Use `findings` for the process IDs and source search terms. An alternative
   in the same family with the fewest differing fields is a lead. Ties are
   ambiguous. Compare `input_slots`, `output_changes`, machine settings and
   `condition_keys` before attributing an edit. A null `other_resource_id` in
   a slot sample means the opposite catalog lacks that exact identity.
4. Treat `same_captured_options` as agreement on the recorded resources,
   quantities, roles and consumption chances for that slot. It does not prove
   equivalent native predicates for arbitrary stacks. An
   `uninterpreted_native_text_only` condition difference may vary across runs.
   The manifest identifies a class or host version, not the cause of the change.

## Inspect a material search while it runs

Use `start_trace_search` for a material query whose results may improve during
further exploration. It takes the usual trace settings, defaults to
`path_selection="material"`, and accepts `time_budget_seconds` from 0.05 to 60
(default 60) and integer `budget_multiplier` from 1 to 10 (default 1).
Other selectors remain available through the synchronous `trace_processes`.
An unavailable prepared index is an explicit failure, not an automatic rebuild.

Start with exact IDs resolved in this snapshot:

```json
{"name":"start_trace_search","arguments":{"start_id":"RESOLVED_START_ID","target_id":"RESOLVED_TARGET_ID","view":"concise","max_paths":8,"time_budget_seconds":1,"budget_multiplier":1}}
```

Retain the returned `job_id` and call `get_trace_search`. The envelope has a
monotonic `revision`, lifecycle `status`, `phase`, active `elapsed_seconds`,
`progress` counters and a `result_revision`. A newly rendered `result` is the
trace result in the requested view. Select `compact` for recipes and cofeeds.
Pass the last accepted `revision` as `after_revision` to omit an unchanged
result. Keep the previous board when `result` is absent. Avoid tight polling.
Progress is measured work, not a completion percentage.

`running` means the worker is searching or rendering. `paused` retains its
frontier. `continue_trace_search` gives that same paused job another active
time budget. `pause_trace_search` requests a pause at the next cooperative
checkpoint and retains candidates. Its acknowledgement may still be running.
Poll until paused before continuing. A paused empty result is not a completed
negative search. `first_result_seconds`, when present, measures job creation
to the first rendered nonempty result, including initialization and rendering.
Active elapsed time excludes the intervals spent paused.

`finished` means exhaustion or a terminal search/path/depth guard. Inspect the
result's `limit_reasons`. More time cannot continue a finished job. A new job
can use different bounds or a larger budget multiplier. The multiplier scales
the process, admission and expansion-work guards, not maximum depth or returned
path/process limits. A gain from more work is not an algorithmic speedup.
Time budgets are cooperative and may overrun a single SQL operation or sort.

`search_process_limit` stops admission of new recipe identities. A material
job can still use known recipes and prepared continuations within its remaining
work and admission limits. That reason alone does not mean a running or paused
job is finished. Read the job lifecycle and cumulative counters together.

Close unused jobs with `close_trace_search`. Closing releases retained state,
so a closed job cannot continue. Wait for a running job to close before starting
its replacement. Only one job runs per Dataset, at most four are retained, and
idle jobs expire after 15 minutes. Handle `failed` and its `error` explicitly.

Job IDs belong to this Dataset process and snapshot. HTTP and stdio MCP use
the same implementation but have separate processes and job handles. Restarting
the server loses jobs. No captured dataset or recipe is changed by these tools.
All results remain conditional dependency witnesses, not complete stock plans
or proof of material yield, chemical provenance or machine execution.

## Prefer a material route when the question is about a construction chain

Use `path_selection="material"` to prioritize continuity suggested by native
material facts. This mode helps investigate the material contribution to a
target, such as iron through steel into a casing. It does not prove that all
other ingredients are supplied, conserve chemical accounting by itself, or
optimize yield or energy. Select `view="compact"` for the detailed search
evidence in this section. Inspect `path_details`, target input branches and
the full recipes. Material mode selects one representative spine per target
ingredient branch. It does not enumerate every upstream variant. Byproduct
transitions remain valid alternatives. The GUI defaults to this policy. Agent,
CLI and HTTP calls retain `diverse` as the default, so request `material`
explicitly when that is the intended question.

Material search prioritizes distinct target requirements and uses native material
facts as evidence. Inspect `search.requirement_classes`,
`search.material_evidence` and `search.recovery_preference` for coverage and
scoring. These preferences do not prove material transfer, purity or yield.

Material mode prefers Electric Blast Furnace over primitive blast furnaces
when eligible within shared ingredient branches.
Tier filters and recipe requirements still apply. Inspect
`search.machine_preference` for the policy. This preference is not an energy
comparison.

Inspect `path_details[].material_detours` in material traces for short windows
with no net change in captured materials. `zero_net` covers every supported
concrete input case compatible with the selected dependency spine.
`conditional_zero_net` is an example only: some
accepted choices have nonzero balances. Read its concrete selections and
required starting stock before drawing a conclusion. Startup stock describes
one selection even when every checked balance is zero. A mix/separate window
may return Tin that was already required as an external input, rather than
provide Tin from the selected Iron start.

Read `material_detour_analysis` for bounds, unknown cases and added analysis
visits. No annotation does not mean no detour. The evidence is descriptive and
does not reorder or filter paths. It does not prove atom provenance, machine
execution or that removing the window preserves all conditions. Starting
stock includes presence requirements. Don't subtract the presence map to
infer consumed stock. Use the existing selected-path accounting workflow
when you need a specific concrete scenario.

Among equal minimum-hop candidates, material search uses the accumulated
material score before resource IDs. Two opaque declarations with the same
resource kind and prefix provide only uncertain evidence of a change in
composition. Neither hint changes which recipes match.

Material search checks sequences of two or more recipes up to the requested
depth. It skips a sequence when every supported, certain case returns at least as much of the entering resource as it consumes,
even if other ingredients produce a new output. The final recipe must declare
that return. Unknown or incomplete accounting keeps the path eligible, as does an
explicitly required resource inside the window. Inspect
`search.material_contribution` for the results. This policy does not prove
material provenance or machine feasibility and does not affect shortest lookup.

`path_selection="diverse"` spreads routes across target ingredient branches.
`path_selection="shortest"` prefers fewer steps. Neither means lower EU or
better ore utilization. Choose the policy explicitly when comparing results.

Material search needs a prepared index. Check `flow_index_status` and use
`rebuild_flow_index` if it is missing or incompatible. New imports prepare it
automatically. Reload the MCP process after upgrading before rebuilding.

Material presentation may reorder retained Cutter and Space Mining paths.
Inspect `path_ordering` for the policy and permutation. Ordering does not
change discovery, remove recipe inputs or establish the best route.

Families beginning with `nei:` record crafting displays. Inspect
`conditions.native_inputs`, `display_result` and `display_other_stacks`
for alternatives or auxiliary stacks. A view can be a generated example.
Do not count views as distinct machine recipes or add their outputs to a
balance. A zero view count leaves native registry coverage unknown. Check
`status(detail="extended")` and `coverage.details.native_source` for separately
captured native-source observations, including measured counts and their limits.
An empty view alone does not establish whether native declarations exist.

Some captured catalogs are informational declarations. For example,
`forestry:squeezer` retains static native ingredients and products with unresolved
stateful matching. Inspect these with `find_processes` using the family or output,
then `get_process`. A null `executable` does not supply a supported quantity
ledger or trace transition. Generated filled-container executions are outside
that static catalog. Do not turn unknown machine timing or energy into zero.
Read the snapshot's coverage before assuming a catalog is present. New code
does not add records to an existing immutable capture. A newer dump requires
its own import and explicit selection.

For `botania:runic_altar`, native mana is a total cost, not EU/t. Full material
requirements include an extra Livingrock and retained literal Botania runes.
Read unresolved native inputs and subclass reasons before using a declaration.
Mana delivery, wand interaction and cooldown are separate runtime requirements.
An unknown voltage tier is not evidence that the recipe requires no energy.

`forestry:carpenter` and `botania:petal_apothecary`, when present in the selected
capture, are declaration-only catalogs. Their interpreted inputs are empty.
Use `input_mode="declared"` with an exact resource ID to inspect references in
`conditions.native_inputs`, then read the complete process. Carpenter's
`native_pattern` preserves the full grid. Phantom stock and container callbacks
prevent a fixed inventory debit. Petal catalog ingredients exclude the seed
trigger and water refill transaction. Runes are consumed in Petal recipes.
Do not convert either declaration into an executable chain or ledger, substitute
a generic seed group, or assume a bucket of water per craft.

For `forestry:still`, output lookup can return numeric native per-unit templates
with unknown chance. Read `native_output_semantics` and the conditions before
using that number. It is not a guaranteed batch yield. Buffered input, cycles,
machine modifiers and partial product-tank acceptance remain unresolved.
Declared ingredient lookup and raw inspection are supported when captured,
while null executable status prevents ordinary operation accounting.

Search can stop before all paths or target branches are found. Inspect
`limit_reasons`, `search.partial_expansion` and `search.reference_candidate`
when assessing completeness. A retained reference path is not proof of an
optimal route.

Voltage bounds restrict captured recipe voltage requirements. Verified static
GT shaped crafting-grid declarations can report tier status `not_applicable`
with a null tier. They need no machine voltage and pass those bounds. This is
an explicit native marker checked against its declaration context. Null EU by
itself does not imply that status, free energy or resolved tool returns. Other
unknown tiers continue to follow `unknown_tier_policy`.

## Compare recipe machine variants

Trace `recipe_groups` describe equivalent declared material transformations
among returned recipes. `process_ids` retain every native variant, while
`auxiliary_input_indices` identifies variant-specific tool and presence slots.
Some native crafting-tool declarations still have unresolved consumption or
wear. Grouping does not make those requirements free or establish equivalent
execution costs. Read the original processes for machine conditions and costs.

`path_groups` refer to indices of complete original `paths` with the same
material route. Use them to avoid repeating machine alternatives in a summary.
For accounting or recycling, select one original whole path. Do not combine
step variants into a path absent from those witnesses. The groups cover retained
results, not all machine alternatives in the snapshot. Existing search limits
still count native witnesses and recipes.

## Keep tools and parts out of ordinary dependency spines

Request `terminal_artifact_policy="direct_targets_only"` when tools and parts
should be direct targets rather than bridges to ordinary products. Recognized
families are Tinkers ToolCore tools and ammunition, IToolPart implementations
including TGregworks parts, and GT MetaGeneratedTool descendants including
turbine metatools, plus GGFab single-use tools identified by their native
registry and tool metadata. GGFab molds use separate metadata and aren't
classified as tools. Ordinary component rotors, casts, shapes and armor
receive no extra rule.

A recognized tool or part can feed another recognized tool or part. It cannot
feed an ordinary or unclassified output on the selected spine. This keeps
material → part → tool routes available. Full recipe cofeeds remain visible,
and direct recipe lookup stays available. Request `"allow"` for unrestricted
dependency investigation. Recycling explicitly uses that unrestricted policy.
Loop and energy audits retain their original accounting.

An incompatible tool/part start and ordinary or unclassified target is rejected
before graph discovery. This follows the same edge rule and does not establish
general unobtainability. Inspect `search.terminal_artifacts.endpoint_compatibility`
and `endpoint_checks`. Endpoint classification is charged separately from
actual recipe-edge checks. Choose `"allow"` to investigate that resource's
recycling or other unrestricted dependencies.

Recognition uses captured `item_type` class/interface ancestry. Missing or
failed item evidence is unknown, not a negative classification. Inspect the
returned recognition diagnostics before claiming the categories were fully
recognized. Older captures may lack these facts. The default policy is `"allow"`.

## Interpret resource origin separately from planning boundaries

A producer in the dump is evidence of a recipe, not proof that its entire
input chain is obtainable. A world source describes origin even if recycling
recipes also exist. Keep generated ore blocks separate from actual mining
drops and rule candidates. Conditions and dimension definitions matter.

Initial-processing classifications are bounded heuristics with evidence,
not a claim that every downstream product is a basic resource. Renewable
status cannot be inferred merely from a cycle. A suggested basic resource
does not change a profile. The profile's selected basics remain explicit
external-feed assumptions, regardless of origin evidence.

## Keep calls small and preserve identity

Call `status` when the snapshot or coverage is unknown, then retain its
`snapshot_id`. Search names with `find_resources(q=..., kind=..., limit=8)`.
Search is tolerant of word order, prefixes and modest typos. Inspect registry,
metadata and NBT before choosing an ID. Use extended detail when you need acquisition evidence. Equally named
items can have different producers. A captured unification anchor is a useful
preference, not proof that every gameplay operation replaces its aliases.

Use `find_processes` with an input or output ID and a small limit. Both filters
together mean both must match. Follow selected records with `get_process`.
Default `input_mode="matched"` uses captured known input predicates. Its
unresolved count describes the requested family/output scope and does not mean
those unknown processes accept the requested input.

Use `input_mode="declared"` when looking for a literal captured ingredient
reference, including native recipes with unresolved matching. This mode requires
`input_id`. It checks exact resource IDs in ordinary input choices and the
documented `conditions.native_inputs` declaration slots. It does not expand
groups, wildcard metadata, NBT variants or names, so it can return fewer rows
than matched mode for those predicates. Raw process items remain unchanged.
Read `input_lookup.matching_evaluated: false` as declaration evidence. Matching
counters are absent in this mode and must not be inferred as complete. Never
use a reference alone as proof of native acceptance or a supported chain step.

```json
{"name":"find_processes","arguments":{"input_id":"r5090","input_mode":"declared","limit":5}}
```

Use `get_group` only when the matching group matters, since some groups are
large. For sources, follow `parameters.generated_source_id` directly with
`get_source`, rather than enumerating the source catalog.

New captures may retain `native_source_refs` in diagnostic `get_resource` records. Catalog
anchors identify an exact registered stack and its native enum symbol. Machine
references identify a registered template whose resolver ignores NBT. These
are source facts for investigating opaque components, not inferred functional
roles, atom contribution, available stock or configured machine capability.
Check capture coverage before interpreting missing references. The active
immutable snapshot may predate this collector. Do not invent references from
the resource's display name or copy IDs between captures.

Page results retain honest `total`, `offset` and `limit`. Ask for later pages
only when the question needs them. There is no server-side `fields` projection
parameter. Keep a compact working summary and retain IDs for detail calls.
Do not repeat the full manifest, every discovered resource, all group members
or the whole statistics payload in a final answer.

Trace `max_processes` limits unique recipes included in the returned combined
graph. It does not set the internal process-search cap. Read `search.limit`,
`search.work_limit`, `search.truncated` and `limit_reasons` for search bounds.
`search_process_limit` is different from `path_process_limit`. Raising the
included-recipe limit does not raise the server search limits.

MCP traces default to `view="overview"` for synchronous and progressive calls.
It keeps path order, resource names, process summaries, limit reasons and
capture counts. Null unresolved counts mean unmeasured. Material path summaries
flag secondary output positions and crafting tool category membership. These
hints do not establish yield or tool handling. Even diagnostic detail cannot
recover fields excluded by the view.

Select `view="compact"` to inspect the graph. It omits expanded matching
variants while retaining selected recipes and their inputs and outputs. Read
`presentation.omitted_counts` and `grouped_match_refs` before interpreting
boundaries. A matching group is not a set of extra required inputs.

Use `view="full"` when expanded OR, wildcard or NBT-insensitive candidates
matter. Use `view="concise"` for a smaller route presentation. The trace view
controls matching candidates separately from `detail`. Neither changes search
or removes uncertainty. Dataset, HTTP and CLI traces default to `full`.
Fetch selected resources with `get_resource` at the detail level needed for the
question.

## Executable request examples

Each JSON block is a `tools/call` params object. The MCP client supplies the
JSON-RPC envelope. **All `r...` and `p...` IDs below are examples bound only to
snapshot `779ea030-ae9c-40ea-8854-99a176f7cc42`.** Resolve names first in any other
snapshot. Profile IDs are user configuration, not captured recipe IDs.

### Resolve names, then inspect

```json
{"name":"find_resources","arguments":{"q":"iron dust","kind":"item","limit":8,"include_acquisition":false}}
```

```json
{"name":"find_processes","arguments":{"output_id":"r5090","limit":5}}
```

For a source question, start with `inspect_acquisition` for the selected item.
An Amber example in the named snapshot has a small-ore source. Its top-level
candidate list does not declare fixed yields or independent drop chances:

```json
{"name":"find_sources","arguments":{"resource_id":"r10572","limit":2}}
```

Follow the returned source ID and generator parent. Inspect `environment_ids`
and the matching environment record. `dimension_id: null` remains unresolved,
even when the environment has a familiar name.

For underground fluids, inspect the linked environment's
`properties.dimension_blacklist` when present. It preserves GT's native numeric
exclusions with their source API and capture status. Keep empty arrays,
unresolved null and absent capture distinct. The list does not resolve a named
provider rule to actual dimensions or prove a current deposit. Acquisition
inspection includes the full linked environment properties. A conditional
source remains evidence of a native definition, with inventory availability
unproved.

### Discover dependency routes

```json
{"name":"trace_processes","arguments":{"start_id":"r5090","target_id":"r41034","max_paths":2,"max_processes":80,"max_depth":12,"max_extra_steps":6,"path_selection":"diverse"}}
```

This asks how GT Iron Dust can contribute to the Volcanus Controller. It does
not mean Iron Dust alone crafts it. Inspect the returned `paths`, `route` and
`limit_reasons`. Request `view="compact"` for `branch_coverage`, `leaves`
and all inputs of included recipes.
Branch coverage describes target ingredient dependency spines, not alternative
complete crafting plans. `shortest` means fewest dependency steps, not minimum
materials or EU. `required_resource_ids` and `excluded_resource_ids` constrain
actual path resources. Presence tools and coproducts are not path steps.

Use `excluded_group_ids` to avoid a captured group without listing its aliases.
Discover exact group IDs through `find_resource_groups` with a small name query.
Each group is resolved to its literal captured members once in Dataset. Results
report `group_exclusions` with the group ID, name, kind and member count, without
dumping every excluded identity. It applies to every path-selection policy.

```json
{"name":"trace_processes","arguments":{"start_id":"r4010","target_id":"r24189","path_selection":"material","view":"compact","max_paths":4,"excluded_group_ids":["ore:nuggetIron"]}}
```

In the named canonical snapshot, this group has five members, including an
Iron Oreberry. The separate `unified:r12261` group has three. They are not
interchangeable, and neither means all Nuggets across materials. This exclusion
does not expand a wildcard or NBT-insensitive recipe predicate to other members.
It constrains resources on the path, including endpoints if selected. Full
recipe cofeeds, OR alternatives and outputs remain present even if some belong
to an excluded group. Use planning scope for a whole-network exclusion instead.
Unknown groups or malformed ID arrays are errors, not ignored filters.

### Analyze a selected byproduct

This snapshot's `p46285` chemical bath consumes Water and Sodium Dust and
produces Hydrogen plus Sodium Hydroxide Dust. A chosen one-step main path can
ask whether its hydroxide returns consumed sodium:

```json
{"name":"plan_recycling","arguments":{"main_path":{"resource_ids":["r31497","r32727"],"process_ids":["p46285"]},"byproduct_id":"r7416","return_id":"r7406","main_runs":1,"max_paths":2,"max_depth":6,"yield_mode":"guaranteed","selections":{"p46285":{"0":{"choice_index":0,"resource_id":"r7406"}}}}}
```

For another main path, reuse an emitted trace path and inspect its records
first. `selections` use canonical input-array slot indexes as string keys and
zero-based choice indexes. They do not use `native_slot` indexes. A selected
resource must satisfy the declared predicate. Keep every additional AND input,
presence requirement and coproduct. Read `recovery`, `external_inputs`,
`ledger` and `combined_startup`. Returned percentages measure net returned D
against D consumed by the main plan. They are not overall factory efficiency.

### Account several selected material roles together

Use `plan_recycling` to discover alternatives for one byproduct. Once concrete
paths are selected, use `plan_material_roles` to account up to eight secondary
roles together. Each role starts at a net surplus of the main path and returns
a resource consumed by that main path. Several roles can share the same surplus.
Do not add independently calculated recovery percentages or grant every role a
separate copy of the main byproduct supply.

```json
{"name":"plan_material_roles","arguments":{"main_path":{"resource_ids":["A","B"],"process_ids":["MAIN_RECIPE"]},"main_runs":1,"secondary_roles":[{"role_id":"recover-d","path":{"resource_ids":["C","D"],"process_ids":["RECOVERY_D"]},"runs":2},{"role_id":"recover-e","path":{"resource_ids":["C","E"],"process_ids":["RECOVERY_E"]},"runs":1}],"yield_mode":"guaranteed"}}
```

These are schematic placeholders, not snapshot IDs. Resolve real resources and
reuse complete emitted paths. `main_runs` and each role's required `runs` mean
executions of that phase's first recipe. Quantities accept positive integers or
`{numerator, denominator}`. Supply concrete `selections` separately for the main
phase and each role when native OR inputs need resolution. Reusing a native PID
in two roles does not force both occurrences to choose the same OR input.

For example, a main recipe `A + 4D + 2E → B + 4C`, two runs of
`C + X → D` and one run of `2C + Y → E` have joint net inputs
`A + 2D + E + 2X + Y` and output B. The main-first schedule still needs
4D and 2E before recycling can return anything. Three runs of the first role
would consume five C across the roles and exceed the four C available.

Read `feed_shortfalls`, `ledger`, `external_inputs`, `returns`, `startup` and
`integer_batch_scale`. A shortage makes the selected plan unsupported. It is
not silently filled by an external byproduct import. `start_stock` applies to
the whole integer batch, with all phases scaled together. Omitted stock leaves
feasibility unknown, while an empty object explicitly declares no stock.
Expected mode remains a scenario and does not certify startup availability.

This operation accounts fixed selected quantities in main-then-declared-role
order. It does not discover combinations, optimize quantities, find a minimum
startup schedule or certify machine execution. Tier filters apply to nominal
recipe voltage. Captured heat, special values and amperage do not establish
that a particular installed machine can execute the plan.

### Expand a target from explicit basics

Read existing profiles first. If the user intends to save Steel Ingots and a
programmed circuit as external boundaries, the following creates a new profile
in the named snapshot. `expected_revision: 0` prevents overwriting an existing
profile. For an update or deletion, pass the revision returned by the getter.

```json
{"name":"save_boundary_profile","arguments":{"profile_id":"example-lv-steel","name":"LV casing from steel ingots","base_resource_ids":["r11342","r32557"],"scope":{"excluded_namespaces":["TConstruct","TGregworks"]},"expected_revision":0}}
```

```json
{"name":"plan_to_bases","arguments":{"target_id":"r37874","profile_id":"example-lv-steel","target_amount":1,"objective":"recipe_runs","max_solutions":2,"max_variants":128,"timeout_seconds":10,"yield_mode":"guaranteed"}}
```

Here the target is the LV Machine Casing. `recipe_runs` minimizes normalized
recipe executions within searched candidates, not raw-material consumption.
Compare each solution's `net_imports`. A target already tagged as base returns
`boundary` and `base_requirements` with no invented recipe. Otherwise inspect
`base_boundary.unresolved_startup`, presence and integer-batch startup before
calling the plan fully grounded. A base tag permits an external feed. It does
not prove inventory, a mineable deposit or dimensional access.

### Audit nominal energy

```json
{"name":"audit_energy","arguments":{"primary_feed_id":"r31497","target_id":"r32727","benchmark_process_id":"p60127","target_amount":2000,"allowed_feed_ids":["r31497"],"max_solutions":2,"max_variants":128,"max_columns":128,"max_rows":512,"timeout_seconds":10,"yield_mode":"guaranteed"}}
```

This compares Water-to-Hydrogen networks with a selected electrolyzer recipe.
Inspect the benchmark record first. This benchmark consumes an Empty Cell and
produces an Oxygen Cell, so its `cofeeds` and `coproducts` remain relevant.
There is no implicit container credit. GT nominal EU is captured EU/t times
ticks. **Captured GT EU/t already includes amperage. Do not multiply again.**
Unknown, nonpositive or non-EU energy cannot certify a cheap conversion.

An accepted network must net-consume `primary_feed_id`. With omitted
`allowed_feed_ids`, only that primary feed is allowed. A profile contributes
scope, not its base list as implicit cofeeds. Other consumed resources must
regenerate in the steady-state ledger or be explicitly allowed feeds. A
regenerating reagent can still require startup stock. Savings are relative to
equal net target quantity and nominal recipe energy, without proving machine
efficiency, overclock behavior or a global optimum.
If the cheapest plan skips the primary feed, the solver checks whether
strict net consumption is possible with the same recipes. Treat the cost
of a resulting witness as a feasible cost, not a proven minimum.

Some GT recipe maps expose display projections of custom machine logic. Eye of
Harmony is one verified example. Its raw zero EU/t and one-item display outputs
do not establish an ULV recipe or free production. New captures retain exact
native base quantities and requirements under `conditions.special_items`, with
execution and voltage explicitly unresolved. Those base declarations do not
include all runtime yield conditions. Accounting and discovery reject the exact
typed projection in older supported snapshots too. Inspect its raw process for
research, but do not present it as a solvable production step.

CropsNH Crop Breeder entries illustrate mutations. Do not treat their
fertilizer amount, seed NBT, catalyst use or displayed output chance as
fixed. In CropsNH 2.0.143 an LV breeder has a 40% success chance even when
the example shows a certain output. Use `get_process` to inspect the
declaration. Both guaranteed and expected accounting exclude this model.

Space Mining is another custom model. Its captured amounts and weights are
output-pool declarations. They are not a supported per-operation yield model.
Accounting and accounting discovery reject the exact typed native declaration
in both yield modes, while possible-output lookup and dependency traces remain
available. Its nominal voltage can remain known. Do not multiply a stack by its
captured weight to claim ore per mining operation, or infer material conversion
from consumed drill parts into ores.

`get_process` can return `projection_issue` beside the unchanged `item`. Read
its shared `reason` before using the process for accounting. The issue does not
mean the machine cannot run. It means this application cannot account for that
native operation model. Missing annotation does not certify executability.

New captures can also include informational Space Pumping catalog processes
under `gtnhintergalactic:space_pumping`. Their native fluid amounts describe one
selected line, one parallel and batch size one. Read the planet/gas selectors
in `conditions.native_metadata.space_pumping` as native selectors, not dimension
IDs. Environment mapping and runtime machine requirements remain unresolved.
These records have `executable: null`, so lookup does not make them eligible
production-network steps or assumed inventory sources. Use actual captured
fluid identities rather than a roster copied from another pack version.

### Audit loops and candidate anomalies

```json
{"name":"find_loops","arguments":{"start_id":"r5090","kind":"lossy","chemical_kind":"any","yield_mode":"guaranteed","max_depth":4,"max_processes":100,"max_paths":3,"max_states":1000}}
```

`kind` classifies the returned starting resource. `chemical_kind` separately
filters native chemical accounting. A gain can consume external reagents.
`autonomous` concerns material closure with startup conditions, not self-powered
machines. Unknown material facts stay unsupported. Formula display text alone
does not establish composition, purity or chemical conservation.

Material-path `path_details` can include `input_category_hints`. A
`crafting_tool` hint reports the selected resource's category membership.
The `native_ore_dictionary_matching_membership` basis uses captured
`resource.ore_dictionary_membership` from `OreDictionary.getOreIDs`. Native
matching uses item and metadata, includes registered wildcards, and ignores
NBT and count. The `exact_captured_ore_dictionary_membership` basis reports
literal registered-variant membership. It remains supported for existing
immutable snapshots whose native membership field is absent. This preserves
their captured evidence without treating it as a native matching result.
A valid captured empty field produces no category hint. Failed or malformed
native evidence also produces no positive hint and does not substitute
literal membership. Inspect the resource field's status and diagnostic.
Hint absence is not negative evidence, including failed or uncaptured states.
Neither basis establishes actual tool use, unchanged stock, wear, source-atom
contribution or every OR alternative's category. The selected input retains
its `consume` role. Inspect the full recipe and copied `native_accounting`
conditions for unresolved tool damage and container returns. These are output
explanations, not search filters or penalties. Literal group exclusions and
the full selected recipe witnesses retain their existing semantics.

The native quantity profile explicitly supports GT `5.09.54.221`,
`5.09.54.223`, `5.09.54.225` and `5.09.54.256`, with the same `.221` interpretation profile. Read the actual
snapshot and resource accounting status. A supported runtime version alone
does not resolve persisted unknown facts, GT++ declarations, fluid-phase
ambiguity or unsupported quantity bases. Use `inspect_chemistry` for the
shared accounting decision rather than parsing display formulas yourself.

```json
{"name":"analyze_statistics","arguments":{"scope":{"excluded_namespaces":["TConstruct","TGregworks"]},"max_findings":5,"max_signature_buckets":50000,"timeout_seconds":15}}
```

Begin with a scoped overview and a few findings. A small `max_records` can stop
before recipes are scanned because resources and groups are scanned first.
Read `overview_complete` separately from comparison completeness. `max_findings`
limits findings, not distribution rows. Save large statistics results through
the existing CLI to a local file and project the relevant overview, family/tier
rows and finding IDs before presenting them to an agent. Cost spreads
compare identical captured predicates and conditions after batch normalization.
They do not prove that concrete alternatives are obtainable or semantically
equivalent in execution. Keep finding kind, ratio, process IDs and bounds, then
inspect only relevant original records. Statistics has no per-family request
filter beyond `scope.excluded_family_ids`. Filter returned distribution rows
locally rather than inventing an unsupported argument.

## Interpret quantities and incomplete results

- Exact quantities are integers or `{numerator, denominator}` rationals. Items
  use counts and Forge fluids use captured volume units. Keep typed NBT and
  metadata distinct. Do not compare names as identity or convert exact values
  through binary floats when doing accounting
- Every AND slot is required. OR slots choose one valid concrete alternative.
  Presence includes nonconsumed circuits and tools. It is a stock requirement,
  not a material-flow edge or zero-cost permission to start a cycle
- `guaranteed` debits possible consumption and credits certain captured outputs.
  `expected` gives a labeled average scenario. Expected outputs are not guaranteed
  inventory or startup stock. Unknown quantities or chances are not replaced
  with certainty
- `start_stock: null` or omission means no stock declaration. `start_stock: {}`
  declares empty stock. `startup.feasible` can be null for undeclared stock,
  expected yields or fractional runs. Read `start_stock_declared` and
  `final_stock_semantics`. Without declared stock, `final_stock` is batch net
  change and may be negative. It is not an observed remaining inventory
- Normalized fractional executions describe scaling. Inspect
  `integer_batch_scale`, scaled target quantity and startup for native batches.
  The ordered stock witness is conservative, not a minimum scheduling-stock
  solution. Material feasibility does not certify machine conditions, research,
  permissions, temperature, tier capacity or runtime execution
- Trace `found` means at least one complete known dependency path. `not_found`
  describes only exhausted supported search within its scope. `incomplete`
  can mean a bound stopped discovery. `same_resource` is an identity case, not
  a production loop
- Network `complete` means verified witnesses were returned. It does not imply
  complete candidate coverage or global optimization. Check
  `coverage_complete`, solver `exclusions`, `discovery.coverage_complete`,
  discovery exclusions and limits, solver
  `search.complete` and `search.limit_reasons`. `incomplete` without solutions
  must not become an impossibility claim. `unsupported` requires inspecting the
  reasons rather than silently substituting another identity or predicate

For a small question, start with two paths or solutions and current defaults.
If a relevant limit is hit, increase that bound deliberately. Network defaults
are depth 8, 200 processes, 128 variants, 512 resources, 128 solver columns,
512 rows and a 10-second solver timeout. Raising only solver columns cannot
recover recipes omitted by discovery. Increasing everything at once wastes
work and can still leave coverage partial.

## Scope and acquisition limits

Profiles are snapshot-bound sidecars. They never remove canonical records.
The GUI calls a boundary profile a **basic input set**. Both mean declared
permitted external feeds, not inventory or source proof. MCP retains the
`*_boundary_profile` tool names and explicit profile IDs.
Pass `scope` or `profile_id` where supported, not both. Scope arrays contain
`excluded_resource_ids`, `excluded_group_ids`, literal `excluded_namespaces`
and exact `excluded_family_ids`. Use `get_scope_catalog` and
`find_resource_groups` to discover these identifiers instead of inventing
taxonomy or mod ownership. Unqualified fluid names have no inferred namespace.

Resource search, acquisition inspection, network analysis and statistics use
these profile scopes. Trace, recycling and loop tools retain their own
material/tier filters. `find_processes` supports its explicit `family` filter,
not a profile. Do not assume a scoped autocomplete implicitly scopes another
tool. Network scope excludes a whole producer with an excluded coproduct.
Statistics scopes resource/group membership, recipe families and captured
outputs while retaining raw input predicates. This is not concrete matcher
coverage. GT tier filters are nominal recipe-voltage classes, not machine
capability proofs. Unknown tiers follow the explicit policy when a tier filter
is active. RF and crafting are not guessed into GT voltage classes.

Source records describe configured possibility, not surveyed chunks. Read
conditions, status, environment links, native parameters and provenance.
Generated ore blocks tagged `generated_ore_block_not_mining_drop` do not seed
inventory. Normal mining outputs preserve their harvest assumptions. Small-ore
`mined_item_rule_candidate` outputs require the joint weighted/exclusive rule,
not independent fixed yields. These candidates do not automatically ground a
recipe cycle. Acquisition hints and bounded grounding cannot prove absolute
unobtainability when capture or discovery is incomplete.

Use [FORMAT.md](../../../FORMAT.md) for the detailed record contract when
working in the repository. The server and this guide operate offline. They do
not run Minecraft, search current wiki recipes or repair missing native facts.
