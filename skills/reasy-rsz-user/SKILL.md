---
name: reasy-rsz-user
description: Parse, inspect, mutate, and rebuild REasy RSZ files (.user/.pfb/.scn) with the repo's rsz_user_cli tool and the correct registry JSON.
---

# REasy RSZ User

Use this skill when the user wants to inspect, edit, or rebuild RE Engine RSZ resources in
the REasy repo, especially `.user` files.

This skill assumes the repo already contains `tools/rsz_user_cli.py`.

For concrete multi-step editing recipes, read
`references/mutation_workflows.md` after this file.
For enum and ID/name mapping lookups, also read
`references/enum_workflows.md`.

## Quick Start

1. Prefer running the bundled wrapper:

```bash
python skills/reasy-rsz-user/scripts/invoke_reasy_rsz_user.py summary path/to/file.user.2 --game re4
```

2. If the current working directory is not the REasy repo root, pass `--repo-root`
   to the wrapper, or set `REASY_REPO_ROOT`.

3. Choose a registry:
   - Prefer `--registry /abs/path/to/rszre4.json` when the user already knows it.
   - Otherwise use `--game re4|re2|re2rt|re3|re3rt|re4|re7|re7rt|re8|dmc5|sf6|mhwilds|mhr|pragmata|o2`.

## Command Workflow

Prefer these phases in order:

1. Discover the target instances and fields.
2. Apply the smallest CLI edit that fits.
3. Use `mutate` only when the CLI surface cannot express the change.

## Commands

- `summary`
  - Fast inspection output.
  - Add `--skip-data` when you only need outer tables, counts, and signatures.

- `dump`
  - Full JSON dump with parsed fields.
  - Requires a registry JSON.
  - Use this only after `summary`; large files can produce very large JSON.

- `roundtrip`
  - Parse and rebuild the file, then report whether the rebuilt bytes match the original.
  - This is the safest preflight check before any mutation.

- `find-instances`
  - Find all parsed instances whose type name exactly matches the target.
  - Use this before any edit command that needs an `instance_id`.

- `inspect-instance`
  - Dump one parsed instance with all fields.
  - Use this when `dump` is too large.

- `get-field`
  - Read a scalar or referenced field via a dot path from a starting instance.
  - Array indexes are supported.
  - Examples: `_DisplaySetting._Mode`, `_Settings[0]._RewardId`.

- `enum-lookup`
  - Resolve one enum value to its display entry from the repo enum JSON.
  - Example: `chainsaw.ItemID -> 112800000 -> Handgun Ammo`.

- `enum-search`
  - Search enum entries by case-insensitive name or value substring.
  - Use this when the user knows a partial item name but not the numeric ID.

- `field-enum`
  - Resolve a field's `orig_type`, current numeric value, and matching enum entry.
  - This is the fastest way to answer “what mapping table backs this field?”.

- `resolve-field-query`
  - Resolve natural-language user input to enum candidates for one field.
  - Use this before writing when the user says things like `绿色草药`, `green heart`,
    or some other non-canonical item name.

- `set-field-by-query`
  - Resolve natural-language user input to the best enum candidate and write it into one field.
  - The CLI only auto-writes when the top candidate is confident enough; otherwise it returns
    candidates and asks for a more specific query or an explicit `--force-top`.

- `set-field`
  - Set a scalar field and rebuild to a new file.
  - Array indexes are supported in the field path.
  - Use this for one controlled edit.

- `patch-fields`
  - Apply multiple scalar field changes in one rebuild.
  - Prefer this over repeated `set-field` calls when the user asks for several value edits.
  - Change format: `<instance>:<path>=<value>`.

- `append-clone-object-array`
  - Clone an existing object graph and insert its root reference into an `ObjectData[]` field.
  - Optional `--index` inserts before a specific array position.
  - After cloning, patch the new entry with repeated `--set path=value`.

- `append-new-object-array`
  - Create a new default object graph from the registry type and insert it into an `ObjectData[]` field.
  - Use this when the user wants a genuinely new entry rather than a clone of an existing one.
  - If the array element type is unambiguous, `--type-name` can be omitted.
  - After creation, patch the new entry with repeated `--set path=value`.

- `delete-array-element`
  - Delete one array element.
  - If the removed element owns an object graph and that graph is not referenced elsewhere,
    the CLI also deletes the owned instances and remaps references.
  - If external references exist, the CLI only removes the array reference and reports that fact.

- `mutate`
  - Apply a small Python patch script against the loaded `RszFile`, then rebuild.
  - Use this when the user wants an actual binary output after a scripted change.

## Mutation Contract

The mutation script may either:

- define `apply(rsz, helpers)`, or
- define `apply(rsz)`, or
- mutate `rsz` at module top level using injected globals `rsz` and `helpers`.

Useful helpers:

- `helpers["build_summary"]()`
- `helpers["export_instances"]()`
- `helpers["find_instances_by_type"]("app.SomeType")`
- `helpers["resolve_instance_type_name"](instance_id)`
- `helpers["resolve_field"](instance_id, "Field.Path")`
- `helpers["set_scalar_field"](instance_id, "Field.Path", "123")`
- `helpers["append_clone_to_object_array"](parent_instance_id, "_Settings", source_instance_id, element_index=None)`
- `helpers["insert_clone_to_object_array"](parent_instance_id, "_Settings", source_instance_id, element_index)`
- `helpers["append_new_object_to_array"](parent_instance_id, "_Settings", "app.SomeType", element_index=None)`
- `helpers["delete_array_element"](parent_instance_id, "_Settings", 0)`
- `helpers["to_jsonable"](obj)`

## Important Boundaries

- `RszFile.build()` needs a loaded `TypeRegistry`; without it, instance fields cannot be
  written back correctly.
- `.user`, `.pfb`, and `.scn` share the same `RszFile` core, but `.16`, `.18`, `.19`
  suffixes still matter because they choose different outer-header and userdata logic.
- `roundtrip` and `mutate` both use the CLI's alignment preflight. Keep that behavior;
  do not guess alignment manually unless you have direct evidence.
- Prefer the CLI commands over `mutate` when possible. `mutate` is the escape hatch for
  edits that are too specific for the public command surface.
- Do not duplicate enum JSON into the skill folder. The source of truth is the repo's
  `resources/data/enums/<game>_enums.json`, and the CLI query commands read that directly.
- When available, prefer the repo's multilingual lookup tables under `Assets/` as the name
  source for user-facing item, weapon, and status-effect queries. For RE4 this includes files
  such as `CH_ITEM_NAME_LOOKUP.json` and `CH_WEAPON_NAME_LOOKUP.json`.
- The skill may include small alias files for natural-language lookup, such as
  `skills/reasy-rsz-user/data/enum_aliases/re4.json`. These are supplemental aliases only,
  not the source of truth for enum values or localized names.
- `append-new-object-array` currently supports normal RSZ object graphs. If the target type
  needs newly-created embedded RSZ userdata, prefer clone-based workflows or `mutate`.
- The CLI is a thin wrapper over REasy internals. It is suitable for scripted inspection,
  round-trip rebuilds, scalar edits, batched scalar edits, and object-array add/remove
  workflows. It is not a general “edit arbitrary JSON then compile back” pipeline.
