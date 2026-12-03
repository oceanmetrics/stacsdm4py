# Get started

[Install](index.md#install) the package with its extras, then follow one model output from a raster on disk to a
published catalog.

{% include-markdown "../README.md" start="## From a model output to a published catalog\n" end="### Tables instead of rasters" %}

## What the folder holds

The catalog that was written, and the copy that was published:

```python
from pathlib import Path

print(*sorted(str(p) for p in Path(".").rglob("*") if p.is_file() and p.parts[0] in ("catalog", "public_html")),
      sep="\n")
#> catalog/catalog.json
#> catalog/cod/collection.json
#> catalog/cod/items.parquet
#> catalog/cod/items/cod.json
#> catalog/cod/items/cod.tif
#> catalog/cod/items/diagnostics.json
#> catalog/cod/items/odmap.csv
#> public_html/sdm/catalog.json
#> public_html/sdm/cod/collection.json
#> public_html/sdm/cod/items.parquet
#> public_html/sdm/cod/items/cod.json
#> public_html/sdm/cod/items/cod.tif
#> public_html/sdm/cod/items/diagnostics.json
#> public_html/sdm/cod/items/odmap.csv
```

The examples of the other pages start from this folder: the raster `model_output.tif`, the catalog in `catalog/` and
its published copy in `public_html/`. The test suite runs them there (`tests/test_docs.py`).

## Where next

- More on each step: [Describe](describe.md), [Convert](convert.md), [Assemble](assemble.md),
  [Validate](validate.md), [Publish](publish.md), [Harvest](harvest.md).
- Say where the model looked and who reviewed its map: [Areas and expert reviews](areas-reviews.md).
- Finish the reporting protocol that was drafted: [ODMAP and RMMS](odmap-rmms.md).
- The same steps from a shell: [Command line](cli.md).
