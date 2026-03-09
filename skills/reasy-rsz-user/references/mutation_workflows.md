# Mutation Workflows

Use these patterns when the user asks for generic CRUD operations on `.user`, `.pfb`,
or `.scn` files.

## 1. Discover The Target

Prefer this sequence:

```bash
python skills/reasy-rsz-user/scripts/invoke_reasy_rsz_user.py summary path/to/file.user.2 --game re4
python skills/reasy-rsz-user/scripts/invoke_reasy_rsz_user.py find-instances path/to/file.user.2 --game re4 --type-name app.SomeType
python skills/reasy-rsz-user/scripts/invoke_reasy_rsz_user.py inspect-instance path/to/file.user.2 --game re4 --instance 123
```

Use `dump` only when the instance-level view is not enough.

If the target field is an item/enum-like ID, resolve its mapping table too:

```bash
python skills/reasy-rsz-user/scripts/invoke_reasy_rsz_user.py field-enum path/to/file.user.2 --game re4 --instance 53 --field _Settings[0]._RewardItemId
```

If the user does not know the canonical enum name, resolve the natural-language query first:

```bash
python skills/reasy-rsz-user/scripts/invoke_reasy_rsz_user.py resolve-field-query path/to/file.user.2 --game re4 --instance 53 --field _Settings[0]._RewardItemId --query 绿色草药
```

## 2. Read Or Patch Existing Values

Read a nested array-backed field:

```bash
python skills/reasy-rsz-user/scripts/invoke_reasy_rsz_user.py get-field path/to/file.user.2 --game re4 --instance 53 --field _Settings[0]._RewardId
```

Patch one value:

```bash
python skills/reasy-rsz-user/scripts/invoke_reasy_rsz_user.py set-field path/to/file.user.2 --game re4 --instance 53 --field _Settings[0]._RewardId --value 99 --output edited.user.2
```

Patch an enum-like field from natural language:

```bash
python skills/reasy-rsz-user/scripts/invoke_reasy_rsz_user.py set-field-by-query path/to/file.user.2 --game re4 --instance 53 --field _Settings[0]._RewardItemId --query green heart --output edited.user.2
```

Patch several values in one rebuild:

```bash
python skills/reasy-rsz-user/scripts/invoke_reasy_rsz_user.py patch-fields path/to/file.user.2 --game re4 --change 53:_Settings[0]._RewardId=99 --change 53:_Settings[0]._ItemCount=3 --output edited.user.2
```

## 3. Add A New Object Array Element

Clone an existing object graph when the new entry should inherit most fields:

```bash
python skills/reasy-rsz-user/scripts/invoke_reasy_rsz_user.py append-clone-object-array path/to/file.user.2 --game re4 --parent-instance 53 --array-field _Settings --source-instance 2 --set _RewardId=99 --output added.user.2
```

Create a new default object graph by type when the new entry should start from registry defaults:

```bash
python skills/reasy-rsz-user/scripts/invoke_reasy_rsz_user.py append-new-object-array path/to/file.user.2 --game re4 --parent-instance 53 --array-field _Settings --type-name app.SomeType --set _SomeField=1 --output added.user.2
```

Both commands accept `--index` to insert before a specific array position.

## 4. Delete An Array Element

```bash
python skills/reasy-rsz-user/scripts/invoke_reasy_rsz_user.py delete-array-element path/to/file.user.2 --game re4 --parent-instance 53 --array-field _Settings --index 0 --output removed.user.2
```

Read the JSON result:

- If `removed_reference_only` is `false`, the owned object graph was deleted.
- If `removed_reference_only` is `true`, the CLI detected external references and only
  removed the array reference.

## 5. Escape Hatch

Use `mutate` only when the public commands cannot express the change. The injected helpers
already cover the common operations:

- `resolve_field`
- `set_scalar_field`
- `append_clone_to_object_array`
- `insert_clone_to_object_array`
- `append_new_object_to_array`
- `delete_array_element`

## 6. Safety Checks

After any structural edit, prefer this validation sequence:

```bash
python skills/reasy-rsz-user/scripts/invoke_reasy_rsz_user.py summary edited.user.2 --game re4
python skills/reasy-rsz-user/scripts/invoke_reasy_rsz_user.py inspect-instance edited.user.2 --game re4 --instance <new-or-shifted-id>
```

When byte equality matters, also run `roundtrip`.
