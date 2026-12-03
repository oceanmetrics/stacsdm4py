# stacsdm4py

Documentation: <https://oceanmetrics.io/stacsdm4py/> (guides for each layer, the command line, the API reference).

<!-- intro -->
Species distribution models as [STAC](https://stacspec.org), with the
[`stac-sdm`](https://oceanmetrics.io/stac-sdm/) extension (`sdm:`): describe a model output, convert it to a
cloud-optimized file, assemble Items, Collections and Catalogs, validate them, publish them, and harvest a federation
of such catalogs into one ledger.

> **Experimental.** This package is at 0.2.0 and still changing: function names, arguments and outputs may change
> from one version to the next without a deprecation period. It is not on PyPI; install it from GitHub (below).

The R twin is [`stacsdm4r`](https://oceanmetrics.io/stacsdm4r/); both follow the same specification (bundled here:
1.0.0 and the released 1.1.0) and are tested against its conformance fixtures.

## Install

```bash
uv add "stacsdm4py[all] @ git+https://github.com/oceanmetrics/stacsdm4py"
# or: pip install "stacsdm4py[all] @ git+https://github.com/oceanmetrics/stacsdm4py"
```

The core install needs only `pystac`, `jsonschema` and `httpx`: enough to describe, validate, publish to the hosted
API and use the pystac extension. The heavier libraries are extras, imported when a function needs them; a missing
one is reported with the extra to install.

| Extra | Brings | For |
|---|---|---|
| `convert` | rasterio, rio-cogeo, pyarrow, geopandas, shapely | `to_cog`, `polygons_to_geoparquet`, `keyed_table`, `item_from_*` |
| `publish` | obstore | `publish` to `s3://`, `r2://`, `gs://` |
| `harvest` | pyarrow | `harvest`, `write_item_index` |
| `rashid` | rashid-core[data] >= 0.5.1 (Python >= 3.11) | level `conformant` judged by Portolan's validator |
| `all` | convert, publish, harvest | |

Two programs are used when present and named in the error when absent: GDAL's `gdalwarp` (the EPSG:3857 copy of a
COG) and `tippecanoe` (PMTiles).

## From a model output to a published catalog

Every block below is run by the test suite (`tests/test_readme.py`), in order, in an empty folder. The first only
makes a raster to stand for a model's prediction:

```python
import numpy as np, rasterio
from rasterio.transform import from_origin

values = np.random.default_rng(1).random((600, 800)).astype("float32")
with rasterio.open("model_output.tif", "w", driver="GTiff", height=600, width=800, count=1, dtype="float32",
                   crs="EPSG:4326", transform=from_origin(-98, 31, 0.0225, 0.0217), nodata=-9999) as ds:
  ds.write(values, 1)
```

Describe, convert, assemble, validate:

```python
import stacsdm4py as sdm

# 1. describe: the sdm: block, checked against the bundled schema as it is built
block = sdm.describe(
  "probability", "gam", "Example Marine Institute",
  taxon=sdm.taxon("Gadus morhua", "Atlantic cod", worms=126436),
  predictors=[sdm.predictor("depth", unit="m", temporal="static"), "sst"],
  evaluation=sdm.evaluation([sdm.metric("auc", 0.88, "cv")]),
  value_unit="probability", value_range=[0, 1])

# 2. convert: a COG (web_mercator=True also writes the EPSG:3857 copy a web map draws; it needs gdalwarp)
cog = sdm.to_cog("model_output.tif", "catalog/cod/items/cod.tif", web_mercator=False)
print(sdm.is_cog(cog["cog"]), cog["overviews"])
#> True [[400, 300], [200, 150]]

# 3. assemble: an Item, its Collection, a root Catalog; the tree is written with relative links,
#    file sizes and checksums, and a one-file item index (items.parquet) for harvesters
item = sdm.item_from_raster(cog["cog"], block, id="cod", datetime="2019-01-01T00:00:00Z", unit="probability")
coll = sdm.collection("cod", "Atlantic cod, probability of occurrence", [item], license="CC-BY-4.0", title="Cod")
sdm.write_catalog(sdm.catalog("example-node", "An example SDM node"), "catalog", {"cod": (coll, [item])})

# 4. validate: the Item alone, then the whole tree with its files
print(sdm.validate(item).summary())
#> ok (valid; 0 errors, 2 advice)
#>   advice  /assets: no asset with role diagnostic: response curves, variable importance and an evaluation curve are recommended (as figures, or as one diagnostics bundle)
#>   advice  /assets: no ODMAP or RMMS record: attach one as an asset with role report and sdm:report_standard (stacsdm4py.odmap_draft prefills an ODMAP protocol from this Item)
print(sdm.validate("catalog", level="conformant").achieved)
#> conformant
```

A value the specification does not have is refused where it is given, with the field named:

```python
try:
  sdm.describe("probability", "gam", "Example Marine Institute", temporal_interval="weekly")
except sdm.DescribeError as e:
  print(e)
#> /sdm:temporal_interval: 'weekly' is not one of static, annual, seasonal, monthly (the specification has no finer interval than monthly: weekly and daily surfaces cannot be declared)
```

Diagnostics and a reporting protocol answer the two pieces of advice above. The bundle is one JSON file of response
curves, variable importance and evaluation; the ODMAP draft is prefilled from the Item through the specification's
crosswalk and is the author's to finish:

```python
bundle = sdm.diagnostics_bundle(
  "catalog/cod/items/diagnostics.json",
  response_curves={"depth": ([0, 100, 200], [0.9, 0.5, 0.1]), "sst": ([2, 8, 14], [0.2, 0.8, 0.3])},
  variable_importance={"depth": 0.62, "sst": 0.38}, importance_metric="permutation",
  evaluation={"metrics": [{"name": "auc", "value": 0.88, "partition": "cv"}]})
sdm.add_diagnostic(item, "catalog/cod/items/diagnostics.json", "bundle")

sdm.odmap_write(sdm.odmap_draft(item, objective="mapping"), "catalog/cod/items/odmap.csv")
print(sdm.odmap_check("catalog/cod/items/odmap.csv").summary().splitlines()[0])
#> ODMAP (Mapping and interpolation): 23 of 53 required elements filled (43%), 5 optional
```

Publish: here to a folder, with every href rewritten to the URL the folder is served under.

```python
sdm.write_catalog(sdm.catalog("example-node", "An example SDM node"), "catalog", {"cod": (coll, [item])})
out = sdm.publish("catalog", "public_html/sdm", base_url="https://example.org/sdm")
print(out["files"], "files,", out["rewritten"], "documents rewritten, root", out["root"])
#> 7 files, 3 documents rewritten, root https://example.org/sdm/catalog.json
```

### Tables instead of rasters

Values keyed to cells or places whose geometry lives elsewhere (H3, S2, a gazetteer, a fixed grid) are plain Parquet
plus `sdm:spatial_key`; polygons are GeoParquet (`polygons_to_geoparquet`) with PMTiles for display
(`polygons_to_pmtiles`).

```python
import pandas as pd

table = sdm.keyed_table(pd.DataFrame({"cell": ["85283473fffffff", "85283447fffffff"], "density": [0.4, 1.2],
                                      "lo": [0.1, 0.8], "hi": [0.9, 1.9]}),
                        key="cell", scheme="h3", dst="tables/density.parquet", value_column=[
                          "density",
                          {"column": "lo", "uncertainty_type": "ci_lower", "uncertainty_level": 0.95},
                          {"column": "hi", "uncertainty_type": "ci_upper", "uncertainty_level": 0.95}])
print(table["sdm:spatial_key"])
#> {'column': 'cell', 'scheme': 'h3', 'resolution': 5}
whale = sdm.item_from_table(table["path"], sdm.describe("density", "density_surface_model", "Example Agency",
                                                        taxon="Balaenoptera musculus", value_unit="animals_km2"),
                            spatial_key=table["sdm:spatial_key"], value_column=table["value_columns"],
                            bbox=[-123, 37, -121, 38], datetime="2019-07-01T00:00:00Z")
print(sdm.validate(whale).ok)
#> True
for key, asset in whale["assets"].items():
  print(key, asset["roles"], asset["sdm:value_column"], asset.get("sdm:uncertainty_level"), asset.get("sdm:of"))
#> data ['data'] density None None
#> data_lo ['uncertainty'] lo 0.95 data
#> data_hi ['uncertainty'] hi 0.95 data
```

`value_column` names the one column that holds an asset's value (`sdm:value_column`); one name is enough for a table
with one. A table that also holds the uncertainty is listed once per column, as the specification asks: the same
`href`, an asset each. `validate()` advises when a table asset has no `sdm:value_column`, when a `ci_lower`, `ci_upper`
or `quantile` asset has no `sdm:uncertainty_level`, and when a level is given for a type it does not apply to.

### Areas and expert reviews

`sdm:areas` says where a model was allowed to look and to predict: the area its background points were drawn from
(role `background`) and the area its surface is kept in (role `mask`), named by gazetteer identifiers where there are
any, else by an asset with role `area` or an `href`. `sdm:reviews` records that someone who knows the taxon looked at
the map: who, when, 1 to 5 stars, a comment, and the version reviewed.

```python
import datetime

block = sdm.describe(
  "probability", "gam", "Example Marine Institute", taxon="Gadus morhua",
  areas=sdm.area(["background", "mask"], title="Marine realms that hold at least one record",
                 scheme="marine_realms", gazetteer="https://example.org/places",
                 ids=["marine_realms:3", "marine_realms:11"]),
  reviews=[sdm.review(sdm.reviewer("Josiah Carberry", id="https://orcid.org/0000-0002-1825-0097",
                                   affiliation="Example Marine Institute"),
                      datetime.date(2026, 11, 20), rating=4, comment="Core range is right.", version="7")])
print(block["sdm:areas"][0]["roles"], block["sdm:reviews"][0]["date"], block["sdm:reviews"][0]["rating"])
#> ['background', 'mask'] 2026-11-20 4

# later, on the Item built above: one more review (a reviewer known by a URL the publisher issues), one more area
sdm.add_review(item, sdm.review("https://example.org/reviewers/r-0042", "2026-12-01", rating=5))
sdm.add_area(item, sdm.area("mask", scheme="iucn_range", asset="range"))
print([a.message for a in sdm.validate(item).advice if a.rule.startswith("area")])
#> ["'range' is not an asset key of this document"]
item["assets"]["range"] = {"href": "https://example.org/sdm/range.parquet", "roles": ["area"],
                           "type": "application/vnd.apache.parquet"}
print(sdm.validate(item).ok, [a.rule for a in sdm.validate(item).advice if a.rule.startswith("area")])
#> True []
```

A STAC record is public, so a review holds no contact detail. The specification's schema rejects an `@` in a
reviewer's `name`, `id` and `affiliation`, and `review()` refuses it where it is given:

```python
try:
  sdm.review("j.carberry@example.org", rating=4)
except ValueError as e:
  print(e)
#> reviewer name holds an @: a STAC record is public, so a review holds no email address, telephone number or other contact detail: name the reviewer by an ORCID iD (https://orcid.org/0000-0002-1825-0097), an OceanExpert profile URL (https://oceanexpert.org/expert/12345) or a URL the publisher issues, and keep the contact details out of the public record
```

`review()` writes its `date` as `YYYY-MM-DD` (from a `datetime.date`, a `datetime` or text; today by default) and
takes `rating` as a whole number from 1 to 5. `validate()` advises when an area gives no geometry a client can fetch
(neither `gazetteer` with `ids`, nor `asset`, nor `href`) and when its `asset` is not an asset of the document.

## Validate

`validate(obj_or_path, level="valid")` takes a dict, a pystac object, JSON text, a path, a URL, or a catalog folder,
and returns a result with `ok`, `errors` (each a JSON Pointer and a message), `advice`, `checks` (what was run) and
`skipped` (what was not, and why: nothing is skipped silently).

- The schema is chosen from `stac_extensions`: 1.1.0 (`https://oceanmetrics.io/stac-sdm/v1.1.0/schema.json`) or
  1.0.0 (`https://marinesensitivity.github.io/stac-sdm/v1.0.0/schema.json`). A document is judged by the version it
  names, and never by another: a stac-sdm identifier of a version that was not released, or `sdm:` fields with no
  identifier at all, is an error at `/stac_extensions`.

```python
res = sdm.validate({"type": "Feature", "stac_version": "1.1.0", "id": "x", "geometry": None,
                    "stac_extensions": ["https://marinesensitivity.github.io/stac-sdm/v1.0.0/schema.json"],
                    "properties": {"datetime": "2019-01-01T00:00:00Z", "sdm:response_type": "probability",
                                   "sdm:method": "gam", "sdm:source_authority": "Example Marine Institute",
                                   "sdm:temporal_interval": "annual"},
                    "links": [], "assets": {}})
print(res.ok, [(e.pointer, e.message) for e in res.errors])
#> False [('/properties/sdm:temporal_interval', "'annual' is not one of static, monthly, seasonal")]
```

- STAC core and the other declared extensions are checked with the schemas pystac bundles (STAC 1.1.0); a schema
  that is not bundled is listed in `skipped` unless `network=True` lets it be fetched.
- `level="conformant"` also checks the files: each asset is reachable, its host answers range requests, a COG is a
  valid COG, a Parquet footer reads and holds the declared columns and spatial key, `file:size` and `file:checksum`
  match. For a catalog folder these checks go to [rashid](https://pypi.org/project/rashid/) when it is installed
  (its rule ids, pointers and fix hints are kept), else to the native set.
- Advice is never an error: predictors, evaluation on held-out data, diagnostics, uncertainty pairing, the geometry
  of an area, a reporting protocol, checksums.
- An email address in a review is an error, and its message does not repeat the address: the messages of invalid
  records end up in a harvester's public status file.
- The test suite asserts every verdict of the specification's `conformance/manifest.json` (86 fixtures), including
  the JSON Pointer of each failure.

## Publish

`publish(src_dir, target)` takes the folder `write_catalog` (or `write_collection`) wrote.

| Target | What happens |
|---|---|
| a folder, `file:///...` | the tree is copied; with `base_url` every href is made absolute, `self` links are added and the item index is written again |
| `s3://`, `r2://`, `gs://`, `az://` | the same, into an object store through obstore (credentials from the environment) |
| the URL of a STAC API | Collections and Items are created or updated through the transaction extension (httpx) |
| `"hosted"` | the Ocean Metrics publish API stores each Item and its files and answers with public links |

The hosted API needs a token, from the argument or the environment variable `STACSDM_TOKEN`; it is sent in the
`Authorization` header and is never printed, logged or written to disk. Before anything is uploaded the client
checks what the API would refuse: names (lower-case slugs, not `v<digits>` alone), media types (COG, Parquet, PMTiles,
PNG, SVG, PDF, JSON, CSV; an asset with an `https://` href stays where it is and costs nothing), the per-item limit and
the quota (asset files plus the Item JSON), and raises `QuotaExceeded` or `HostedError` with the numbers. A file
that several assets share (one table, an asset per value column) is sent and counted once. The check is an estimate:
the API stores a larger Item than the one sent (absolute hrefs, sizes, checksums), so 2048 bytes are allowed for each,
and a re-publish is counted in full although the API first releases what it replaces. The API's figures are the ones
that hold: `bytes` of the result is what it says it stored, and `quota_check=False` (`--no-quota-check`) leaves the
answer to it. A `collection` part over 256 KiB, the most the API reads, is not sent, and `notes` says so. The API
takes one publish or delete per account at a time: while it answers 409 `publish_in_progress` the client waits (its
`Retry-After`, doubled each time) and sends the Item again, `tries=3` times in all, then raises `HostedError`.

```python
# not run: needs an account
out = sdm.publish("catalog/cod", "hosted")            # token from $STACSDM_TOKEN
print(out["items"][0]["links"]["atlas"])
sdm.request_review("cod", "cod", note="ready")         # ask for the reviewed collection
sdm.ping_harvester("example-node")                     # a registered node asks to be read now
```

## Harvest

"Index, do not move": nodes keep their files; a registry lists their root catalogs; `harvest` reads them with
conditional requests and writes a ledger of the valid Items.

```python
# not run: reads the network
res = sdm.harvest("nodes.json", "federation", max_items_per_collection=25)
print(res["nodes"]["atlas"]["counts"])     # {'valid': ..., 'conformant': 0, 'invalid': ..., 'not_sdm': ...}
```

`nodes.json` is `[{"id", "title", "url", "kind": "static" | "api", "contact", "added"}]`. Under `federation/ledger/`:
`items.parquet` (one row per valid Item, columns below), `collections.json`, `nodes-status.json` (per node: last seen,
ETag, counts by level, distinct errors with counts) and `catalog.json` (a STAC Catalog with a child link to each
node). A Collection's item index is read when it has one, else its `item` links (or an API's `/items` pages). A record
gone at its origin is kept 30 days as `deprecated`, then dropped; an unreachable node is flagged and its rows kept.

| Column of `items.parquet` | Type | Holds |
|---|---|---|
| `node`, `collection`, `id` | string | where the Item is listed |
| `canonical` | string | its URL at the origin |
| `harvested` | string | when it was last read (RFC 3339) |
| `level` | string | `valid` or `conformant` |
| `checksum` | string | sha256 of the canonical JSON of the Item as it is at its origin |
| `sdm:response_type`, `sdm:method`, `sdm:source_authority`, `sdm:temporal_interval` | string | the four required fields |
| `n_reviews` | int32 | the number of `sdm:reviews` (0 when none) |
| `rating_mean` | double | the mean of their ratings; null when no review holds a rating |
| `bbox` | list of double | |
| `datetime`, `start_datetime`, `end_datetime` | string | |
| `deprecated`, `deprecated_since` | bool, string | gone at its origin, and since when |
| `item` | string | the Item as JSON |

The ledger does not republish contact details. The copies it holds, the `item` column and the Collections of
`collections.json`, leave out `emails` and `phones` of every entry of `contacts` (the contacts extension, on a
Collection or in an Item's `properties`), any `email` or `phone` key of an entry of `providers`, and a `mailto:` or
`tel:` link of either; names, organisations, roles and web links stay, and rows and Collections kept from an earlier
run are treated the same. `checksum` is still that of the Item at its origin, so it verifies the document at
`canonical`, not a redacted copy in `item`. `harvest(..., redact_contacts=False)` (`stacsdm harvest --keep-contacts`)
keeps the documents as the nodes serve them. Postal addresses and free text are not looked into, and the state cache
beside the ledger holds the documents as served.

## Command line

```bash
stacsdm validate item.json                       # exit 1 when invalid; --json, --level conformant, --network
stacsdm cog model.tif surface.tif                # + surface_3857.tif
stacsdm item surface.tif --response-type probability --method gam \
  --source-authority "Example Marine Institute" --datetime 2019-01-01T00:00:00Z -o item.json
stacsdm publish ./catalog s3://bucket/sdm --base-url https://example.org/sdm
stacsdm publish ./catalog/cod hosted
stacsdm harvest nodes.json ./federation          # --keep-contacts keeps emails and phones in the ledger's copies
stacsdm odmap draft item.json --objective mapping -o odmap.csv
stacsdm odmap check odmap.csv
```

The help text of every subcommand, with examples that are run, is in the
[documentation](https://oceanmetrics.io/stacsdm4py/cli/).

## pystac

```python
import pystac
from stacsdm4py import SdmExtension

obj = pystac.Item.from_dict(item, migrate=False)
ext = SdmExtension.ext(obj)
print(ext.response_type, ext.taxon["scientific_name"], ext.predictor_names)
#> probability Gadus morhua ['depth', 'sst']
print(len(ext.reviews), ext.rating_mean, [a["roles"] for a in ext.areas])
#> 1 5.0 [['mask']]
ext.apply(method_detail="thin plate splines, k=5")
```

## Other entry points

- `from_rmms`, `from_enmeval`, `from_odmap`: the `sdm:` block from a Range Model Metadata record, an ENMeval results
  table, or an ODMAP protocol.
- `odmap_read`, `odmap_check` (completeness, as advice), `odmap_draft`, `odmap_write`. The ODMAP dictionary itself
  (GPL-3) is not in this package; the crosswalk is the specification's own `docs/odmap-crosswalk.csv`.
- `write_item_index` / `read_item_index`: the one-file index of a Collection (stac-geoparquet when installed, else
  pyarrow with the same columns).

## The bundled specification

`src/stacsdm4py/schemas/` is a copy of the schemas, examples, conformance fixtures and ODMAP crosswalk of a
`stac-sdm` checkout; `SOURCE.json` records the commit. `python scripts/sync_spec.py --check` fails when the sibling
checkout has moved on, and `python scripts/sync_spec.py` copies it again.

## What the specification does not yet say

This is reported, not worked around: `sdm:temporal_interval` has no `weekly` or `daily` value (the specification
lists it under "Deferred to a later version").

## Develop

```bash
uv sync
uv run pytest -q          # tests marked tippecanoe or needing gdalwarp skip when the program is absent
uv run --group docs mkdocs serve      # the documentation site, from docs/, the README and the docstrings
```

The examples of the README and of the pages in `docs/` are run by the test suite (`tests/test_readme.py`,
`tests/test_docs.py`). A push to `main` builds the site and deploys it (`.github/workflows/docs.yml`).

## Licence

MIT. The bundled specification files are Apache-2.0 (see `src/stacsdm4py/schemas/LICENSE`).
