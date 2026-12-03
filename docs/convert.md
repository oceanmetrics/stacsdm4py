# Convert

Turn a model output into a file that a client reads in parts over HTTP. Which function to use depends on what the
cells of the surface are:

| The surface is | It becomes | With |
|---|---|---|
| a raster grid | a Cloud-Optimized GeoTIFF (COG) | `to_cog` |
| values keyed to cells or places whose geometry lives elsewhere (H3, S2, a gazetteer) | plain Parquet and an `sdm:spatial_key` | `keyed_table` |
| polygons of your own | GeoParquet, and PMTiles for display | `polygons_to_geoparquet`, `polygons_to_pmtiles` |

These functions need the `convert` extra ([Install](index.md#install)). The examples run in the folder that
[Get started](get-started.md) leaves, which holds the raster `model_output.tif`.

## A raster

```python
import stacsdm4py as sdm

out = sdm.to_cog("model_output.tif", "surface.tif", web_mercator=False, blocksize=256)
print(out["cog"], out["proj:code"], out["overviews"])
#> surface.tif EPSG:4326 [[400, 300], [200, 150]]
print(sdm.is_cog("surface.tif"), sdm.is_cog("model_output.tif"))
#> True False
```

The COG keeps the grid and the coordinate reference system of the source. Its overviews are built by `nearest`
(`resampling="mode"` for classes) and never by averaging, which would mix nodata into the values:

```python
try:
  sdm.to_cog("model_output.tif", "averaged.tif", web_mercator=False, resampling="average")
except ValueError as e:
  print(e)
#> resampling 'average': use nearest or mode, never averaging
```

The statistics of each band are computed from the full-resolution pixels and embedded in the file;
`band_summary()` gives the same numbers, with a histogram:

```python
summary = sdm.band_summary("surface.tif", 1, buckets=8)
print(sorted(summary["statistics"]), summary["statistics"]["valid_percent"], len(summary["histogram"]["buckets"]))
#> ['maximum', 'mean', 'minimum', 'stddev', 'valid_percent'] 100.0 8
```

By default `to_cog()` also writes the EPSG:3857 copy that a web map draws, `<name>_3857.tif` beside the COG. That
step runs the GDAL program `gdalwarp`; when it is not installed the error says so.

```python
# needs: gdalwarp
out = sdm.to_cog("model_output.tif", "web/surface.tif")
print(out["cog_3857"], out["zoom"])
#> web/surface_3857.tif (4, 6)
```

## A table keyed to cells or places

{% include-markdown "../README.md" start="### Tables instead of rasters\n" end="### Areas and expert reviews" %}

## Polygons

`polygons_to_geoparquet()` takes a GeoDataFrame, or any vector file geopandas reads. It writes the geometry in
EPSG:4326, orders the rows along a Hilbert curve and adds a `bbox` column, so that a client fetches only the row
groups its map window needs. `value_column` works as it does for a keyed table.

```python
import geopandas as gpd
from shapely.geometry import box

zones = gpd.GeoDataFrame({"zone": ["north", "south"], "density": [1.2, 0.4], "se": [0.3, 0.1]},
                         geometry=[box(-98, 25, -90, 31), box(-98, 18, -90, 25)], crs="EPSG:4326")
table = sdm.polygons_to_geoparquet(zones, "zones/density.parquet",
                                   value_column=["density", {"column": "se", "uncertainty_type": "se"}])
print(table["rows"], table["bbox"], table["geometry_column"], table["value_columns"])
#> 2 [-98.0, 18.0, -90.0, 31.0] geometry [{'column': 'density'}, {'column': 'se', 'uncertainty_type': 'se'}]
```

GeoParquet holds the data; a web map draws vector tiles. `polygons_to_pmtiles()` writes them with the program
`tippecanoe`, and raises `ToolMissing` when it is not installed:

```python
# needs: tippecanoe
tiles = sdm.polygons_to_pmtiles(zones, "zones/density.pmtiles", max_zoom=6)
print(tiles["layer"], tiles["features"])
#> density 2
```

`item_from_table(path, block, pmtiles="zones/density.pmtiles")` then lists both files in one Item:
see [Assemble](assemble.md).

Reference: [`stacsdm4py.convert`](api/convert.md).
