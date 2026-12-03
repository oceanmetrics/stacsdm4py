# Publish

Send a catalog folder to where others read it.

{% include-markdown "../README.md" start="## Publish\n" end="## Harvest" %}

## Look before writing

`dry_run=True` does everything except write. The example runs in the folder that [Get started](get-started.md)
leaves, which holds the catalog in `catalog/`:

```python
import stacsdm4py as sdm

plan = sdm.publish("catalog", "site/sdm", base_url="https://example.org/sdm", dry_run=True)
print(plan["kind"], plan["files"], plan["rewritten"], plan["indexes"], plan["root"])
#> folder 7 3 1 https://example.org/sdm/catalog.json
```

## What `base_url` changes

Without `base_url` the tree is copied as it is, with relative links, and works wherever it is served. With
`base_url` every link and asset href is made absolute, each document gets a `self` link, and the item index is
written again so that the Items inside it hold the same hrefs:

```python
import json

sdm.publish("catalog", "site/sdm", base_url="https://example.org/sdm")
item = json.load(open("site/sdm/cod/items/cod.json"))
print(item["assets"]["data"]["href"])
#> https://example.org/sdm/cod/items/cod.tif
print([(link["rel"], link["href"]) for link in item["links"] if link["rel"] in ("self", "collection")])
#> [('collection', 'https://example.org/sdm/cod/collection.json'), ('self', 'https://example.org/sdm/cod/items/cod.json')]
print(sdm.read_item_index("site/sdm/cod/items.parquet")[0]["assets"]["data"]["href"])
#> https://example.org/sdm/cod/items/cod.tif
```

A tree that holds an invalid document is not published (`ValueError` names the documents), unless
`validate_first=False`.

Reference: [`stacsdm4py.publish`](api/publish.md). From a shell: [`stacsdm publish`](cli.md#stacsdm-publish).
