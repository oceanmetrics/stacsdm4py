# Assemble

Build the STAC documents around the files: an Item for each surface, a Collection for a set of them, a root Catalog
for a node. The structural fields are read from the files themselves (extent, projection, band statistics, table
columns, sizes and checksums), so the metadata cannot disagree with the data. Documents are plain dicts.

The examples run in the folder that [Get started](get-started.md) leaves, which holds the raster
`model_output.tif`.

## Items

`item_from_raster()` takes a COG and an `sdm:` block. Here two monthly surfaces of one model, each with its own
`sdm:month`, over one observation window:

```python
import stacsdm4py as sdm

items = []
for month in (1, 7):
  cog = sdm.to_cog("model_output.tif", f"node/cod-monthly/items/cod-{month:02d}.tif", web_mercator=False)
  block = sdm.describe("probability", "gam", "Example Marine Institute", "monthly", taxon="Gadus morhua",
                       climatological=True, month=month)
  items.append(sdm.item_from_raster(cog["cog"], block, collection="cod-monthly", unit="probability",
                                    start_datetime="2000-01-01T00:00:00Z", end_datetime="2019-12-31T00:00:00Z"))

item = items[0]
print(item["id"], item["bbox"], item["properties"]["sdm:month"])
#> cod-01 [-98.0, 17.98, -80.0, 31.0] 1
asset = item["assets"]["data"]
print(asset["href"], asset["proj:code"], asset["proj:shape"])
#> ./cod-01.tif EPSG:4326 [600, 800]
print(sorted(asset["raster:bands"][0]))
#> ['data_type', 'histogram', 'nodata', 'spatial_resolution', 'statistics', 'unit']
```

The Item id is the file name without its extension unless `id` is given, and the asset href is `./<file name>`:
the file sits beside the Item's JSON. `item_from_table()` does the same for a Parquet table
([Convert](convert.md#a-table-keyed-to-cells-or-places) shows one), and `add_diagnostic()` adds a figure or a
diagnostics bundle to an Item ([Get started](get-started.md)).

## A Collection

`collection()` computes the extent and the `sdm:` summaries from its Items:

```python
coll = sdm.collection("cod-monthly", "Atlantic cod, monthly probability of occurrence", items,
                      license="CC-BY-4.0", title="Cod by month")
print(coll["extent"]["temporal"]["interval"])
#> [['2000-01-01T00:00:00Z', '2019-12-31T00:00:00Z']]
print(coll["summaries"])
#> {'sdm:response_type': ['probability'], 'sdm:method': ['gam'], 'sdm:source_authority': ['Example Marine Institute'], 'sdm:temporal_interval': ['monthly'], 'sdm:month': [1, 7]}
```

## A catalog on disk

`write_catalog()` writes the root catalog and each Collection in a folder named by its id, with relative links, so
the tree can be moved or copied anywhere. It adds `file:size` and `file:checksum` to the assets it finds beside
the Items.

```python
from pathlib import Path

sdm.write_catalog(sdm.catalog("example-node", "An example SDM node"), "node", {"cod-monthly": (coll, items)})
print(*sorted(str(p) for p in Path("node").rglob("*") if p.is_file()), sep="\n")
#> node/catalog.json
#> node/cod-monthly/collection.json
#> node/cod-monthly/items.parquet
#> node/cod-monthly/items/cod-01.json
#> node/cod-monthly/items/cod-01.tif
#> node/cod-monthly/items/cod-07.json
#> node/cod-monthly/items/cod-07.tif
```

`write_collection(coll, items, "node/cod-monthly")` writes one Collection alone.

## The item index

`items.parquet` holds every Item of the Collection in one file, registered in `collection.json` as the asset
`items` with role `collection-mirror`. A harvester reads that one file and not one per Item.
`write_catalog()` writes it; `write_item_index()` writes it again after an Item changed, and `read_item_index()`
gives the Items back:

```python
back = sdm.read_item_index("node/cod-monthly/items.parquet")
print([(i["id"], i["properties"]["sdm:month"]) for i in back])
#> [('cod-01', 1), ('cod-07', 7)]
print(sdm.validate("node").ok)
#> True
```

Reference: [`stacsdm4py.assemble`](api/assemble.md), [`stacsdm4py.diagnostics`](api/diagnostics.md).
