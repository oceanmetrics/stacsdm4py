# stacsdm4py 0.1.0

First version. Tooling for the `stac-sdm` STAC extension, versions 1.0.0 and 1.1.0 (bundled).

- `describe()` and the builders `taxon()`, `predictor()`, `metric()`, `evaluation()`, `aggregation()`,
  `spatial_key()`, `describe_asset()`; `from_rmms()`, `from_enmeval()`, `from_odmap()`.
- `to_cog()`, `is_cog()`, `web_mercator_copy()`, `polygons_to_geoparquet()`, `polygons_to_pmtiles()`,
  `keyed_table()`.
- `item_from_raster()`, `item_from_table()`, `collection()`, `catalog()`, `write_collection()`, `write_catalog()`,
  `write_item_index()`, `read_item_index()`.
- `validate()` at levels `valid` and `conformant`, with advice; `validate_tree()`, `validate_diagnostics()`.
- `diagnostics_bundle()`, `add_diagnostic()`, `importance_to_predictors()`.
- `odmap_read()`, `odmap_check()`, `odmap_draft()`, `odmap_write()`.
- `publish()` to a folder, an object store, a STAC API or the hosted Ocean Metrics API; `me()`, `plans()`,
  `unpublish()`, `request_review()`, `ping_harvester()`, `rotate_token()`.
- `harvest()`: a federation ledger from a registry of nodes.
- `SdmExtension`, the pystac extension class.
- The `stacsdm` command: `validate`, `cog`, `item`, `publish`, `harvest`, `odmap`.
