# stacsdm4py 0.1.0

First version. Tooling for the `stac-sdm` STAC extension, versions 1.0.0 and 1.1.0 (bundled).

- `describe()` and the builders `taxon()`, `predictor()`, `metric()`, `evaluation()`, `aggregation()`,
  `spatial_key()`, `describe_asset()`; `from_rmms()`, `from_enmeval()`, `from_odmap()`.
- `to_cog()`, `is_cog()`, `web_mercator_copy()`, `polygons_to_geoparquet()`, `polygons_to_pmtiles()`,
  `keyed_table()`.
- `item_from_raster()`, `item_from_table()`, `collection()`, `catalog()`, `write_collection()`, `write_catalog()`,
  `write_item_index()`, `read_item_index()`.
- `validate()` at levels `valid` and `conformant`, with advice; `validate_tree()`, `validate_diagnostics()`. The
  schema is the one of the identifier a document names: an unreleased stac-sdm identifier, or `sdm:` fields with no
  identifier, is an error at `/stac_extensions` and no other version's schema is applied. Level `conformant` uses
  rashid-core >= 0.5.1 when installed (extra `rashid`), else the native checks.
- `diagnostics_bundle()`, `add_diagnostic()`, `importance_to_predictors()`.
- `odmap_read()`, `odmap_check()`, `odmap_draft()`, `odmap_write()`.
- `publish()` to a folder, an object store, a STAC API or the hosted Ocean Metrics API; `me()`, `plans()`,
  `unpublish()`, `request_review()`, `ping_harvester()`, `rotate_token()`.
  With `base_url` the item index (`items.parquet`) is written again from the rewritten Items, so the hrefs inside
  it are the published ones (result key `indexes`). A hosted publish or delete that meets 409 `publish_in_progress`
  is tried again after the API's `Retry-After` (`tries=3`, `stacsdm publish --tries`).
- The asset fields `sdm:value_column` and `sdm:uncertainty_level` of stac-sdm 1.1.0: `describe_asset(value_column=,
  uncertainty_level=)`; `keyed_table()`, `polygons_to_geoparquet()` and `item_from_table()` take `value_column`
  (`stacsdm item --value-column`), and a table holding a value and its uncertainty is listed once per column
  (`sdm:uncertainty_type`, `sdm:of`, `sdm:uncertainty_level`). `validate()` advises on a table asset without a value
  column, an interval bound or quantile without a level, and a level where it does not apply.
- Assets that share one `href` are one file: the hosted publish sends it once, as the part of the first of their
  keys, and counts it once against the quota and the per-item limit; a folder, an object store and a STAC API
  already got it once.
- Hosted publish, after a run against the real API: an item larger than the quota is `QuotaExceeded` (402), and
  `too_large` (413) only when the per-item ceiling is below the quota; sizes read in MB of 1024 * 1024 bytes; item
  ids, asset keys and file names start with a letter or digit, as the API requires; `publish(quota_check=False)`
  (`stacsdm publish --no-quota-check`) leaves the size check to the API; the check allows 2048 bytes an Item for
  what the API adds; `bytes` of the result is the API's figure (`estimated_bytes` the client's); a `collection`
  part over 256 KiB is not sent, and `notes` says so.
- `harvest()`: a federation ledger from a registry of nodes.
- `SdmExtension`, the pystac extension class.
- The `stacsdm` command: `validate`, `cog`, `item`, `publish`, `harvest`, `odmap`.
