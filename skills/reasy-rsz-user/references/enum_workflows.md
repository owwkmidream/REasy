# Enum Workflows

REasy field objects keep an `orig_type` string. This is the original logical type name from
the RSZ registry, even when the parsed runtime widget is a numeric class such as `S32Data`
or `U32Data`.

Example:

- `_RewardItemId` may parse as `S32Data`
- its `orig_type` may still be `chainsaw.ItemID`
- the GUI then uses `chainsaw.ItemID` to find display entries in
  `resources/data/enums/re4_enums.json`

## Source Of Truth

Do not copy enum JSON into the skill folder.

Always use the repo files under:

- `resources/data/enums/re4_enums.json`
- `resources/data/enums/re2_enums.json`
- and so on

## Commands

Look up one exact enum value:

```bash
python skills/reasy-rsz-user/scripts/invoke_reasy_rsz_user.py enum-lookup --game re4 --enum-type chainsaw.ItemID --value 112800000
```

Search by partial display name:

```bash
python skills/reasy-rsz-user/scripts/invoke_reasy_rsz_user.py enum-search --game re4 --enum-type chainsaw.ItemID --query herb
```

Ask a real field which enum table it uses:

```bash
python skills/reasy-rsz-user/scripts/invoke_reasy_rsz_user.py field-enum path/to/file.user.2 --game re4 --instance 51 --field _Settings[0]._RewardItemId
```

Resolve a natural-language user query to field-specific enum candidates:

```bash
python skills/reasy-rsz-user/scripts/invoke_reasy_rsz_user.py resolve-field-query path/to/file.user.2 --game re4 --instance 51 --field _Settings[0]._RewardItemId --query 绿色草药
```

Write through the same natural-language query:

```bash
python skills/reasy-rsz-user/scripts/invoke_reasy_rsz_user.py set-field-by-query path/to/file.user.2 --game re4 --instance 51 --field _Settings[0]._RewardItemId --query green heart --output edited.user.2
```

## Alias Layer

The repo enum JSON remains the source of truth. The skill only adds a lightweight alias layer
for user-facing names, slang, typos, and non-English queries.

When available, the skill also reads multilingual lookup tables from `Assets/`. For RE4 this
includes:

- `Assets/CH_ITEM_NAME_LOOKUP.json`
- `Assets/AO_ITEM_NAME_LOOKUP.json`
- `Assets/MC_ITEM_NAME_LOOKUP.json`
- `Assets/CH_WEAPON_NAME_LOOKUP.json`
- `Assets/AO_WEAPON_NAME_LOOKUP.json`
- `Assets/MC_WEAPON_NAME_LOOKUP.json`
- `Assets/STATUS_EFFECT_NAME_LOOKUP.json`

Current alias files live under:

- `skills/reasy-rsz-user/data/enum_aliases/<game>.json`

Example schema:

```json
{
  "chainsaw.ItemID": [
    {
      "value": 114400000,
      "aliases": ["绿色草药", "绿草", "green heart"]
    }
  ]
}
```

## When To Use Which

- Use `field-enum` first when the user points at a concrete file field.
- Use `enum-search` when the user knows a partial item name but not the ID.
- Use `enum-lookup` when the user already has the numeric value and wants the display label.
- Use `resolve-field-query` when the user gives a natural-language item description that may
  not match the canonical enum name exactly.
- Use `set-field-by-query` when you want the CLI to both resolve the natural-language query
  and write the resulting enum value in one step.
