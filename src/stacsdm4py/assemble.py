"""assemble STAC 1.1 Items, Collections and Catalogs around SDM files, with the structural extensions filled from the
files themselves: projection and raster band statistics from a COG, table columns from a Parquet footer, file size and
checksum from the bytes; and write the one-file item index of a collection.

Documents are plain dicts, ready for `json.dump`, `pystac.Item.from_dict` or the publish functions. Layout on disk
(`write_collection`, `write_catalog`):

    catalog.json
    <collection id>/collection.json
    <collection id>/items/<item id>.json
    <collection id>/items.parquet          (write_item_index; asset `items`, role `collection-mirror`)
"""

from __future__ import annotations

import copy
import datetime as dt
import json
import os
import re
import struct
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

from . import _spec
from ._util import (COG_T, EXT, GEOJSON_T, JSON_T, PARQUET_T, PMTILES_T, STAC_VERSION, bbox_polygon, has_scheme, have,
                    multihash_sha256, need, read_json, write_json)
from .validate import REQUIRED_SDM

INDEX_KEY = "items"
INDEX_NAME = "items.parquet"
INDEX_ROLE = "collection-mirror"
TOP_LEVEL = ("type", "stac_version", "stac_extensions", "id", "bbox", "geometry", "links", "assets", "collection")
TIME_COLUMNS = ("datetime", "start_datetime", "end_datetime", "created", "updated")


# ---- small pieces ----

def _datetimes(datetime: str | None, start: str | None, end: str | None) -> dict[str, Any]:
  if datetime is None and (start is None or end is None):
    raise ValueError("give datetime, or both start_datetime and end_datetime (STAC requires one or the other)")
  out: dict[str, Any] = {"datetime": datetime}
  if start is not None or end is not None:
    out.update(start_datetime=start, end_datetime=end)
  return out


def _check_sdm(sdm: Mapping[str, Any], version: str, required: bool = True) -> dict[str, Any]:
  from .describe import check_block
  bad = [k for k in sdm if not k.startswith("sdm:")]
  if bad:
    raise ValueError(f"the sdm block holds keys outside the sdm: namespace: {', '.join(bad)} (build it with describe())")
  return check_block(sdm, version, required)


def _add_ext(doc: dict, *names_or_uris: str) -> None:
  ext = doc.setdefault("stac_extensions", [])
  for n in names_or_uris:
    uri = EXT.get(n, n)
    if uri not in ext:
      ext.append(uri)


def add_file_info(obj: dict, base_dir: str | Path, cache: dict | None = None) -> dict:
  """add `file:size` and `file:checksum` (sha2-256 multihash) to every asset whose href is a relative path that
  exists under `base_dir`, and declare the file extension. Returns `obj`, changed in place."""
  touched = False
  for a in (obj.get("assets") or {}).values():
    if has_scheme(a["href"]):
      continue
    p = (Path(base_dir) / a["href"]).resolve()
    if p.is_file():
      a["file:size"] = p.stat().st_size
      a["file:checksum"] = multihash_sha256(p, cache)
      touched = True
  if touched:
    _add_ext(obj, "file")
  return obj


def _file_fields(path: Path, checksum: bool) -> dict[str, Any]:
  return {"file:size": path.stat().st_size, "file:checksum": multihash_sha256(path)} if checksum else {}


def _base_item(id: str, bbox: Sequence[float], geometry: Mapping | None, props: dict, sdm_version: str,
               collection: str | None) -> dict:
  item = {
    "type": "Feature", "stac_version": STAC_VERSION,
    "stac_extensions": [_spec.identifier(f"sdm-{sdm_version}")],
    "id": id, "bbox": [float(v) for v in bbox], "geometry": dict(geometry) if geometry else bbox_polygon(list(bbox)),
    "properties": props, "links": [], "assets": {},
  }
  if collection:
    item["collection"] = collection
  return item


# ---- an Item around a raster ----

def item_from_raster(path: str | Path, sdm: Mapping[str, Any], *, id: str | None = None, href: str | None = None,
                     datetime: str | None = None, start_datetime: str | None = None, end_datetime: str | None = None,
                     title: str | None = None, description: str | None = None, collection: str | None = None,
                     asset_key: str = "data", asset_title: str | None = None, roles: Sequence[str] = ("data",),
                     unit: str | None = None, web_mercator: str | Path | bool | None = None,
                     asset_sdm: Mapping[str, Any] | None = None, properties: Mapping[str, Any] | None = None,
                     checksum: bool = True, buckets: int = 32, sdm_version: str = "1.1.0") -> dict:
  """a STAC 1.1 Item around a Cloud-Optimized GeoTIFF, with what a client needs read from the file.

  From the raster: `bbox` and `geometry` (its bounds in EPSG:4326), `proj:code`, `proj:shape`, `proj:transform`,
  and per band `raster:bands` `data_type`, `nodata`, `statistics` (minimum, maximum, mean, stddev, valid_percent)
  and a 32-bucket `histogram`, all from the full-resolution pixels; `file:size` and `file:checksum`.

  Args:
    path: the COG on disk (write it with `to_cog`).
    sdm: the `sdm:` block of the Item's properties (`describe(...)`).
    id: the Item id (default: the file stem).
    href: the asset href to write (default `./<file name>`: the file sits beside the Item JSON).
    datetime: the instant of core STAC `datetime`; give it, or both ends of the observation window below.
    start_datetime: the start of the observation window of core STAC (with `end_datetime`).
    end_datetime: the end of the observation window.
    web_mercator: the EPSG:3857 copy to add as asset `<asset_key>_3857` with roles data + visual: its path, or True
      for `<stem>_3857.tif` beside `path` (what `to_cog` writes).
    asset_sdm: `sdm:` fields of the asset itself (`describe_asset(...)`).
    properties: other properties to add (your own namespace, other extensions).

  Raises:
    ValueError: the file is not a valid COG, or has no CRS.
  """
  rasterio = need("rasterio", "convert", "item_from_raster")
  need("rasterio.warp", "convert", "item_from_raster")
  from . import convert
  path = Path(path)
  ok, errors, _ = convert.cog_report(path)
  if not ok:
    raise ValueError(f"{path}: not a valid Cloud-Optimized GeoTIFF ({'; '.join(errors)}); write it with to_cog()")
  with rasterio.open(path) as ds:
    if ds.crs is None:
      raise ValueError(f"{path}: the raster has no CRS")
    code = convert.projection_code(ds, default=None)
    w, s, e, n = rasterio.warp.transform_bounds(ds.crs, "EPSG:4326", *ds.bounds, densify_pts=21)
    shape, transform = [ds.height, ds.width], list(ds.transform)[:6]
    res = abs(ds.res[0])
    proj_extra = {} if code else {"proj:wkt2": ds.crs.to_wkt()}
  bbox = [max(w, -180.0), max(s, -90.0), min(e, 180.0), min(n, 90.0)]
  bands = []
  for info, summary in zip(convert.file_bands(path), convert.band_summaries(path, buckets, allow_web_mercator=True)):
    b: dict[str, Any] = dict(info)
    if unit:
      b["unit"] = unit
    b["spatial_resolution"] = res
    if summary is None:
      b["statistics"] = {"valid_percent": 0.0}
    else:
      b["statistics"], b["histogram"] = summary["statistics"], summary["histogram"]
    bands.append(b)
  proj = {"proj:code": code, **proj_extra, "proj:shape": shape, "proj:transform": transform}
  props = {**_datetimes(datetime, start_datetime, end_datetime)}
  props.update({k: v for k, v in (("title", title), ("description", description)) if v})
  props.update(_check_sdm(sdm, sdm_version))
  props.update(proj)
  props.update(properties or {})
  item = _base_item(id or path.stem, bbox, None, props, sdm_version, collection)
  asset = {"href": href or f"./{path.name}", "type": COG_T, "roles": list(roles),
           **({"title": asset_title} if asset_title else {}), **proj, "raster:bands": bands,
           **_file_fields(path, checksum), **_check_sdm(asset_sdm or {}, sdm_version, required=False)}
  item["assets"][asset_key] = asset
  _add_ext(item, "projection", "raster", *(("file",) if checksum else ()))
  if web_mercator:
    copy_path = path.with_name(f"{path.stem}{convert.COPY_SUFFIX}{path.suffix}") if web_mercator is True \
      else Path(web_mercator)
    if not copy_path.is_file():
      raise FileNotFoundError(f"{copy_path}: no EPSG:3857 copy (to_cog(web_mercator=True) writes it)")
    with rasterio.open(copy_path) as ds:
      c_shape, c_transform, c_code = [ds.height, ds.width], list(ds.transform)[:6], convert.projection_code(ds, None)
    if c_code != convert.WEB_MERCATOR:
      raise ValueError(f"{copy_path}: its CRS is {c_code}, not {convert.WEB_MERCATOR}")
    item["assets"][f"{asset_key}{convert.COPY_SUFFIX}"] = {
      "href": convert.copy_href(asset["href"]) if web_mercator is True else f"./{copy_path.name}", "type": COG_T,
      "roles": list(dict.fromkeys([*roles, "visual"])),
      "title": f"{asset_title or 'surface'} (web mercator copy, for display)",
      "proj:code": c_code, "proj:shape": c_shape, "proj:transform": c_transform,
      "raster:bands": copy.deepcopy(bands), **_file_fields(copy_path, checksum)}
  return item


# ---- an Item around a table ----

def _geoparquet_info(path: Path) -> dict[str, Any] | None:
  pq = need("pyarrow.parquet", "convert", "item_from_table")
  md = pq.read_metadata(path).metadata or {}
  if b"geo" not in md:
    return None
  geo = json.loads(md[b"geo"])
  col = geo.get("primary_column")
  return {"primary": col, "bbox": (geo.get("columns", {}).get(col) or {}).get("bbox"),
          "crs": (geo.get("columns", {}).get(col) or {}).get("crs")}


def item_from_table(path: str | Path, sdm: Mapping[str, Any], *, id: str | None = None, href: str | None = None,
                    bbox: Sequence[float] | None = None, geometry: Mapping | None = None,
                    spatial_key: Mapping[str, Any] | None = None, value_column: Any = None,
                    pmtiles: str | Path | None = None,
                    pmtiles_href: str | None = None, pmtiles_layers: Sequence[str] | None = None,
                    datetime: str | None = None, start_datetime: str | None = None, end_datetime: str | None = None,
                    title: str | None = None, description: str | None = None, collection: str | None = None,
                    asset_key: str = "data", asset_title: str | None = None, roles: Sequence[str] = ("data",),
                    column_descriptions: Mapping[str, str] | None = None,
                    asset_sdm: Mapping[str, Any] | None = None, properties: Mapping[str, Any] | None = None,
                    checksum: bool = True, sdm_version: str = "1.1.0") -> dict:
  """a STAC 1.1 Item around a Parquet table: polygons as GeoParquet (optionally with PMTiles for display), or a
  table keyed to geometry that exists elsewhere.

  From the file: `table:columns` (name and type of every column) and `table:row_count` from the footer;
  `table:primary_geometry` and the Item `bbox` from the GeoParquet metadata; `file:size` and `file:checksum`.

  Args:
    path: the Parquet file (`polygons_to_geoparquet` or `keyed_table` writes it).
    spatial_key: the `sdm:spatial_key` of a keyed table (the `"sdm:spatial_key"` that `keyed_table` returns). A
      keyed table has no geometry, so `bbox` is then required: the extent of the cells or places.
    value_column: the column that holds the value: `sdm:value_column` of the asset (stac-sdm 1.1.0). Several
      entries (see `describe.value_columns`, or the `"value_columns"` that `keyed_table` returns) list the file once
      per column, as the specification asks: the first is the asset `asset_key`, each further one an asset
      `<asset_key>_<column>` with the same href, a data asset or, with `uncertainty_type`, an uncertainty asset with
      `sdm:uncertainty_type`, `sdm:of` (the asset of its data column) and `sdm:uncertainty_level` when given.
    pmtiles: the PMTiles file for display; adds an asset `pmtiles` (role visual) and a web-map-links `pmtiles` link.
    column_descriptions: column name -> description, for `table:columns`.

  Raises:
    ValueError: GeoParquet whose geometry is not in EPSG:4326 / CRS84; a keyed table that has a geometry column;
      neither GeoParquet nor a spatial key; a keyed table with no bbox; a value column the file does not have.
  """
  pq = need("pyarrow.parquet", "convert", "item_from_table")
  from . import convert
  path = Path(path)
  geo = _geoparquet_info(path)
  cols = convert.parquet_columns(path)
  for c in cols:
    if column_descriptions and c["name"] in column_descriptions:
      c["description"] = column_descriptions[c["name"]]
  table: dict[str, Any] = {"table:columns": cols, "table:row_count": pq.read_metadata(path).num_rows}
  asset_block = dict(asset_sdm or {})
  if spatial_key is not None:
    if geo is not None:
      raise ValueError(f"{path}: a keyed table has no geometry column, and this file carries GeoParquet metadata")
    if spatial_key.get("column") not in [c["name"] for c in cols]:
      raise ValueError(f"{path}: sdm:spatial_key.column {spatial_key.get('column')!r} is not a column of the file")
    if bbox is None:
      raise ValueError("a keyed table has no geometry to take the Item bbox from: give bbox, the extent of its cells")
    asset_block["sdm:spatial_key"] = dict(spatial_key)
  elif geo is None:
    raise ValueError(f"{path}: plain Parquet with no geometry: say which column holds the cell or place identifier "
                     "(spatial_key=..., see keyed_table)")
  else:
    crs = geo["crs"]
    crs_id = (crs or {}).get("id") if isinstance(crs, Mapping) else None
    if crs is not None and (crs_id or {}).get("code") not in (4326, "CRS84", 4979):
      raise ValueError(f"{path}: the geometry column is not in EPSG:4326 (write it with polygons_to_geoparquet)")
    table["table:primary_geometry"] = geo["primary"]
    bbox = bbox or geo["bbox"]
    if bbox is None:
      raise ValueError(f"{path}: the GeoParquet metadata has no bbox: give bbox")
  props = {**_datetimes(datetime, start_datetime, end_datetime)}
  props.update({k: v for k, v in (("title", title), ("description", description)) if v})
  props.update(_check_sdm(sdm, sdm_version))
  props.update(properties or {})
  item = _base_item(id or path.stem, bbox, geometry, props, sdm_version, collection)
  values = []
  if value_column is not None:
    from .describe import describe_asset, value_columns
    reserved = [spatial_key["column"]] if spatial_key is not None else [geo["primary"], "bbox"]
    values = value_columns(value_column, [c["name"] for c in cols], reserved)
    asset_block["sdm:value_column"] = values[0]["column"]
  item["assets"][asset_key] = {"href": href or f"./{path.name}", "type": PARQUET_T, "roles": list(roles),
                               **({"title": asset_title} if asset_title else {}), **table,
                               **_file_fields(path, checksum), **_check_sdm(asset_block, sdm_version, required=False)}
  # one table, several value columns: the file is listed once per column, each asset naming its own
  keys = {values[0]["column"]: asset_key} if values else {}
  for v in values[1:]:
    key = v.get("key") or f"{asset_key}_{v['column']}"
    if key in item["assets"]:
      raise ValueError(f"value_column {v['column']!r}: the asset key {key!r} is taken: give another `key`")
    keys[v["column"]] = key
    kind = v.get("uncertainty_type")
    of = keys[v.get("of") or values[0]["column"]] if kind else None
    item["assets"][key] = {
      "href": href or f"./{path.name}", "type": PARQUET_T, "roles": ["uncertainty" if kind else "data"],
      "title": v.get("title") or f"{v['column']}: a column of the same file as the asset {of or asset_key}",
      **describe_asset(value_column=v["column"], uncertainty_type=kind, uncertainty_level=v.get("uncertainty_level"),
                       of=of, spatial_key=spatial_key, version=sdm_version)}
  _add_ext(item, "table", *(("file",) if checksum else ()))
  if pmtiles is not None:
    pm = Path(pmtiles)
    pm_href = pmtiles_href or f"./{pm.name}"
    item["assets"]["pmtiles"] = {"href": pm_href, "type": PMTILES_T, "roles": ["visual"],
                                 "title": "vector tiles for display", **_file_fields(pm, checksum)}
    item["links"].append({"rel": "pmtiles", "href": pm_href, "type": PMTILES_T,
                          **({"pmtiles:layers": list(pmtiles_layers)} if pmtiles_layers else {})})
    _add_ext(item, "web_map")
  return item


# ---- Collection and Catalog ----

def _interval(items: Iterable[Mapping]) -> list[str | None]:
  starts, ends = [], []
  for it in items:
    p = it.get("properties", {})
    starts.append(p.get("start_datetime") or p.get("datetime"))
    ends.append(p.get("end_datetime") or p.get("datetime"))
  starts, ends = [s for s in starts if s], [e for e in ends if e]
  return [min(starts) if starts else None, max(ends) if ends else None]


def summarize(items: Sequence[Mapping], fields: Sequence[str] = REQUIRED_SDM + ["sdm:value_unit", "sdm:season",
                                                                                "sdm:month"]) -> dict[str, list]:
  """Collection `summaries` of `sdm:` fields: the distinct scalar values of each field over the Items' properties
  and assets, in first-seen order; a field no Item gives is left out."""
  out: dict[str, list] = {}
  for f in fields:
    seen: list = []
    for it in items:
      for src in [it.get("properties", {})] + list((it.get("assets") or {}).values()):
        v = src.get(f)
        if v is not None and not isinstance(v, (dict, list)) and v not in seen:
          seen.append(v)
    if seen:
      out[f] = seen
  return out


def collection(id: str, description: str, items: Sequence[Mapping] = (), *, title: str | None = None,
               license: str = "other", sdm: Mapping[str, Any] | None = None, bbox: Sequence[float] | None = None,
               interval: Sequence[str | None] | None = None, providers: Sequence[Mapping] | None = None,
               keywords: Sequence[str] | None = None, summaries: Mapping[str, Any] | None = None,
               item_assets: Mapping[str, Mapping] | None = None, assets: Mapping[str, Mapping] | None = None,
               links: Sequence[Mapping] | None = None, version: str | None = None,
               extra: Mapping[str, Any] | None = None, sdm_version: str = "1.1.0") -> dict:
  """a STAC 1.1 Collection of SDM Items.

  The spatial and temporal extent and the `sdm:` summaries are computed from `items` unless given. `sdm` is the
  top-level block of a single-method dataset (`describe(...)`, all four required fields); leave it out for a
  Collection that mixes models and let the summaries speak. A Collection that declares the SDM extension must carry
  an `sdm:` field somewhere, so one with neither `sdm` nor summaries is refused.
  """
  items = list(items)
  if bbox is None:
    if not items:
      raise ValueError("give bbox, or the items to compute the extent from")
    boxes = [it["bbox"] for it in items]
    bbox = [min(b[0] for b in boxes), min(b[1] for b in boxes), max(b[2] for b in boxes), max(b[3] for b in boxes)]
  interval = list(interval) if interval is not None else _interval(items)
  sums = dict(summaries) if summaries is not None else summarize(items)
  coll: dict[str, Any] = {
    "type": "Collection", "stac_version": STAC_VERSION,
    "stac_extensions": [_spec.identifier(f"sdm-{sdm_version}")],
    "id": id, **({"title": title} if title else {}), "description": description, "license": license,
    "extent": {"spatial": {"bbox": [[float(v) for v in bbox]]}, "temporal": {"interval": [interval]}},
  }
  if keywords:
    coll["keywords"] = list(keywords)
  if providers:
    coll["providers"] = [dict(p) for p in providers]
  if version:
    coll["version"] = version
    _add_ext(coll, "version")
  if sdm:
    coll.update(_check_sdm(sdm, sdm_version))
  if sums:
    coll["summaries"] = sums
  if item_assets:
    coll["item_assets"] = {k: dict(v) for k, v in item_assets.items()}
  if assets:
    coll["assets"] = {k: dict(v) for k, v in assets.items()}
  coll.update(extra or {})
  if not sdm and not any(k.startswith("sdm:") for k in sums):
    raise ValueError("a Collection that declares the SDM extension needs sdm: fields: give sdm=describe(...), or "
                     "items (or summaries) that carry them")
  coll["links"] = [dict(l) for l in links or []]
  return coll


def catalog(id: str, description: str, *, title: str | None = None, links: Sequence[Mapping] | None = None,
            extra: Mapping[str, Any] | None = None) -> dict:
  """a STAC 1.1 Catalog: the root of a node. `write_catalog` adds the `child` links."""
  return {"type": "Catalog", "stac_version": STAC_VERSION, "id": id, **({"title": title} if title else {}),
          "description": description, **(extra or {}), "links": [dict(l) for l in links or []]}


def _set_link(doc: dict, rel: str, href: str, type_: str, title: str | None = None, unique: bool = True) -> None:
  link = {"rel": rel, "href": href, "type": type_, **({"title": title} if title else {})}
  links = doc.setdefault("links", [])
  if unique:
    links[:] = [l for l in links if l.get("rel") != rel]
  elif any(l.get("rel") == rel and l.get("href") == href for l in links):
    return
  links.append(link)


def write_collection(coll: dict, items: Sequence[dict], dir: str | Path, *, root: str | None = "../catalog.json",
                     file_info: bool = True, index: bool = True) -> Path:
  """write a Collection and its Items under `dir` (`collection.json`, `items/<id>.json`) with relative `root`,
  `parent`, `collection`, `item` and `self`-free links (a static catalog that can be moved), `file:size` and
  `file:checksum` for the assets found beside the Items, and the item index. Returns the path of collection.json."""
  dir = Path(dir)
  coll = copy.deepcopy(coll)
  coll["links"] = [l for l in coll.get("links", []) if l.get("rel") not in ("item", "root", "parent", "self")]
  if root:
    _set_link(coll, "root", root, JSON_T)
    _set_link(coll, "parent", root, JSON_T)
  cache: dict = {}
  for it in items:
    it = copy.deepcopy(it)
    it["collection"] = coll["id"]
    it["links"] = [l for l in it.get("links", []) if l.get("rel") not in ("root", "parent", "collection", "self")]
    if root:
      _set_link(it, "root", "../" + root if not has_scheme(root) else root, JSON_T)
    _set_link(it, "parent", "../collection.json", JSON_T)
    _set_link(it, "collection", "../collection.json", JSON_T)
    if file_info:
      add_file_info(it, dir / "items", cache)
    write_json(dir / "items" / f"{it['id']}.json", it)
    _set_link(coll, "item", f"./items/{it['id']}.json", GEOJSON_T, it.get("properties", {}).get("title"), unique=False)
  if file_info and coll.get("assets"):
    add_file_info(coll, dir, cache)
  path = write_json(dir / "collection.json", coll)
  if index and items:
    write_item_index(dir)
  return path


def write_catalog(cat: dict, dir: str | Path, collections: Mapping[str, tuple[dict, Sequence[dict]]] | None = None,
                  *, children: Sequence[Mapping] | None = None, file_info: bool = True, index: bool = True) -> Path:
  """write a root `catalog.json` under `dir` with a `child` link to each Collection, and each Collection with its
  Items in a folder named by its id. `collections` maps id -> (collection, items); `children` adds `child` links
  to Collections kept elsewhere (`{"href", "title"}`: "index, do not move"). Returns the path of catalog.json."""
  dir = Path(dir)
  cat = copy.deepcopy(cat)
  cat["links"] = [l for l in cat.get("links", []) if l.get("rel") not in ("child", "root", "self")]
  _set_link(cat, "root", "./catalog.json", JSON_T)
  for cid, (coll, items) in (collections or {}).items():
    if coll["id"] != cid:
      raise ValueError(f"collection id {coll['id']!r} is filed under {cid!r}")
    write_collection(coll, items, dir / cid, file_info=file_info, index=index)
    _set_link(cat, "child", f"./{cid}/collection.json", JSON_T, coll.get("title"), unique=False)
  for c in children or []:
    _set_link(cat, "child", c["href"], JSON_T, c.get("title"), unique=False)
  return write_json(dir / "catalog.json", cat)


# ---- the one-file item index ----

def _wkb(geom: Mapping[str, Any]) -> bytes:
  """a GeoJSON geometry as little-endian WKB (2D or 3D coordinates)."""
  t, c = geom["type"], geom.get("coordinates")
  codes = {"Point": 1, "LineString": 2, "Polygon": 3, "MultiPoint": 4, "MultiLineString": 5, "MultiPolygon": 6,
           "GeometryCollection": 7}

  def dims(x) -> int:
    while isinstance(x, (list, tuple)) and x and isinstance(x[0], (list, tuple)):
      x = x[0]
    return 3 if isinstance(x, (list, tuple)) and len(x) >= 3 else 2

  d = dims(c) if t != "GeometryCollection" else 2
  head = struct.pack("<BI", 1, codes[t] + (1000 if d == 3 else 0))
  pt = lambda p: struct.pack(f"<{d}d", *[float(v) for v in p[:d]])
  line = lambda l: struct.pack("<I", len(l)) + b"".join(pt(p) for p in l)
  poly = lambda rings: struct.pack("<I", len(rings)) + b"".join(line(r) for r in rings)
  if t == "Point":
    return head + pt(c)
  if t == "LineString":
    return head + line(c)
  if t == "Polygon":
    return head + poly(c)
  if t == "GeometryCollection":
    return head + struct.pack("<I", len(geom["geometries"])) + b"".join(_wkb(g) for g in geom["geometries"])
  part = {"MultiPoint": "Point", "MultiLineString": "LineString", "MultiPolygon": "Polygon"}[t]
  return head + struct.pack("<I", len(c)) + b"".join(_wkb({"type": part, "coordinates": x}) for x in c)


def _unwkb(data: bytes, pos: int = 0) -> tuple[dict[str, Any], int]:
  """(GeoJSON geometry, next position) of WKB bytes (either byte order; ISO Z codes and the EWKB Z flag)."""
  e = "<" if data[pos] == 1 else ">"
  code, = struct.unpack_from(e + "I", data, pos + 1)
  pos += 5
  d = 3 if (code & 0x80000000) or 1000 <= (code & 0xFFFF) < 2000 else 2
  if code & 0x20000000:   # EWKB SRID
    pos += 4
  kind = (code & 0xFFFF) % 1000
  names = {1: "Point", 2: "LineString", 3: "Polygon", 4: "MultiPoint", 5: "MultiLineString", 6: "MultiPolygon",
           7: "GeometryCollection"}

  def pt(p):
    return list(struct.unpack_from(f"{e}{d}d", data, p)), p + 8 * d

  def line(p):
    n, = struct.unpack_from(e + "I", data, p)
    p += 4
    out = []
    for _ in range(n):
      c, p = pt(p)
      out.append(c)
    return out, p

  def poly(p):
    n, = struct.unpack_from(e + "I", data, p)
    p += 4
    out = []
    for _ in range(n):
      r, p = line(p)
      out.append(r)
    return out, p

  if kind == 1:
    c, pos = pt(pos)
  elif kind == 2:
    c, pos = line(pos)
  elif kind == 3:
    c, pos = poly(pos)
  else:
    n, = struct.unpack_from(e + "I", data, pos)
    pos += 4
    parts = []
    for _ in range(n):
      g, pos = _unwkb(data, pos)
      parts.append(g)
    if kind == 7:
      return {"type": names[kind], "geometries": parts}, pos
    c = [g["coordinates"] for g in parts]
  return {"type": names[kind], "coordinates": c}, pos


def _unify(values: list) -> list:
  """make a column Arrow can type without changing what the values mean to the SDM schema: where entries mix plain
  names and objects with a `name` (`sdm:predictors`), names become `{"name": ...}`; where a leaf mixes numbers and
  strings (`depth`, authority identifiers), numbers become strings."""
  kinds = {type(v) for v in values if v is not None}
  if kinds and kinds <= {dict}:
    keys = list(dict.fromkeys(k for v in values if v is not None for k in v))
    cols = {k: _unify([v.get(k) if v is not None else None for v in values]) for k in keys}
    return [None if v is None else {k: cols[k][i] for k in keys if k in v} for i, v in enumerate(values)]
  if kinds and kinds <= {list}:
    flat = _unify([x for v in values if v is not None for x in v])
    it = iter(flat)
    return [None if v is None else [next(it) for _ in v] for v in values]
  if kinds == {str, dict} and all("name" in v for v in values if isinstance(v, dict)):
    return _unify([{"name": v} if isinstance(v, str) else v for v in values])
  if str in kinds and kinds <= {str, int, float}:
    return [v if v is None or isinstance(v, str) else (str(int(v)) if float(v).is_integer() else str(v))
            for v in values]
  return values


def unify_items(items: Sequence[Mapping]) -> tuple[list[dict], list[str]]:
  """(items, changed property names): the Items with the properties that mix types across or within Items brought
  to one type (`_unify`), so they fit one Arrow schema. An Item whose properties already agree is returned as is."""
  items = [copy.deepcopy(dict(it)) for it in items]
  changed = []
  names = list(dict.fromkeys(k for it in items for k in it.get("properties", {})))
  for k in names:
    col = [it.get("properties", {}).get(k) for it in items]
    new = _unify(col)
    if new != col:
      changed.append(k)
      for it, v in zip(items, new):
        if k in it.get("properties", {}):
          it["properties"][k] = v
  return items, changed


def _to_timestamp(v: Any):
  if not isinstance(v, str):
    return None
  try:
    t = dt.datetime.fromisoformat(v.replace("Z", "+00:00"))
  except ValueError:
    return None
  return t if t.tzinfo else t.replace(tzinfo=dt.timezone.utc)


def _native_table(items: Sequence[Mapping]):
  """the Items as an Arrow table with the columns of the stac-geoparquet specification: the top-level fields, `bbox`
  as a struct, `geometry` as WKB, the properties as columns, the time fields as UTC timestamps. A property column
  Arrow still cannot type is stored as JSON text and named in the returned list."""
  pa = need("pyarrow", "harvest", "write_item_index")
  cols: dict[str, Any] = {}
  json_cols: list[str] = []
  n = len(items)

  def arr(name: str, values: list, typ=None):
    try:
      cols[name] = pa.array(values, type=typ)
    except (pa.ArrowInvalid, pa.ArrowTypeError, pa.ArrowNotImplementedError):
      cols[name] = pa.array([None if v is None else json.dumps(v, ensure_ascii=False) for v in values], pa.string())
      json_cols.append(name)

  for k in ("type", "stac_version", "id", "collection"):
    arr(k, [it.get(k) for it in items], pa.string())
  arr("stac_extensions", [it.get("stac_extensions") for it in items], pa.list_(pa.string()))
  box = pa.struct([(f, pa.float64()) for f in ("xmin", "ymin", "xmax", "ymax")])
  boxes = []
  for it in items:
    b = it.get("bbox")
    b = b if b is None or len(b) == 4 else [b[0], b[1], b[3], b[4]]
    boxes.append(None if b is None else dict(zip(("xmin", "ymin", "xmax", "ymax"), map(float, b))))
  cols["bbox"] = pa.array(boxes, box)
  cols["geometry"] = pa.array([_wkb(it["geometry"]) if it.get("geometry") else None for it in items], pa.binary())
  arr("links", [it.get("links") for it in items])
  arr("assets", [it.get("assets") for it in items])
  for k in dict.fromkeys(k for it in items for k in it.get("properties", {})):
    vals = [it.get("properties", {}).get(k) for it in items]
    if k in TIME_COLUMNS:
      cols[k] = pa.array([_to_timestamp(v) for v in vals], pa.timestamp("us", tz="UTC"))
    elif k in TOP_LEVEL:
      raise ValueError(f"an Item property is named {k!r}, the name of a top-level field")
    else:
      arr(k, vals)
  assert all(len(c) == n for c in cols.values())
  return pa.table(cols), json_cols


def _collection_items(collection_dir: Path, coll: Mapping) -> list[tuple[Path, dict]]:
  paths = [collection_dir / l["href"] for l in coll.get("links", [])
           if l.get("rel") == "item" and isinstance(l.get("href"), str) and not has_scheme(l["href"])]
  if not paths:
    paths = sorted((collection_dir / "items").glob("*.json"))
  return [(p, read_json(p)) for p in paths if p.is_file()]


def write_item_index(collection_dir: str | Path, *, engine: str = "auto", register: bool = True) -> dict[str, Any]:
  """write `items.parquet`, every Item of a Collection in one file (the stac-geoparquet layout), and register it in
  `collection.json` as the asset `items` with media type `application/vnd.apache.parquet` and role
  `collection-mirror`, so a harvester reads one file instead of one per Item.

  The Items are those of the Collection's `item` links (else `items/*.json`), exactly as written: a relative href
  inside an Item stays relative to that Item's own file. Parquet has one type per column, so properties that mix
  types across Items are first brought to one type in the index only (`unify_items`; the Item files are not
  touched). The table is written with stac-geoparquet when it is installed, else with pyarrow in the same columns.

  Args:
    engine: `auto`, `stac-geoparquet` or `pyarrow`.
    register: add the asset to `collection.json` (with `file:size` and `file:checksum`).

  Returns:
    `{"path", "items", "engine", "unified": [property names], "json_columns": [...]}`.
  """
  collection_dir = Path(collection_dir)
  coll_path = collection_dir / "collection.json"
  coll = read_json(coll_path)
  found = _collection_items(collection_dir, coll)
  if not found:
    raise ValueError(f"{collection_dir}: the Collection has no Items to index")
  out = collection_dir / INDEX_NAME
  info = write_index_file([it for _, it in found], coll, out, engine)
  if register:
    assets = coll.setdefault("assets", {})
    assets[INDEX_KEY] = {"href": f"./{INDEX_NAME}", "type": PARQUET_T, "roles": [INDEX_ROLE],
                         "title": "Item index (stac-geoparquet)", "file:size": out.stat().st_size,
                         "file:checksum": multihash_sha256(out)}
    _add_ext(coll, "file")
    write_json(coll_path, coll)
  return {"path": out, **info}


def write_index_file(items: Sequence[Mapping], coll: Mapping, out: str | Path, engine: str = "auto") -> dict[str, Any]:
  """write the Items given, of the Collection `coll`, as an item index at `out` (what `write_item_index` does for
  the Items of a folder; `publish(base_url=...)` uses it to write the index of the Items as published). Returns
  `{"items", "engine", "unified", "json_columns"}`."""
  pq = need("pyarrow.parquet", "harvest", "the item index (items.parquet)")
  pa = need("pyarrow", "harvest", "the item index (items.parquet)")
  if engine not in ("auto", "stac-geoparquet", "pyarrow"):
    raise ValueError(f"engine {engine!r}: use auto, stac-geoparquet or pyarrow")
  ids = [it["id"] for it in items]
  if len(set(ids)) != len(ids):
    raise ValueError("item index: duplicate item ids")
  items, unified = unify_items(list(items))
  out = Path(out)
  tmp = out.with_name(out.name + ".part")
  used, json_cols = "pyarrow", []
  if engine == "stac-geoparquet" or (engine == "auto" and have("stac_geoparquet")):
    sa = need("stac_geoparquet.arrow", "all", "write_item_index(engine='stac-geoparquet')")
    try:
      table = pa.Table.from_batches(list(sa.parse_stac_items_to_arrow(items)))
      sa.to_parquet(table, tmp, collections={coll["id"]: {k: v for k, v in coll.items() if k != "links"}})
      used = "stac-geoparquet"
    except Exception:
      # stac-geoparquet cannot write every valid set of Items (a null geometry, properties whose types still differ):
      # the pyarrow writer below can, in the same columns
      if engine == "stac-geoparquet":
        raise
  if used == "pyarrow":
    table, json_cols = _native_table(items)
    geo = {"version": "1.1.0", "primary_column": "geometry",
           "columns": {"geometry": {"encoding": "WKB", "geometry_types": [],
                                    "covering": {"bbox": {k: ["bbox", k] for k in ("xmin", "ymin", "xmax", "ymax")}}}}}
    meta = {b"geo": json.dumps(geo).encode(),
            b"stac-geoparquet": json.dumps({"version": "1.0.0", "collections": {
              coll["id"]: {k: v for k, v in coll.items() if k != "links"}}}).encode(),
            b"stacsdm4py:json_columns": json.dumps(json_cols).encode()}
    pq.write_table(table.replace_schema_metadata(meta), tmp, compression="zstd")
  os.replace(tmp, out)
  return {"items": len(items), "engine": used, "unified": unified, "json_columns": json_cols}


def denull(value: Any, _top: bool = True) -> Any:
  """an Item read back from a columnar file, with the keys the file invented removed: a Parquet column gives every
  row a value, so an Item gets `null` for each field any other Item has. Null-valued keys of objects are dropped
  (nulls inside arrays stay: `sdm:env_datetime` may be `[start, null]`), and `properties.datetime`, which STAC
  requires even when null, is kept."""
  if isinstance(value, dict):
    out = {k: denull(v, False) for k, v in value.items() if v is not None}
    if _top and out.get("type") == "Feature":
      out.setdefault("properties", {}).setdefault("datetime", None)
      out.setdefault("geometry", None)
    return out
  if isinstance(value, list):
    return [denull(v, False) for v in value]
  return value


def _rfc3339(v: Any) -> Any:
  if isinstance(v, dt.datetime):
    v = v.astimezone(dt.timezone.utc)
    s = v.strftime("%Y-%m-%dT%H:%M:%S")
    return s + (f".{v.microsecond:06d}".rstrip("0") if v.microsecond else "") + "Z"
  return v


def read_item_index(path: str | Path) -> list[dict]:
  """the Items of an item index (`items.parquet`, a path or an open file), each a plain dict with the invented nulls
  removed (`denull`). Read with stac-geoparquet when installed and the file was written by it, else with pyarrow."""
  pq = need("pyarrow.parquet", "harvest", "read_item_index")
  table = pq.read_table(path)
  meta = table.schema.metadata or {}
  json_cols = json.loads(meta.get(b"stacsdm4py:json_columns", b"[]"))
  items = None
  if not json_cols and have("stac_geoparquet"):
    import stac_geoparquet.arrow as sa
    try:
      items = [denull(it) for it in sa.stac_table_to_items(table)]
    except Exception:   # e.g. a null geometry, which it cannot read: the rows are read with pyarrow below
      items = None
  if items is not None:
    for it in items:   # timestamps come back with six fractional digits: written as RFC 3339 without needless zeros
      for k in TIME_COLUMNS:
        v = it["properties"].get(k)
        if isinstance(v, str):
          it["properties"][k] = re.sub(r"\.(\d*?)0+(Z|[+-]\d\d:\d\d)$", lambda m: ("." + m.group(1) if m.group(1)
                                                                                     else "") + m.group(2), v)
    return items
  items = []
  for row in table.to_pylist():
    item: dict[str, Any] = {}
    props: dict[str, Any] = {}
    for k, v in row.items():
      if k in json_cols and isinstance(v, str):
        v = json.loads(v)
      if k == "bbox" and isinstance(v, dict):
        v = [v[f] for f in ("xmin", "ymin", "zmin", "xmax", "ymax", "zmax") if v.get(f) is not None]
      elif k == "geometry" and isinstance(v, (bytes, bytearray)):
        v = _unwkb(bytes(v))[0]
      elif k in TIME_COLUMNS:
        v = _rfc3339(v)
      (item if k in TOP_LEVEL else props)[k] = v
    item["properties"] = props
    items.append(denull(item))
  return items
