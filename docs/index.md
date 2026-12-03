# stacsdm4py

[Specification: stac-sdm](https://oceanmetrics.io/stac-sdm/){ .md-button .md-button--primary }
[R twin: stacsdm4r](https://oceanmetrics.io/stacsdm4r/){ .md-button }
[Repository](https://github.com/oceanmetrics/stacsdm4py){ .md-button }

{% include-markdown "../README.md" start="<!-- intro -->" end="## From a model output" %}

## Where next

[Get started](get-started.md) follows one model output from a raster on disk to a published catalog. After that,
one page per layer:

| Layer | Does | Page |
|---|---|---|
| describe | builds the `sdm:` block that says what a surface is | [Describe](describe.md) |
| convert | writes a COG, GeoParquet with PMTiles, or a keyed Parquet table | [Convert](convert.md) |
| assemble | builds Items, Collections and Catalogs around the files | [Assemble](assemble.md) |
| validate | checks a document or a catalog folder, and gives advice | [Validate](validate.md) |
| publish | copies a catalog to a folder, an object store, a STAC API or the hosted API | [Publish](publish.md) |
| harvest | reads a federation of catalogs into one ledger | [Harvest](harvest.md) |

Across the layers: [Areas and expert reviews](areas-reviews.md), [ODMAP and RMMS](odmap-rmms.md), the
[command line](cli.md) and the [API reference](api/index.md).
