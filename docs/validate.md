# Validate

Check a document against the schema of the specification version it names, and get advice on what the
specification recommends but does not require.

{% include-markdown "../README.md" start="## Validate\n" end="## Publish" %}

The examples below run in the folder that [Get started](get-started.md) leaves.

## Read the result

```python
import stacsdm4py as sdm

res = sdm.validate("catalog/cod/items/cod.json")
print(res.ok, res.achieved, res.checks)
#> True valid ['sdm-1.1.0', 'stac-core-1.1.0', 'projection-v2.0.0', 'raster-v1.1.0', 'file-v2.1.0']
print([(a.rule, a.pointer) for a in res.advice])
#> [('report', '/assets')]
```

`res.summary()` is the text shown in Get started, and `res.to_dict()` the same as JSON values.

## Stop on an error

Each error has a JSON Pointer to the place in the document, a message and the schema keyword that raised it.
`raise_for_errors()` turns an invalid result into a `ValueError`:

```python
import json

item = json.load(open("catalog/cod/items/cod.json"))
item["properties"]["sdm:response_type"] = "likelihood"
del item["properties"]["sdm:method"]
bad = sdm.validate(item)
for e in bad.errors:
  print(e.pointer, "|", e.rule, "|", e.message)
#> /properties/sdm:method | required | sdm:method is required
#> /properties/sdm:response_type | enum | 'likelihood' is not one of occurrence, range, suitability, probability, density, biomass, mixed, richness, uncertainty
try:
  bad.raise_for_errors()
except ValueError as e:
  print(str(e).split("; ")[0])
#> /properties/sdm:method: sdm:method is required
```

## A catalog folder

Given a folder or its root `catalog.json`, `validate()` follows the `child` and `item` links and checks every
document. Each issue names its document in `path`; what could not be judged is in `skipped`:

```python
tree = sdm.validate("catalog")
print(tree.ok, tree.documents, [(a.path, a.rule) for a in tree.advice])
#> True 3 [('cod/items/cod.json', 'report')]
print(tree.skipped)
#> ['catalog.json: stac-sdm: the document does not declare the SDM extension and has no sdm: field']
print(sdm.validate("catalog", level="conformant").achieved)
#> conformant
```

## A diagnostics bundle

A bundle is checked by its own schema, and by the rule the schema cannot express: within one curve every array is
as long as the first.

```python
bundle = json.load(open("catalog/cod/items/diagnostics.json"))
print(sdm.validate(bundle).ok)
#> True
bundle["response_curves"][0]["y"] = [0.9, 0.5]
print(sdm.validate_diagnostics(bundle).summary())
#> INVALID (invalid; 1 errors, 0 advice)
#>   error   /response_curves/0/y: length 2, expected 3 (as x)
```

## A document on the web

A URL is fetched and checked like a file. This one is an example of the specification:

```python
# needs: network
res = sdm.validate("https://raw.githubusercontent.com/oceanmetrics/stac-sdm/v1.1.0/examples/item-am-static.json")
print(res.ok, res.schemas)
#> True ['sdm-1.1.0']
```

Reference: [`stacsdm4py.validate`](api/validate.md). From a shell: [`stacsdm validate`](cli.md#stacsdm-validate).
