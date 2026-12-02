# Conformance fixtures

Small documents with a known verdict, for any implementation that validates or writes the SDM extension
(the JSON Schemas here, and packages in other languages that bundle them). An implementation conforms when
it accepts every file in [valid/](valid) and rejects every file in [invalid/](invalid).

## Layout

- `valid/*.json`: documents that MUST validate.
- `invalid/*.json`: documents that MUST NOT validate. Each one is a valid document with one change, so it
  breaks exactly one rule.
- [manifest.json](manifest.json): the expected verdict for every file.

Files named `item-*`, `collection-*` and `asset-*` are STAC documents; `asset-*` files are Items whose
change is in an asset. Files named `diagnostics-*` are diagnostics bundles, not STAC documents.

## Manifest

`manifest.json` has `schemas`, a map from a schema key to its identifier (`id`) and its file in this
repository (`path`, relative to the repository root), and `fixtures`, a list with one entry per file:

| Key | Type | Description |
| --- | --- | --- |
| `path` | string | The file, relative to this folder. |
| `schema` | string | Key in `schemas` of the schema the verdict is about. |
| `valid` | boolean | The expected verdict. |
| `rule` | string | Short identifier of the rule the file exercises or breaks. |
| `description` | string | The rule in a sentence. |
| `error_pointer` | string | Invalid files only: JSON Pointer of the offending key. |
| `schema_valid` | boolean | Only where the verdict needs more than JSON Schema: what the schema alone says. |

Three schemas are in play:

- `sdm-1.1.0`: [json-schema/schema.json](../json-schema/schema.json), the current extension.
- `sdm-1.0.0`: [json-schema/v1.0.0/schema.json](../json-schema/v1.0.0/schema.json). A document that names
  the 1.0.0 identifier is validated against the 1.0.0 schema, which rejects the 1.1.0 additions.
- `diagnostics-1.1.0`: [json-schema/diagnostics.json](../json-schema/diagnostics.json), the diagnostics
  bundle.

An implementation that picks the schema from `stac_extensions` must not fall back to another version when
the identifier is unknown: `invalid/item-missing-identifier.json` names a version that was never released
(`v9.9.9`) and is invalid at `/stac_extensions`. The copy of the 1.0.0 schema served at
`https://oceanmetrics.io/stac-sdm/v1.0.0/schema.json` is a download location, not an identifier.

## Reading error_pointer

`error_pointer` is the JSON Pointer (RFC 6901) of the key that is wrong. For a key that is missing, it is
where the key would be. For a document that is wrong as a whole, it is the empty string.

Validators report locations differently, so treat the verdict as normative and the pointer as a check on
the reason:

- For a missing required key, an unknown key, or two keys that exclude each other, most validators report
  the parent object and name the key in the message. An error at the parent of `error_pointer` counts.
- The extension schema is a `oneOf` of an Item branch and a Collection branch. A validator that lists every
  error also lists those of the branch that does not apply (for an Item: missing top-level `sdm:` fields,
  `summaries`, `item_assets`). Ignore them; look for an error at `error_pointer`.
- The schemas use no `format` keyword, because validators differ on whether formats are asserted.

One rule is beyond JSON Schema: the arrays of one curve in a diagnostics bundle have equal length. Its
fixture, `invalid/diagnostics-unequal-lengths.json`, has `"schema_valid": true`: it passes the schema, and a
conforming reader still rejects it.

A hole inherited from the STAC extension template is not covered by fixtures: a Collection whose
`summaries`, `assets` or `item_assets` carry a valid SDM field is accepted even when its top-level `sdm:`
fields are incomplete or wrong, and only one Collection asset has to be valid. Invalid Collection fixtures
therefore have no `summaries`.

## Changing the fixtures

The files are generated. Edit the list in [scripts/build-conformance.js](../scripts/build-conformance.js),
then run:

```bash
npm run build-conformance
npm run check-conformance
```

`check-conformance` asserts every verdict with [Ajv](https://ajv.js.org) and is part of `npm test`. The
valid STAC fixtures are also validated as STAC documents by `npm run check-examples`.
