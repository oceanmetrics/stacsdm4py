"""assemble.py: Items around a COG or a table, Collections, Catalogs, and the one-file item index."""

import json

import geopandas as gpd
import numpy as np
import pandas as pd
import pyarrow.parquet as pq
import pytest
import rasterio
from rasterio.transform import from_origin
from shapely.geometry import box, shape

import stacsdm4py as s
from stacsdm4py import _spec, assemble, convert
from stacsdm4py._util import EXT, sha256_hex
from stacsdm4py.validate import validate

SDM = s.describe("probability", "gam", "Example Marine Institute", taxon="Gadus morhua")
WHEN = dict(datetime="2019-01-01T00:00:00Z")
H3_RES5 = ["85283473fffffff", "85283447fffffff", "8528340bfffffff"]


@pytest.fixture
def cog(tmp_path):
  """a small two-overview COG with a nodata block, and its EPSG:3857 copy when gdalwarp is there."""
  a = np.random.default_rng(1).random((600, 800)).astype("float32")
  a[:50, :50] = -9999
  src = tmp_path / "src.tif"
  with rasterio.open(src, "w", driver="GTiff", height=600, width=800, count=1, dtype="float32", crs="EPSG:4326",
                     transform=from_origin(-98, 31, 0.0225, 0.0217), nodata=-9999) as ds:
    ds.write(a, 1)
  return convert.to_cog(src, tmp_path / "cod" / "items" / "surface.tif", web_mercator=False)["cog"]


# ---- item_from_raster ----

def test_an_item_from_a_cog_carries_the_grid_the_band_summary_and_the_file_info(cog):
  item = s.item_from_raster(cog, SDM, id="cod", unit="probability", title="Cod", **WHEN)
  assert item["type"] == "Feature" and item["stac_version"] == "1.1.0" and item["id"] == "cod"
  assert item["stac_extensions"] == [_spec.SDM_1_1_0, EXT["projection"], EXT["raster"], EXT["file"]]
  assert item["bbox"] == pytest.approx([-98, 31 - 600 * 0.0217, -98 + 800 * 0.0225, 31])
  assert shape(item["geometry"]).bounds == pytest.approx(tuple(item["bbox"]))
  p = item["properties"]
  assert p["datetime"] == "2019-01-01T00:00:00Z" and p["title"] == "Cod" and p["sdm:method"] == "gam"
  a = item["assets"]["data"]
  assert a["href"] == "./surface.tif" and a["roles"] == ["data"] and "cloud-optimized" in a["type"]
  assert a["proj:code"] == "EPSG:4326" and a["proj:shape"] == [600, 800] and len(a["proj:transform"]) >= 6
  band = a["raster:bands"][0]
  assert band["nodata"] == -9999 and band["data_type"] == "float32" and band["unit"] == "probability"
  assert band["statistics"] == convert.band_summary(cog, 1)["statistics"]
  assert band["histogram"]["count"] == 32 and sum(band["histogram"]["buckets"]) == 600 * 800 - 2500
  assert a["file:size"] == cog.stat().st_size and a["file:checksum"] == "1220" + sha256_hex(cog.read_bytes())
  res = validate(item)
  assert res.ok and not res.skipped, res.summary()


def test_the_item_id_defaults_to_the_file_stem_and_the_href_can_be_given(cog):
  item = s.item_from_raster(cog, SDM, href="https://example.org/cod/surface.tif", collection="cod",
                            start_datetime="2000-01-01T00:00:00Z", end_datetime="2019-12-31T00:00:00Z",
                            checksum=False, properties={"sci:doi": "10.1234/example"})
  assert item["id"] == "surface" and item["collection"] == "cod"
  assert item["assets"]["data"]["href"] == "https://example.org/cod/surface.tif"
  assert "file:size" not in item["assets"]["data"] and EXT["file"] not in item["stac_extensions"]
  p = item["properties"]
  assert p["datetime"] is None and p["start_datetime"] == "2000-01-01T00:00:00Z" and p["sci:doi"] == "10.1234/example"


def test_an_item_needs_a_time_a_cog_and_an_sdm_block_of_sdm_fields_only(cog, tmp_path):
  with pytest.raises(ValueError, match="give datetime, or both start_datetime and end_datetime"):
    s.item_from_raster(cog, SDM)
  with pytest.raises(ValueError, match="outside the sdm: namespace: title"):
    s.item_from_raster(cog, {**SDM, "title": "x"}, **WHEN)
  with pytest.raises(s.DescribeError):
    s.item_from_raster(cog, {"sdm:method": "gam"}, **WHEN)
  with pytest.raises(ValueError, match="not a valid Cloud-Optimized GeoTIFF.*to_cog"):
    s.item_from_raster(tmp_path / "src.tif", SDM, **WHEN)


@pytest.mark.skipif(not convert.shutil.which("gdalwarp"), reason="needs the GDAL program gdalwarp")
def test_the_web_mercator_copy_is_a_second_asset_with_the_same_bands_and_its_own_grid(cog):
  convert.web_mercator_copy(cog, cog.with_name("surface_3857.tif"))
  item = s.item_from_raster(cog, SDM, web_mercator=True, asset_sdm=s.describe_asset(value_unit="probability"), **WHEN)
  a, b = item["assets"]["data"], item["assets"]["data_3857"]
  assert b["href"] == "./surface_3857.tif" and b["proj:code"] == "EPSG:3857" and "visual" in b["roles"]
  assert b["raster:bands"] == a["raster:bands"]   # the statistics of the original, not of the warped copy
  assert a["sdm:value_unit"] == "probability" and b["file:size"] != a["file:size"]
  assert validate(item).ok
  with pytest.raises(FileNotFoundError):
    s.item_from_raster(cog, SDM, web_mercator=cog.with_name("nope_3857.tif"), **WHEN)


# ---- item_from_table ----

def zones():
  return gpd.GeoDataFrame({"zone": [f"z{i}" for i in range(4)], "score": [0.1, 0.2, 0.3, 0.4]},
                          geometry=[box(x, 40, x + 1, 41) for x in (-70, -73, -72, -71)], crs="EPSG:4326")


def test_an_item_from_geoparquet_takes_the_bbox_and_columns_from_the_file(tmp_path):
  out = convert.polygons_to_geoparquet(zones(), tmp_path / "zones.parquet")
  (tmp_path / "zones.pmtiles").write_bytes(b"PMTiles\x03" + b"\0" * 120)
  item = s.item_from_table(out["path"], s.describe("range", "expert_range", "Example Agency"), id="zones",
                           pmtiles=tmp_path / "zones.pmtiles", pmtiles_layers=["zones"],
                           column_descriptions={"score": "range score 0-1"}, **WHEN)
  assert item["bbox"] == [-73.0, 40.0, -69.0, 41.0]
  a = item["assets"]["data"]
  assert a["type"] == "application/vnd.apache.parquet" and a["table:primary_geometry"] == "geometry"
  assert a["table:row_count"] == 4 and {"name": "score", "type": "float64", "description": "range score 0-1"} in \
    a["table:columns"]
  assert "sdm:spatial_key" not in a
  pm = item["assets"]["pmtiles"]
  assert pm["type"] == "application/vnd.pmtiles" and pm["roles"] == ["visual"]
  link = [l for l in item["links"] if l["rel"] == "pmtiles"][0]
  assert link["href"] == "./zones.pmtiles" and link["pmtiles:layers"] == ["zones"]
  assert EXT["table"] in item["stac_extensions"] and EXT["web_map"] in item["stac_extensions"]
  assert validate(item, core=False).ok


def test_a_table_asset_names_its_value_column(tmp_path):
  kt = convert.keyed_table(pd.DataFrame({"cell": H3_RES5, "density": [0.5, 1.5, 2.5]}), "cell", "h3",
                           value_column="density", dst=tmp_path / "density.parquet")
  sdm = s.describe("density", "density_surface_model", "Example Agency", value_unit="animals_km2")
  item = s.item_from_table(kt["path"], sdm, spatial_key=kt["sdm:spatial_key"], value_column=kt["sdm:value_column"],
                           bbox=[-123, 37, -121, 38], **WHEN)
  assert item["assets"]["data"]["sdm:value_column"] == "density" and list(item["assets"]) == ["data"]
  res = validate(item, core=False)
  assert res.ok and "value-column" not in [a.rule for a in res.advice]
  # without it the Item is valid, and advice asks for the column
  bare = s.item_from_table(kt["path"], sdm, spatial_key=kt["sdm:spatial_key"], bbox=[-123, 37, -121, 38], **WHEN)
  res = validate(bare, core=False)
  assert res.ok and [(a.rule, a.pointer) for a in res.advice if a.rule == "value-column"] == [
    ("value-column", "/assets/data")]
  # polygons
  out = convert.polygons_to_geoparquet(zones(), tmp_path / "zones.parquet", value_column="score")
  item = s.item_from_table(out["path"], s.describe("range", "expert_range", "Example Agency"),
                           value_column=out["value_columns"], **WHEN)
  assert item["assets"]["data"]["sdm:value_column"] == "score" and validate(item, core=False).ok
  for bad, says in (("nope", "nope is not a column of the table"), ("geometry", "holds the key or the geometry")):
    with pytest.raises(ValueError, match=says):
      s.item_from_table(out["path"], s.describe("range", "expert_range", "Example Agency"), value_column=bad, **WHEN)
  # the field is a 1.1.0 addition: a 1.0.0 Item cannot carry it
  with pytest.raises(Exception, match="sdm:value_column"):
    s.item_from_table(out["path"], s.describe("range", "expert_range", "Example Agency", version="1.0.0"),
                      value_column="score", sdm_version="1.0.0", **WHEN)


def test_a_table_with_a_value_and_its_interval_is_listed_once_per_column(tmp_path):
  """as the specification's examples/item-h3-zonal.json: a mean and the two bounds of its interval, one file."""
  df = pd.DataFrame({"cell": H3_RES5, "mean": [0.5, 1.5, 2.5], "lo": [0.1, 1.0, 2.0], "hi": [0.9, 2.0, 3.0],
                     "n": [3.0, 4.0, 5.0]})
  kt = convert.keyed_table(df, "cell", "h3", dst=tmp_path / "density.parquet", value_column=[
    "mean", {"column": "lo", "uncertainty_type": "ci_lower", "uncertainty_level": 0.95},
    {"column": "hi", "uncertainty_type": "ci_upper", "uncertainty_level": 0.95, "title": "upper bound, 95% CI"},
    {"column": "n", "key": "effort"}])
  sdm = s.describe("density", "density_surface_model", "Example Agency", value_unit="animals_km2")
  item = s.item_from_table(kt["path"], sdm, spatial_key=kt["sdm:spatial_key"], value_column=kt["value_columns"],
                           bbox=[-123, 37, -121, 38], **WHEN)
  assets = item["assets"]
  assert list(assets) == ["data", "data_lo", "data_hi", "effort"]
  assert len({a["href"] for a in assets.values()}) == 1 and {a["type"] for a in assets.values()} == {
    "application/vnd.apache.parquet"}
  assert assets["data"]["sdm:value_column"] == "mean" and assets["data"]["roles"] == ["data"]
  key = {"column": "cell", "scheme": "h3", "resolution": 5}
  lo = assets["data_lo"]
  assert {k: v for k, v in lo.items() if k.startswith("sdm:")} == {
    "sdm:uncertainty_type": "ci_lower", "sdm:uncertainty_level": 0.95, "sdm:of": "data", "sdm:value_column": "lo",
    "sdm:spatial_key": key}
  assert lo["roles"] == ["uncertainty"] and "a column of the same file" in lo["title"]
  assert assets["data_hi"]["title"] == "upper bound, 95% CI" and assets["data_hi"]["sdm:uncertainty_type"] == "ci_upper"
  assert assets["effort"]["roles"] == ["data"] and assets["effort"]["sdm:value_column"] == "n"
  assert "sdm:of" not in assets["effort"] and "table:columns" in assets["data"]
  res = validate(item, core=False)
  assert res.ok and not {"value-column", "value-column-name", "uncertainty-level", "uncertainty-level-type",
                         "uncertainty-of", "of-key"} & {a.rule for a in res.advice}, res.summary()
  # an uncertainty column of a second data column names that asset in sdm:of
  item = s.item_from_table(kt["path"], sdm, spatial_key=kt["sdm:spatial_key"], bbox=[-123, 37, -121, 38], **WHEN,
                           value_column=["mean", "n", {"column": "lo", "uncertainty_type": "sd", "of": "n"}])
  assert item["assets"]["data_lo"]["sdm:of"] == "data_n" and "sdm:uncertainty_level" not in item["assets"]["data_lo"]
  with pytest.raises(ValueError, match="asset key 'data' is taken"):
    s.item_from_table(kt["path"], sdm, spatial_key=kt["sdm:spatial_key"], bbox=[-123, 37, -121, 38], **WHEN,
                      value_column=["mean", {"column": "n", "key": "data"}])


def test_an_item_from_a_keyed_table_declares_the_spatial_key_and_needs_a_bbox(tmp_path):
  kt = convert.keyed_table(pd.DataFrame({"cell": H3_RES5, "density": [0.5, 1.5, 2.5]}), "cell", "h3",
                           dst=tmp_path / "density.parquet")
  sdm = s.describe("density", "density_surface_model", "Example Agency", value_unit="animals_km2")
  with pytest.raises(ValueError, match="bbox"):
    s.item_from_table(kt["path"], sdm, spatial_key=kt["sdm:spatial_key"], **WHEN)
  item = s.item_from_table(kt["path"], sdm, spatial_key=kt["sdm:spatial_key"], bbox=[-123, 37, -121, 38], **WHEN)
  a = item["assets"]["data"]
  assert a["sdm:spatial_key"] == {"column": "cell", "scheme": "h3", "resolution": 5}
  assert "table:primary_geometry" not in a and a["table:row_count"] == 3 and item["id"] == "density"
  res = validate(item, core=False)
  assert res.ok and "spatial-key" not in [x.rule for x in res.advice]
  with pytest.raises(ValueError, match="sdm:spatial_key.column 'h3' is not a column of the file"):
    s.item_from_table(kt["path"], sdm, spatial_key=s.spatial_key("h3", "h3", 5), bbox=[-123, 37, -121, 38], **WHEN)
  with pytest.raises(ValueError, match="plain Parquet with no geometry.*spatial_key"):
    s.item_from_table(kt["path"], sdm, bbox=[-123, 37, -121, 38], **WHEN)


# ---- collection and catalog ----

def two_items():
  mk = lambda id, bbox, start, end, **kw: {
    "type": "Feature", "stac_version": "1.1.0", "stac_extensions": [_spec.SDM_1_1_0], "id": id, "bbox": bbox,
    "geometry": assemble.bbox_polygon(bbox), "links": [], "assets": {"data": {"href": f"./{id}.tif", "roles": ["data"]}},
    "properties": {"datetime": None, "start_datetime": start, "end_datetime": end,
                   **s.describe("probability", kw.pop("method", "gam"), "Example Marine Institute", **kw)}}
  return [mk("a", [-10, 40, 0, 50], "2000-01-01T00:00:00Z", "2009-12-31T00:00:00Z", temporal_interval="seasonal",
             season="winter"),
          mk("b", [-5, 45, 5, 60], "2010-01-01T00:00:00Z", "2019-12-31T00:00:00Z", method="brt",
             temporal_interval="seasonal", season="summer")]


def test_a_collection_summarises_its_items_extent_and_sdm_fields():
  c = s.collection("cod", "Cod surfaces", two_items(), title="Cod", license="CC-BY-4.0", keywords=["sdm"],
                   providers=[{"name": "Example Marine Institute", "roles": ["producer"]}])
  assert c["type"] == "Collection" and c["stac_version"] == "1.1.0" and c["license"] == "CC-BY-4.0"
  assert c["extent"] == {"spatial": {"bbox": [[-10.0, 40.0, 5.0, 60.0]]},
                         "temporal": {"interval": [["2000-01-01T00:00:00Z", "2019-12-31T00:00:00Z"]]}}
  assert c["summaries"] == {"sdm:response_type": ["probability"], "sdm:method": ["gam", "brt"],
                            "sdm:source_authority": ["Example Marine Institute"],
                            "sdm:temporal_interval": ["seasonal"], "sdm:season": ["winter", "summer"]}
  assert c["stac_extensions"] == [_spec.SDM_1_1_0] and validate(c).ok


def test_a_collection_without_items_needs_its_extent_and_may_carry_top_level_sdm_fields():
  with pytest.raises(ValueError, match="bbox"):
    s.collection("cod", "Cod surfaces")
  c = s.collection("cod", "Cod surfaces", bbox=[-10, 40, 5, 60], interval=["2000-01-01T00:00:00Z", None], sdm=SDM,
                   item_assets={"data": {"type": "image/tiff", "roles": ["data"], "sdm:value_unit": "probability"}})
  assert c["sdm:method"] == "gam" and c["extent"]["temporal"]["interval"] == [["2000-01-01T00:00:00Z", None]]
  assert c["item_assets"]["data"]["sdm:value_unit"] == "probability" and validate(c, core=False).ok


def test_a_catalog_tree_is_written_with_relative_links_file_info_and_the_item_index(tmp_path, cog):
  item = s.item_from_raster(cog, SDM, id="cod", checksum=False, **WHEN)
  coll = s.collection("cod", "Cod surfaces", [item], license="CC-BY-4.0", title="Cod")
  root = s.write_catalog(s.catalog("demo", "Demo node", title="Demo"), tmp_path, {"cod": (coll, [item])},
                         children=[{"href": "https://example.org/other/collection.json", "title": "Elsewhere"}])
  assert root == tmp_path / "catalog.json"
  cat = json.loads(root.read_text())
  assert [(l["rel"], l["href"]) for l in cat["links"]] == [
    ("root", "./catalog.json"), ("child", "./cod/collection.json"),
    ("child", "https://example.org/other/collection.json")]
  c = json.loads((tmp_path / "cod" / "collection.json").read_text())
  assert [(l["rel"], l["href"]) for l in c["links"]] == [
    ("root", "../catalog.json"), ("parent", "../catalog.json"), ("item", "./items/cod.json")]
  assert c["assets"]["items"]["roles"] == ["collection-mirror"]
  assert c["assets"]["items"]["type"] == "application/vnd.apache.parquet"
  assert c["assets"]["items"]["file:size"] == (tmp_path / "cod" / "items.parquet").stat().st_size
  it = json.loads((tmp_path / "cod" / "items" / "cod.json").read_text())
  assert it["collection"] == "cod" and {l["rel"]: l["href"] for l in it["links"]} == {
    "root": "../../catalog.json", "parent": "../collection.json", "collection": "../collection.json"}
  assert it["assets"]["data"]["file:size"] == cog.stat().st_size   # filled at write, the file sits beside the Item
  res = validate(tmp_path)
  assert res.ok and res.documents == 3, res.summary()
  with pytest.raises(ValueError, match="filed under"):
    s.write_catalog(s.catalog("demo", "Demo node"), tmp_path / "x", {"other": (coll, [item])})


# ---- the item index ----

def examples():
  return [json.loads(p.read_text()) for p in sorted(_spec.examples_dir().glob("item-*.json"))]


def example_collection(dir):
  coll = json.loads((_spec.examples_dir() / "collection.json").read_text())
  s.write_collection(coll, examples(), dir, index=False, file_info=False)
  return {p.stem: json.loads(p.read_text()) for p in (dir / "items").glob("*.json")}


@pytest.mark.parametrize("engine", ["pyarrow", "stac-geoparquet"])
def test_the_item_index_holds_every_item_and_reads_back_as_valid_items(tmp_path, engine):
  orig = example_collection(tmp_path)
  out = s.write_item_index(tmp_path, engine=engine)
  assert out["path"] == tmp_path / "items.parquet" and out["items"] == len(orig) == 7 and out["engine"] == engine
  assert out["unified"] == ["sdm:predictors"] and out["json_columns"] == []
  names = pq.read_schema(out["path"]).names
  # the stac-geoparquet layout: top-level fields and every property as a column, geometry as WKB
  assert {"type", "stac_version", "id", "collection", "stac_extensions", "bbox", "geometry", "links", "assets",
          "datetime", "sdm:response_type", "sdm:method", "sdm:source_authority", "sdm:temporal_interval"} <= set(names)
  assert b"geo" in pq.read_metadata(out["path"]).metadata
  back = {it["id"]: it for it in s.read_item_index(out["path"])}
  unified = {it["id"]: it for it in assemble.unify_items(list(orig.values()))[0]}
  assert back == unified
  assert all(validate(it, core=False).ok for it in back.values())
  coll = json.loads((tmp_path / "collection.json").read_text())
  a = coll["assets"]["items"]
  assert a["href"] == "./items.parquet" and a["roles"] == ["collection-mirror"]
  assert a["type"] == "application/vnd.apache.parquet" and a["file:size"] == out["path"].stat().st_size
  assert validate(coll, core=False).ok


def test_both_engines_write_the_same_columns(tmp_path):
  example_collection(tmp_path / "a")
  example_collection(tmp_path / "b")
  a = s.write_item_index(tmp_path / "a", engine="pyarrow")["path"]
  b = s.write_item_index(tmp_path / "b", engine="stac-geoparquet")["path"]
  assert set(pq.read_schema(a).names) == set(pq.read_schema(b).names)
  assert pq.read_table(a).column("id").to_pylist() == pq.read_table(b).column("id").to_pylist()


def test_without_stac_geoparquet_the_index_is_written_and_read_with_pyarrow_alone(tmp_path, monkeypatch):
  orig = example_collection(tmp_path)
  monkeypatch.setattr(assemble, "have", lambda module: False)
  out = s.write_item_index(tmp_path)
  assert out["engine"] == "pyarrow"
  back = {it["id"]: it for it in s.read_item_index(out["path"])}
  unified = {it["id"]: it for it in assemble.unify_items(list(orig.values()))[0]}
  assert back == unified


@pytest.mark.parametrize("engine", ["pyarrow", "stac-geoparquet"])
def test_items_with_areas_and_reviews_are_indexed_and_read_back_as_valid_items(tmp_path, engine):
  """`ids` of an area mixes text and whole numbers and a review may lack every optional key: one Arrow type per
  column all the same (numbers among text become text, in the index only)."""
  items = [json.loads((_spec.conformance_dir() / "valid" / n).read_text()) for n in ("item-areas.json",
                                                                                     "item-reviews.json")]
  assert items[0]["properties"]["sdm:areas"][0]["ids"] == ["marine_realms:3", 11]
  s.write_collection(s.collection("c", "Areas and reviews", items, license="CC-BY-4.0"), items, tmp_path, index=False,
                     file_info=False)
  out = s.write_item_index(tmp_path, engine=engine)
  assert out["items"] == 2 and out["json_columns"] == [] and out["unified"] == ["sdm:areas"]
  back = {it["id"]: it for it in s.read_item_index(out["path"])}
  assert all(validate(it, core=False).ok for it in back.values())
  assert back["item-areas"]["properties"]["sdm:areas"][0]["ids"] == ["marine_realms:3", "11"]
  assert back["item-areas"]["properties"]["sdm:areas"][1] == {"roles": ["mask"], "scheme": "iucn_range",
                                                              "asset": "range"}
  assert back["item-reviews"]["properties"]["sdm:reviews"] == items[1]["properties"]["sdm:reviews"]
  assert "sdm:reviews" not in back["item-areas"]["properties"]


def test_unify_items_promotes_plain_predictor_names_and_leaves_agreeing_items_alone():
  a, b = two_items()
  same, changed = assemble.unify_items([a, b])
  assert changed == [] and same == [a, b]
  a["properties"]["sdm:predictors"] = ["sst", "depth"]
  b["properties"]["sdm:predictors"] = [{"name": "sst", "depth": 10}, {"name": "chl", "depth": "surface"}]
  out, changed = assemble.unify_items([a, b])
  assert changed == ["sdm:predictors"]
  assert out[0]["properties"]["sdm:predictors"] == [{"name": "sst"}, {"name": "depth"}]
  assert out[1]["properties"]["sdm:predictors"] == [{"name": "sst", "depth": "10"}, {"name": "chl", "depth": "surface"}]
  assert a["properties"]["sdm:predictors"] == ["sst", "depth"]   # the input is not touched
  assert all(validate(it, core=False).ok for it in out)


def test_denull_drops_invented_nulls_but_keeps_datetime_geometry_and_nulls_in_arrays():
  item = {"type": "Feature", "id": "x", "geometry": None, "collection": None,
          "properties": {"datetime": None, "sdm:month": None, "sdm:env_datetime": ["2000-01-01T00:00:00Z", None],
                         "sdm:taxon": {"scientific_name": "Gadus morhua", "common_name": None}},
          "assets": {"data": {"href": "./x.tif", "title": None}}}
  assert assemble.denull(item) == {
    "type": "Feature", "id": "x", "geometry": None,
    "properties": {"datetime": None, "sdm:env_datetime": ["2000-01-01T00:00:00Z", None],
                   "sdm:taxon": {"scientific_name": "Gadus morhua"}},
    "assets": {"data": {"href": "./x.tif"}}}


@pytest.mark.parametrize("geom", [
  {"type": "Point", "coordinates": [1.5, -2.0]},
  {"type": "Polygon", "coordinates": [[[0, 0], [4, 0], [4, 4], [0, 4], [0, 0]], [[1, 1], [2, 1], [2, 2], [1, 1]]]},
  {"type": "MultiPolygon", "coordinates": [[[[0, 0], [1, 0], [1, 1], [0, 0]]], [[[5, 5], [6, 5], [6, 6], [5, 5]]]]},
  {"type": "LineString", "coordinates": [[0, 0], [1, 1]]},
])
def test_the_wkb_writer_agrees_with_shapely_and_reads_back(geom):
  from shapely import wkb
  data = assemble._wkb(geom)
  assert wkb.loads(data).equals(shape(geom))
  back, end = assemble._unwkb(data)
  assert end == len(data) and shape(back).equals(shape(geom)) and back["type"] == geom["type"]


def test_the_item_index_refuses_a_collection_without_items_and_duplicate_ids(tmp_path):
  s.write_collection(s.collection("c", "d", bbox=[0, 0, 1, 1], interval=[None, None], sdm=SDM), [], tmp_path)
  with pytest.raises(ValueError, match="no Items to index"):
    s.write_item_index(tmp_path)
  with pytest.raises(ValueError, match="engine 'fast'"):
    example_collection(tmp_path / "e") and s.write_item_index(tmp_path / "e", engine="fast")


def test_items_with_a_null_geometry_are_indexed_and_read_back(tmp_path):
  """regression: stac-geoparquet cannot write a null geometry, which STAC allows (a keyed table with no footprint)."""
  a, b = two_items()
  b["geometry"] = None
  del b["bbox"]   # STAC: an Item with a null geometry has no bbox
  s.write_collection(s.collection("c", "d", [a], license="CC-BY-4.0"), [a, b], tmp_path, index=False)
  out = s.write_item_index(tmp_path)
  assert out["engine"] == "pyarrow" and out["items"] == 2
  back = {it["id"]: it for it in s.read_item_index(out["path"])}
  orig = {p.stem: json.loads(p.read_text()) for p in (tmp_path / "items").glob("*.json")}
  assert back == orig and back["b"]["geometry"] is None and "bbox" not in back["b"]
  with pytest.raises(Exception):
    s.write_item_index(tmp_path, engine="stac-geoparquet")
