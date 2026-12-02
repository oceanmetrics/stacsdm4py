"""turn model output into cloud-native files, by what the cells are (README "Representations"):

- a raster grid -> a Cloud-Optimized GeoTIFF (`to_cog`), with an optional EPSG:3857 copy for browser renderers that
  draw web mercator only;
- custom polygons -> GeoParquet with EPSG:4326 geometry (`polygons_to_geoparquet`) and PMTiles for display
  (`polygons_to_pmtiles`, which needs the `tippecanoe` program);
- values keyed to geometry that exists elsewhere (H3 cells, places of a gazetteer) -> plain Parquet with no geometry
  column and an `sdm:spatial_key` (`keyed_table`).

The heavy libraries are imported inside the functions; without them the error names the extra to install
(`pip install 'stacsdm4py[convert]'`). External programs are looked up when a function needs them (`require_tool`).

The COG recipe is the one the Ocean Metrics Atlas pipeline settled on: overviews by nearest (or mode for classes),
never averaging, which mixes nodata into the values a legend is computed from; statistics from the full-resolution
source, never from the mercator copy, which repeats high-latitude pixels.
"""

from __future__ import annotations

import math
import os
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any, Sequence

from ._util import COG_T, is_url, need, sig

MERCATOR_LAT = 85.0511287798
WEB_MERCATOR = "EPSG:3857"
COPY_SUFFIX = "_3857"
EARTH_CIRCUMFERENCE = 2 * math.pi * 6378137.0
RESAMPLING = {"nearest": "NEAREST", "mode": "MODE"}
H3_SCHEMES = ("h3",)

INSTALL_HINTS = {
  "tippecanoe": "https://github.com/felt/tippecanoe (brew install tippecanoe; apt install tippecanoe)",
  "gdalwarp": "GDAL >= 3.1 command line tools (brew install gdal; apt install gdal-bin)",
  "gdal_translate": "GDAL >= 3.1 command line tools (brew install gdal; apt install gdal-bin)",
}


# GDAL options for reading one file over HTTP: no directory listing or sidecar probing, and no waiting forever
REMOTE_CONFIG = {"GDAL_DISABLE_READDIR_ON_OPEN": "EMPTY_DIR", "GDAL_HTTP_TIMEOUT": "30", "GDAL_HTTP_MAX_RETRY": "1",
                 "CPL_VSIL_CURL_ALLOWED_EXTENSIONS": ".tif,.tiff,.TIF,.TIFF"}


class ToolMissing(RuntimeError):
  """an external program a conversion needs is not on the PATH."""


def require_tool(name: str, what: str | None = None) -> str:
  """the path of an external program, or `ToolMissing` saying what needs it and where to get it."""
  exe = shutil.which(name)
  if exe is None:
    raise ToolMissing(f"{what or 'this conversion'} needs the program {name!r}, which is not on the PATH: "
                      f"install {INSTALL_HINTS.get(name, name)}")
  return exe


def _run(cmd: list[str]) -> None:
  r = subprocess.run(cmd, capture_output=True, text=True)
  if r.returncode != 0:
    raise RuntimeError(f"{Path(cmd[0]).name} failed ({r.returncode}): {r.stderr.strip()[:2000]}")


# ---- rasters: COG ----

def overview_sizes(width: int, height: int, min_size: int = 256) -> list[tuple[int, int]]:
  """the overview levels a raster gets: halved (rounded up, as GDAL does) while its larger side exceeds `min_size`."""
  out = []
  w, h = width, height
  while max(w, h) > min_size:
    w, h = math.ceil(w / 2), math.ceil(h / 2)
    out.append((w, h))
  return out


def is_cog(path_or_url: str | Path, strict: bool = False) -> bool:
  """true when the file (a path, or a URL GDAL can open) is a valid Cloud-Optimized GeoTIFF: tiled, header and
  overviews first. With `strict`, a warning (e.g. no overviews on a raster larger than one tile) also fails."""
  ok, _, _ = cog_report(path_or_url, strict)
  return ok


def cog_report(path_or_url: str | Path, strict: bool = False) -> tuple[bool, list[str], list[str]]:
  """(valid, errors, warnings) of `rio_cogeo.cog_validate`; a file that cannot be read as a raster is not valid."""
  cogeo = need("rio_cogeo.cogeo", "convert", "is_cog")
  try:
    ok, errors, warnings = cogeo.cog_validate(str(path_or_url), strict=strict, quiet=True,
                                              config=REMOTE_CONFIG if is_url(path_or_url) else None)
  except Exception as e:
    return False, [f"not readable as a raster ({type(e).__name__}: {str(e)[:200]})"], []
  return bool(ok), list(errors), list(warnings)


def to_cog(src: str | Path, dst: str | Path, web_mercator: bool = True, *, resampling: str = "nearest",
           blocksize: int = 512, compress: str = "deflate", min_overview_size: int = 256,
           nodata: float | None = None) -> dict[str, Any]:
  """write `src` (any raster GDAL reads) as a Cloud-Optimized GeoTIFF at `dst`, and by default its EPSG:3857 copy
  `<dst stem>_3857.tif` beside it.

  The COG keeps the source grid and CRS, is tiled in `blocksize` px blocks, compressed (`deflate`), and carries
  overviews down to about `min_overview_size` px built with `resampling`: `nearest` for scores and densities, `mode`
  for classes. Averaging is refused: it mixes nodata into the values. Each band's statistics (minimum, maximum,
  mean, stddev, valid percent, from the full-resolution pixels) are embedded as GDAL band metadata.

  Returns:
    `{"cog": Path, "cog_3857": Path | None, "zoom": (min, max) | None, "overviews": [[w, h], ...],
    "proj:code": str}`. `cog_3857` is None when `web_mercator` is false or the source already is EPSG:3857.
  """
  if resampling not in RESAMPLING:
    raise ValueError(f"resampling {resampling!r}: use nearest or mode, never averaging")
  rasterio = need("rasterio", "convert", "to_cog")
  cogeo = need("rio_cogeo.cogeo", "convert", "to_cog")
  profiles = need("rio_cogeo.profiles", "convert", "to_cog")
  src, dst = Path(src), Path(dst)
  if not src.is_file():
    raise FileNotFoundError(src)
  if compress.lower() not in profiles.cog_profiles:
    raise ValueError(f"compress {compress!r}: use one of {', '.join(profiles.cog_profiles)}")
  with rasterio.open(src) as ds:
    levels = overview_sizes(ds.width, ds.height, min_overview_size)
    code = projection_code(ds, default=None)
  profile = dict(profiles.cog_profiles.get(compress.lower()))
  profile.update(blockxsize=blocksize, blockysize=blocksize)
  dst.parent.mkdir(parents=True, exist_ok=True)
  tmp = dst.with_name(dst.name + ".part")
  shutil_ = need("rasterio.shutil", "convert", "to_cog")
  try:
    with tempfile.TemporaryDirectory() as work:
      # the band statistics of the full-resolution pixels go into the file itself (GDAL's STATISTICS_* band
      # metadata), through a VRT that carries them: a reader then has them without scanning the raster
      vrt = Path(work) / "source.vrt"
      shutil_.copy(str(src.resolve()), str(vrt), driver="VRT")
      with rasterio.open(vrt, "r+") as ds:
        if nodata is not None:
          ds.nodata = nodata
      stats = band_summaries(vrt, allow_web_mercator=True)
      with rasterio.open(vrt, "r+") as ds:
        for b, summary in enumerate(stats, 1):
          ds.update_tags(b, **stats_tags(summary))
      cogeo.cog_translate(str(vrt), str(tmp), profile, overview_level=len(levels), overview_resampling=resampling,
                          in_memory=False, quiet=True, forward_band_tags=True)
    os.replace(tmp, dst)
  finally:
    if tmp.exists():
      tmp.unlink()
  ok, errors, _ = cog_report(dst)
  if not ok:
    raise RuntimeError(f"{dst}: the file written is not a valid COG: {'; '.join(errors)}")
  out: dict[str, Any] = {"cog": dst, "cog_3857": None, "zoom": None, "overviews": [list(s) for s in levels],
                         "proj:code": code}
  if web_mercator and code != WEB_MERCATOR:
    copy = dst.with_name(f"{dst.stem}{COPY_SUFFIX}{dst.suffix}")
    out["cog_3857"], out["zoom"] = web_mercator_copy(dst, copy)
  return out


def stats_tags(summary: dict | None) -> dict[str, str]:
  """a band summary as GDAL band metadata (`STATISTICS_MINIMUM`, `_MAXIMUM`, `_MEAN`, `_STDDEV`,
  `_VALID_PERCENT`); a band with no valid pixel gets only `STATISTICS_VALID_PERCENT=0`."""
  if summary is None:
    return {"STATISTICS_VALID_PERCENT": "0"}
  st = summary["statistics"]
  return {"STATISTICS_MINIMUM": repr(st["minimum"]), "STATISTICS_MAXIMUM": repr(st["maximum"]),
          "STATISTICS_MEAN": repr(st["mean"]), "STATISTICS_STDDEV": repr(st["stddev"]),
          "STATISTICS_VALID_PERCENT": repr(st["valid_percent"])}


def projection_code(ds, default: str | None = "EPSG:4326") -> str | None:
  """`proj:code` of an open rasterio dataset: its EPSG code when the raster has one, else `default`."""
  epsg = ds.crs.to_epsg() if ds.crs else None
  return f"EPSG:{epsg}" if epsg else default


def _clip_window(bounds) -> list[str]:
  """`-te_srs EPSG:4326 -te ...` when the source reaches past the mercator latitude limit (PROJ is not asked for
  |lat| > 85.0511), its own longitudes kept; [] otherwise."""
  w, s, e, n = bounds
  if max(abs(s), abs(n)) <= MERCATOR_LAT:
    return []
  return ["-te_srs", "EPSG:4326", "-te", repr(max(w, -180.0)), repr(max(s, -MERCATOR_LAT)), repr(min(e, 180.0)),
          repr(min(n, MERCATOR_LAT))]


def zoom_range(path: str | Path) -> tuple[int, int]:
  """(min zoom, max zoom) of a GoogleMapsCompatible COG: the max is its tiling-scheme zoom (else read from the pixel
  size), the min is that less one per overview level."""
  rasterio = need("rasterio", "convert", "zoom_range")
  with rasterio.open(path) as ds:
    z = ds.tags(ns="TILING_SCHEME").get("ZOOM_LEVEL")
    zmax = int(z) if z is not None else round(math.log2(EARTH_CIRCUMFERENCE / (256 * ds.res[0])))
    ovr = ds.overviews(1)
  return zmax - (int(round(math.log2(max(ovr)))) if ovr else 0), zmax


def source_zoom(lon_res_deg: float) -> int:
  """the GoogleMapsCompatible zoom whose pixel is no coarser than a source pixel of `lon_res_deg` degrees of
  longitude (0.5 degree -> 2, 0.05 degree -> 5). Longitude, because a degree of longitude is the same mercator width
  at every latitude; GDAL's own estimate of a high-latitude extent is coarser."""
  m = lon_res_deg * EARTH_CIRCUMFERENCE / 360.0
  return max(0, math.ceil(math.log2(EARTH_CIRCUMFERENCE / (256 * m)) - 1e-9))


def web_mercator_copy(src: str | Path, dst: str | Path) -> tuple[Path, tuple[int, int]]:
  """write `dst`, the EPSG:3857 copy of the COG `src` that a browser renderer draws: nearest warp, clipped to
  +-85.0511 degrees when the source reaches past it, COG with GoogleMapsCompatible tiling at the upper zoom, 256 px
  blocks, DEFLATE, nearest overviews, nodata carried over, no alpha, the copy's own band statistics embedded
  (GDAL >= 3.8). Needs the GDAL program `gdalwarp`.
  Returns (dst, (min zoom, max zoom))."""
  rasterio = need("rasterio", "convert", "web_mercator_copy")
  need("rasterio.warp", "convert", "web_mercator_copy")
  gdalwarp = require_tool("gdalwarp", "the EPSG:3857 copy of a COG (to_cog(web_mercator=True))")
  src, dst = Path(src), Path(dst)
  with rasterio.open(src) as ds:
    if ds.crs is None:
      raise ValueError(f"{src}: no CRS, cannot warp to {WEB_MERCATOR}")
    te = _clip_window(rasterio.warp.transform_bounds(ds.crs, "EPSG:4326", *ds.bounds)) if ds.crs.to_epsg() != 4326 \
      else _clip_window(ds.bounds)
    # a geographic source: the zoom from its longitude pixel (see source_zoom); otherwise GDAL's UPPER estimate
    zoom = ["-co", f"ZOOM_LEVEL={source_zoom(abs(ds.res[0]))}"] if ds.crs.is_geographic else \
      ["-co", "ZOOM_LEVEL_STRATEGY=UPPER"]
  dst.parent.mkdir(parents=True, exist_ok=True)
  tmp = dst.with_name(dst.name + ".part")
  _run([gdalwarp, "-q", "-overwrite", "-t_srs", WEB_MERCATOR, *te, "-r", "near", "-of", "COG",
        "-co", "TILING_SCHEME=GoogleMapsCompatible", *zoom, "-co", "BLOCKSIZE=256",
        "-co", "COMPRESS=DEFLATE", "-co", "ADD_ALPHA=NO", "-co", "OVERVIEW_RESAMPLING=NEAREST",
        "-co", "OVERVIEWS=IGNORE_EXISTING", "-co", "SPARSE_OK=YES", "-co", "STATISTICS=YES", str(src), str(tmp)])
  os.replace(tmp, dst)
  return dst, zoom_range(dst)


def copy_href(href: str) -> str:
  """the 3857 copy's href: the original's with `_3857` before the extension (beside it, relative or absolute)."""
  stem, dot, ext = href.rpartition(".")
  if not dot or "/" in ext:
    raise ValueError(f"href {href!r} has no file extension")
  return f"{stem}{COPY_SUFFIX}.{ext}"


# ---- rasters: band statistics and histogram ----

def histogram(values, lo: float, hi: float, buckets: int = 32) -> list[int]:
  """equal-width bucket counts from lo to hi: bucket = floor((v - lo) / (hi - lo) * n), the top edge in the last
  bucket, a value outside [lo, hi] clamped to an end bucket."""
  np = need("numpy", "convert", "histogram")
  span = hi - lo if hi > lo else 1.0
  k = np.clip(np.floor((np.asarray(values, dtype="float64") - lo) / span * buckets), 0, buckets - 1).astype("int64")
  return np.bincount(k, minlength=buckets).tolist()


def band_summary(src, band: int, buckets: int = 32, allow_web_mercator: bool = False) -> dict:
  """{"statistics": {minimum, maximum, mean, stddev, valid_percent}, "histogram": {count, min, max, buckets}} of
  band `band` of a raster (a path or an open rasterio dataset), read at FULL resolution (never an overview), nodata
  and non-finite pixels masked; population stddev (as GDAL's ComputeStatistics), values to 6 significant figures,
  valid_percent to 2 decimals, histogram buckets from the exact minimum to the exact maximum. Refuses an EPSG:3857
  raster unless `allow_web_mercator` (its statistics carry the mercator area bias) and a band with no valid pixel."""
  np = need("numpy", "convert", "band_summary")
  rasterio = need("rasterio", "convert", "band_summary")
  ds = rasterio.open(src) if isinstance(src, (str, Path)) else src
  try:
    if not allow_web_mercator and ds.crs is not None and ds.crs.to_epsg() == 3857:
      raise ValueError(f"{ds.name}: statistics come from the full-resolution source, not the {WEB_MERCATOR} copy")
    a = np.ma.masked_invalid(ds.read(band, masked=True).astype("float64"))
  finally:
    if ds is not src:
      ds.close()
  if a.count() == 0:
    raise ValueError(f"band {band} has no valid pixel")
  v = a.compressed()
  lo, hi = float(v.min()), float(v.max())
  return {
    "statistics": {"minimum": sig(lo), "maximum": sig(hi), "mean": sig(v.mean()), "stddev": sig(v.std()),
                   "valid_percent": round(100.0 * v.size / a.size, 2)},
    "histogram": {"count": buckets, "min": sig(lo), "max": sig(hi), "buckets": histogram(v, lo, hi, buckets)},
  }


def band_summaries(src: str | Path, buckets: int = 32, allow_web_mercator: bool = False) -> list[dict | None]:
  """`band_summary` of every band of `src` in band order; None for a band with no valid pixel."""
  rasterio = need("rasterio", "convert", "band_summaries")
  out: list[dict | None] = []
  with rasterio.open(src) as ds:
    for b in range(1, ds.count + 1):
      try:
        out.append(band_summary(ds, b, buckets, allow_web_mercator))
      except ValueError as e:
        if "no valid pixel" not in str(e):
          raise
        out.append(None)
  return out


def _nodata(v):
  return None if v is None else ("nan" if v != v else ("inf" if v == math.inf else ("-inf" if v == -math.inf else v)))


def file_bands(src: str | Path) -> list[dict]:
  """{data_type, nodata} per band of `src`, in the raster extension's spelling (nodata null when none, "nan" for
  NaN)."""
  rasterio = need("rasterio", "convert", "file_bands")
  with rasterio.open(src) as ds:
    return [{"data_type": dt, "nodata": _nodata(ds.nodatavals[i])} for i, dt in enumerate(ds.dtypes)]


# ---- polygons: GeoParquet and PMTiles ----

def _read_polygons(src: Any):
  gpd = need("geopandas", "convert", "reading polygons")
  shapely = need("shapely", "convert", "reading polygons")
  g = src.copy() if isinstance(src, gpd.GeoDataFrame) else (
    gpd.read_parquet(src) if str(src).lower().endswith((".parquet", ".geoparquet")) else gpd.read_file(src))
  if g.crs is None:
    raise ValueError("the polygons have no CRS: set one before converting (EPSG:4326 is what gets written)")
  g = g.to_crs(4326)
  g = g.set_geometry(shapely.make_valid(g.geometry.values), crs=4326)
  return g[~g.geometry.is_empty & g.geometry.notna()].reset_index(drop=True)


def polygons_to_geoparquet(src: Any, dst: str | Path, *, columns: Sequence[str] | None = None,
                           value_column: Any = None, sort: bool = True, row_group_size: int = 65536,
                           compression: str = "zstd") -> dict[str, Any]:
  """write polygons (a GeoDataFrame, or any vector file geopandas reads) as GeoParquet 1.1 at `dst`: geometry
  reprojected to EPSG:4326 and made valid, rows ordered along a Hilbert curve so a bounding-box read touches few row
  groups, a `bbox` covering column with row-group statistics.

  Args:
    value_column: the column that holds the value (`sdm:value_column`), or several entries when the table holds a
      value and its uncertainty (see `describe.value_columns`); checked against the columns written.

  Returns:
    `{"path", "rows", "bbox": [w, s, e, n], "geometry_column", "table:columns": [{name, type}, ...]}`, ready for
    `item_from_table`; with `value_column` also `"sdm:value_column"` (the data column) and `"value_columns"` (every
    entry, the `value_column` argument of `item_from_table`).
  """
  need("pyarrow", "convert", "polygons_to_geoparquet")
  g = _read_polygons(src)
  geom = g.geometry.name
  if columns is not None:
    missing = [c for c in columns if c not in g.columns]
    if missing:
      raise KeyError(f"columns not in the data: {', '.join(missing)}")
    g = g[[*columns, geom]]
  values = _value_columns(value_column, [str(c) for c in g.columns], (geom, "bbox"))
  if len(g) == 0:
    raise ValueError("no polygon with a geometry to write")
  if sort and len(g) > 1:
    g = g.iloc[g.hilbert_distance().argsort()].reset_index(drop=True)
  dst = Path(dst)
  dst.parent.mkdir(parents=True, exist_ok=True)
  g.to_parquet(dst, index=False, compression=compression, schema_version="1.1.0", write_covering_bbox=True,
               row_group_size=row_group_size)
  w, s, e, n = (float(v) for v in g.total_bounds)
  return {"path": dst, "rows": int(len(g)), "bbox": [w, s, e, n], "geometry_column": geom,
          "table:columns": parquet_columns(dst), **values}


def _value_columns(value_column: Any, columns: Sequence[str], reserved: Sequence[str]) -> dict[str, Any]:
  """what a table function returns for its `value_column` argument: nothing when it is not given."""
  if value_column is None:
    return {}
  from .describe import value_columns
  entries = value_columns(value_column, columns, reserved)
  return {"sdm:value_column": entries[0]["column"], "value_columns": entries}


def polygons_to_pmtiles(src: Any, dst: str | Path, *, layer: str | None = None, min_zoom: int = 0,
                        max_zoom: int | None = None, attributes: Sequence[str] | None = None,
                        attribution: str | None = None, flags: Sequence[str] | None = None) -> dict[str, Any]:
  """write polygons as PMTiles vector tiles at `dst` with the program `tippecanoe` (>= 2.17, which writes PMTiles
  itself), for display beside the GeoParquet that holds the full-resolution data.

  Args:
    layer: the tile layer name (default: the file stem).
    max_zoom: the highest zoom; by default tippecanoe guesses it from the density of the features (`-zg`).
    attributes: the columns to keep as feature attributes (default: all).
    flags: extra tippecanoe flags; the defaults keep shared borders intact and never drop a feature.

  Raises:
    ToolMissing: `tippecanoe` is not on the PATH.
  """
  exe = require_tool("tippecanoe", "polygons_to_pmtiles")
  g = _read_polygons(src)
  if attributes is not None:
    g = g[[*attributes, g.geometry.name]]
  dst = Path(dst)
  if dst.suffix != ".pmtiles":
    raise ValueError(f"{dst}: the output name must end in .pmtiles")
  dst.parent.mkdir(parents=True, exist_ok=True)
  layer = layer or dst.stem
  zoom = [f"-Z{min_zoom}", f"-z{max_zoom}" if max_zoom is not None else "-zg"]
  flags = list(flags) if flags is not None else ["--detect-shared-borders", "--no-tiny-polygon-reduction",
                                                 "--no-feature-limit", "--no-tile-size-limit"]
  with tempfile.TemporaryDirectory() as tmp:
    geojson = Path(tmp) / f"{layer}.geojsonl"
    g.to_file(geojson, driver="GeoJSONSeq")
    cmd = [exe, "-o", str(dst), "--force", "-l", layer, *zoom, *flags]
    if attribution:
      cmd.append(f"--attribution={attribution}")
    _run([*cmd, str(geojson)])
  with open(dst, "rb") as f:
    if f.read(7) != b"PMTiles":
      raise RuntimeError(f"{dst}: tippecanoe did not write a PMTiles file (version >= 2.17 is needed)")
  return {"path": dst, "layer": layer, "bytes": dst.stat().st_size, "features": int(len(g)),
          "command": [Path(exe).name, *cmd[1:], geojson.name]}


def tool_version(name: str) -> str | None:
  """the first line a program prints for `--version`, None when it is not on the PATH."""
  exe = shutil.which(name)
  if exe is None:
    return None
  r = subprocess.run([exe, "--version"], capture_output=True, text=True)
  return ((r.stdout + r.stderr).strip().splitlines() or [""])[0]


# ---- keyed tables ----

ARROW_TYPES = {"large_string": "string", "large_utf8": "string", "utf8": "string", "double": "float64",
               "float": "float32", "halffloat": "float16", "bool": "boolean"}


def parquet_columns(path: str | Path) -> list[dict[str, str]]:
  """`table:columns` of a Parquet file from its footer: `{name, type}` per column, types in the spelling of the
  table extension's examples (`int64`, `float64`, `string`, ...); a GeoParquet geometry column is `byte_array`."""
  pq = need("pyarrow.parquet", "convert", "parquet_columns")
  schema = pq.read_schema(path)
  out = []
  for f in schema:
    t = str(f.type)
    out.append({"name": f.name, "type": "byte_array" if t in ("binary", "large_binary") else ARROW_TYPES.get(t, t)})
  return out


def h3_resolution(cell: str | int) -> int:
  """the resolution (0-15) of an H3 cell index, read from its bits (no H3 library needed); ValueError when the
  value is not an H3 cell index."""
  try:
    v = int(cell, 16) if isinstance(cell, str) else int(cell)
  except (TypeError, ValueError):
    raise ValueError(f"{cell!r} is not an H3 cell index") from None
  if v <= 0 or v >> 63 or (v >> 59) & 0xF != 1:   # high bit 0, mode 1 = cell
    raise ValueError(f"{cell!r} is not an H3 cell index")
  return (v >> 52) & 0xF


def keyed_table(df_or_path: Any, key: str, scheme: str, resolution: int | None = None, href: str | None = None, *,
                value_column: Any = None, dst: str | Path | None = None, sort: bool = True,
                compression: str = "zstd") -> dict[str, Any]:
  """write values keyed to geometry that exists elsewhere as plain Parquet (no geometry column) and return its
  `sdm:spatial_key`.

  Args:
    df_or_path: a pandas DataFrame or pyarrow Table, or the path of a Parquet or CSV file.
    key: the column that holds the identifier of each cell or place.
    scheme: the identifier scheme: `h3` or `s2` (a discrete global grid: `resolution` says which level), `places`
      or `grid` (identifiers of a gazetteer or of a fixed grid: `href` says where the geometries live), or any other
      name (the vocabulary is open).
    resolution: for `h3` it is read from the identifiers when not given, and checked against them when given.
    value_column: the column that holds the value (`sdm:value_column`), or several entries when the table holds a
      value and its uncertainty (see `describe.value_columns`); checked against the columns of the table.
    dst: where to write. Required unless `df_or_path` is a Parquet path, which is then checked and described as is.

  Returns:
    `{"path", "sdm:spatial_key": {column, scheme, resolution?, href?}, "table:columns", "table:row_count"}`; with
    `value_column` also `"sdm:value_column"` (the data column) and `"value_columns"` (every entry, the
    `value_column` argument of `item_from_table`).

  Raises:
    ValueError: no such key column, a missing key, a geometry column, mixed or mismatching H3 resolutions, a value
      column that is not in the table or is the key.
  """
  pa = need("pyarrow", "convert", "keyed_table")
  pq = need("pyarrow.parquet", "convert", "keyed_table")
  src_path = None
  if isinstance(df_or_path, (str, Path)):
    src_path = Path(df_or_path)
    if src_path.suffix.lower() == ".csv":
      t = need("pyarrow.csv", "convert", "keyed_table").read_csv(src_path)
    else:
      t = pq.read_table(src_path)
  elif isinstance(df_or_path, pa.Table):
    t = df_or_path
  else:
    if hasattr(df_or_path, "geometry") and hasattr(df_or_path, "crs"):
      raise ValueError("a keyed table has no geometry column: pass the attributes only (e.g. "
                       "gdf.drop(columns=gdf.geometry.name)), or use polygons_to_geoparquet")
    t = pa.Table.from_pandas(df_or_path, preserve_index=False)
  if key not in t.column_names:
    raise ValueError(f"key column {key!r} is not in the table ({', '.join(t.column_names)})")
  if (t.schema.metadata or {}).get(b"geo") is not None:
    raise ValueError("a keyed table has no geometry column, and this table carries GeoParquet metadata")
  t = t.replace_schema_metadata({k: v for k, v in (t.schema.metadata or {}).items() if k != b"pandas"})
  col = t.column(key)
  if col.null_count:
    raise ValueError(f"key column {key!r} has {col.null_count} missing values")
  if not scheme or not isinstance(scheme, str):
    raise ValueError("scheme is required: h3, s2, places, grid, or a name of your own")
  if scheme in H3_SCHEMES:
    seen = set()
    for chunk in col.chunks:
      seen |= {h3_resolution(v) for v in chunk.unique().to_pylist()}
    if len(seen) > 1:
      raise ValueError(f"key column {key!r} mixes H3 resolutions {sorted(seen)}: one table, one resolution")
    found = next(iter(seen)) if seen else None
    if resolution is not None and found is not None and resolution != found:
      raise ValueError(f"resolution is {resolution}, the H3 cells in {key!r} are resolution {found}")
    resolution = found if resolution is None else resolution
  sk = {"column": key, "scheme": scheme}
  if resolution is not None:
    sk["resolution"] = int(resolution)
  if href is not None:
    sk["href"] = href
  from .describe import check_block
  check_block({"sdm:spatial_key": sk}, required=False)
  values = _value_columns(value_column, t.column_names, (key,))
  if sort:
    t = t.sort_by(key)
  if dst is None and (src_path is None or src_path.suffix.lower() == ".csv"):
    raise ValueError("dst is required: where to write the Parquet file")
  out = Path(dst) if dst is not None else src_path
  if dst is not None:
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_name(out.name + ".part")
    pq.write_table(t, tmp, compression=compression)
    os.replace(tmp, out)
  return {"path": out, "sdm:spatial_key": sk, "table:columns": parquet_columns(out), "table:row_count": t.num_rows,
          **values}


__all__ = ["COG_T", "ToolMissing", "band_summaries", "band_summary", "cog_report", "copy_href", "file_bands",
           "h3_resolution", "histogram", "is_cog", "keyed_table", "overview_sizes", "parquet_columns",
           "polygons_to_geoparquet", "polygons_to_pmtiles", "projection_code", "require_tool", "source_zoom",
           "to_cog", "tool_version", "web_mercator_copy", "zoom_range"]
