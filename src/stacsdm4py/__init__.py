"""stacsdm4py: species distribution models as STAC, with the SDM extension (`sdm:`).

Five jobs, one module each: `describe` (the `sdm:` block), `convert` (COG, GeoParquet + PMTiles, keyed Parquet),
`assemble` (Items, Collections, Catalogs, the item index), `validate` (bundled schemas, conformance levels, advice)
and `publish` (a folder or object store, a STAC API, the hosted Ocean Metrics API); plus `harvest` (a federation
ledger), `diagnostics`, `odmap` and the pystac class `SdmExtension`.

Only pystac, jsonschema and httpx are needed to import this package; the functions that read rasters or tables import
their libraries when called and name the extra to install when one is missing.
"""

from ._spec import DIAGNOSTICS_1_1_0, SDM_1_0_0, SDM_1_0_0_ALIAS, SDM_1_1_0
from ._util import MissingExtra
from .assemble import (add_file_info, catalog, collection, item_from_raster, item_from_table, read_item_index,
                       summarize, write_catalog, write_collection, write_item_index)
from .convert import (ToolMissing, band_summary, is_cog, keyed_table, polygons_to_geoparquet, polygons_to_pmtiles,
                      to_cog, web_mercator_copy)
from .describe import (DescribeError, add_area, add_review, aggregation, area, describe, describe_asset, evaluation,
                       from_enmeval, from_odmap, from_rmms, metric, predictor, review, reviewer, spatial_key, taxon)
from .diagnostics import DiagnosticsError, add_diagnostic, diagnostics_bundle, importance_to_predictors
from .extension import SdmExtension
from .harvest import harvest
from .odmap import odmap_check, odmap_draft, odmap_read, odmap_write
from .publish import (HostedError, QuotaExceeded, me, ping_harvester, plans, publish, request_review, rotate_token,
                      unpublish)
from .validate import Issue, ValidationResult, validate, validate_diagnostics, validate_tree

__version__ = "0.2.0"

__all__ = [
  "DIAGNOSTICS_1_1_0", "SDM_1_0_0", "SDM_1_0_0_ALIAS", "SDM_1_1_0",
  "DescribeError", "DiagnosticsError", "HostedError", "Issue", "MissingExtra", "QuotaExceeded", "SdmExtension",
  "ToolMissing", "ValidationResult",
  "add_area", "add_diagnostic", "add_file_info", "add_review", "aggregation", "area", "band_summary", "catalog",
  "collection", "describe", "describe_asset", "diagnostics_bundle", "evaluation", "from_enmeval", "from_odmap",
  "from_rmms", "harvest", "importance_to_predictors", "is_cog", "item_from_raster", "item_from_table", "keyed_table",
  "me", "metric", "odmap_check", "odmap_draft", "odmap_read", "odmap_write", "ping_harvester", "plans",
  "polygons_to_geoparquet", "polygons_to_pmtiles", "predictor", "publish", "read_item_index", "request_review",
  "review", "reviewer", "rotate_token", "spatial_key", "summarize", "taxon", "to_cog", "unpublish", "validate",
  "validate_diagnostics", "validate_tree", "web_mercator_copy", "write_catalog", "write_collection",
  "write_item_index",
]
