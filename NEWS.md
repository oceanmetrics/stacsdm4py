# stacsdm4py 0.2.0

The released stac-sdm 1.1.0 (bundled, with its 86 conformance fixtures), which adds `sdm:areas` and `sdm:reviews`.
The package is experimental: its API may still change between versions.

- New builders `area()` (an Area Object: `roles`, `title`, `description`, `scheme`, `gazetteer`, `ids`, `asset`,
  `href`, `citation`), `reviewer()` and `review()` (a Review Object: `reviewer`, `date`, `rating`, `comment`,
  `version`). `review()` writes `date` as `YYYY-MM-DD` (a `datetime.date`, a `datetime` or text; today by default),
  takes `rating` as a whole number from 1 to 5, and refuses an `@` in a reviewer's name, id or affiliation and an id
  that is not an http(s) URL, saying to use an ORCID iD or OceanExpert profile URL: a STAC record is public.
- `describe(areas=, reviews=)` take one object or a list. `add_area(item, area)` and `add_review(item, review)`
  append to an Item or Collection, a dict or a pystac object.
- `SdmExtension` has the properties `areas` and `reviews`, and `rating_mean`.
- `validate()` advises when an area gives no geometry a client can fetch (neither `gazetteer` with `ids`, nor
  `asset`, nor `href`), when its `asset` is not an asset of the document or has no role `area`, and when an asset
  with role `area` is named by no area. The error for a contact detail in a review no longer repeats the value.
- `odmap_draft()` follows the changed crosswalk: background data (`d_bio_11`) is answered by the areas with role
  `background`, post-processing (`p_output_2`) by those with role `mask`, expert judgement (`a_plausibility_2`,
  now a direct match) by the reviews. `from_odmap()` is unchanged: prose does not make a Review or Area Object.
- `harvest()`: `items.parquet` gains the columns `n_reviews` (int32, 0 when none) and `rating_mean` (double, null
  when no review holds a rating), after the four `sdm:` columns. A ledger written by 0.1.0 gets them at the next run.
- `harvest()` no longer republishes contact details: with the new `redact_contacts=True` (the default; `stacsdm
  harvest --keep-contacts` turns it off) the `item` column and `collections.json` leave out `emails` and `phones` of
  `contacts` entries, `email` and `phone` of `providers` entries, and `mailto:` and `tel:` links of either, also in
  rows and Collections kept from an earlier run. `checksum` stays the sha256 of the Item as it is at its origin, so
  it no longer always matches the `item` column. `without_contacts()` in `stacsdm4py.harvest` does the same for one
  document.
- Documentation at <https://oceanmetrics.io/stacsdm4py/>: a page for each layer, the command line and the API
  reference. Its examples are run by the test suite.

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
