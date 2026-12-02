"""convert.py, vectors and tables: polygons to GeoParquet and PMTiles, and tables keyed to geometry elsewhere."""

import json
import shutil

import geopandas as gpd
import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from shapely.geometry import box

from stacsdm4py import convert
from stacsdm4py.describe import DescribeError

H3_RES5 = ["85283473fffffff", "85283447fffffff", "8528340bfffffff"]
H3_RES9 = "8928308280fffff"


def zones(crs="EPSG:4326"):
  """six unit squares along 40-41N, deliberately out of west-to-east order."""
  g = gpd.GeoDataFrame({"zone": [f"z{i}" for i in range(6)], "score": np.arange(6) / 5},
                       geometry=[box(x, 40, x + 1, 41) for x in (-70, -75, -72, -71, -74, -73)], crs="EPSG:4326")
  return g.to_crs(crs)


# ---- polygons_to_geoparquet ----

def test_polygons_become_geoparquet_1_1_with_a_bbox_covering_and_hilbert_order(tmp_path):
  out = convert.polygons_to_geoparquet(zones(), tmp_path / "out" / "zones.parquet")
  assert out["path"] == tmp_path / "out" / "zones.parquet" and out["rows"] == 6
  assert out["bbox"] == [-75.0, 40.0, -69.0, 41.0] and out["geometry_column"] == "geometry"
  assert [c["name"] for c in out["table:columns"]] == ["zone", "score", "geometry", "bbox"]
  geo = json.loads(pq.read_metadata(out["path"]).metadata[b"geo"])
  assert geo["version"] == "1.1.0" and geo["primary_column"] == "geometry"
  assert geo["columns"]["geometry"]["covering"]["bbox"]["xmin"] == ["bbox", "xmin"]
  # neighbours in space are neighbours in the file: the squares come out in west-to-east (or reverse) order
  west = [b["xmin"] for b in pq.read_table(out["path"]).column("bbox").to_pylist()]
  assert west in (sorted(west), sorted(west, reverse=True)) and west != [-70, -75, -72, -71, -74, -73]


def test_polygons_in_another_crs_are_written_in_4326_and_a_file_is_read(tmp_path):
  zones("EPSG:3857").to_file(tmp_path / "zones.gpkg", driver="GPKG")
  out = convert.polygons_to_geoparquet(tmp_path / "zones.gpkg", tmp_path / "zones.parquet", columns=["zone"])
  assert out["bbox"] == pytest.approx([-75.0, 40.0, -69.0, 41.0])
  assert [c["name"] for c in out["table:columns"]] == ["zone", "geometry", "bbox"]
  assert gpd.read_parquet(out["path"]).crs.to_epsg() == 4326


def test_polygons_to_geoparquet_refuses_no_crs_an_unknown_column_and_no_rows(tmp_path):
  with pytest.raises(ValueError, match="CRS"):
    convert.polygons_to_geoparquet(zones().set_crs(None, allow_override=True), tmp_path / "a.parquet")
  with pytest.raises(KeyError, match="nope"):
    convert.polygons_to_geoparquet(zones(), tmp_path / "a.parquet", columns=["nope"])
  with pytest.raises(ValueError, match="no polygon"):
    convert.polygons_to_geoparquet(zones().iloc[:0], tmp_path / "a.parquet")
  assert not (tmp_path / "a.parquet").exists()


# ---- polygons_to_pmtiles ----

@pytest.mark.tippecanoe
@pytest.mark.skipif(not shutil.which("tippecanoe"), reason="needs the program tippecanoe")
def test_polygons_become_pmtiles_with_the_named_layer(tmp_path):
  out = convert.polygons_to_pmtiles(zones(), tmp_path / "t" / "zones.pmtiles", layer="zones", max_zoom=4,
                                    attributes=["zone"])
  assert out["path"].read_bytes()[:7] == b"PMTiles" and out["bytes"] == out["path"].stat().st_size
  assert out["layer"] == "zones" and out["features"] == 6 and out["command"][0] == "tippecanoe"
  assert "-z4" in out["command"] and "-l" in out["command"]


def test_pmtiles_without_tippecanoe_says_how_to_get_it(tmp_path, monkeypatch):
  monkeypatch.setattr(convert.shutil, "which", lambda name: None)
  with pytest.raises(convert.ToolMissing, match="tippecanoe.*not on the PATH") as e:
    convert.polygons_to_pmtiles(zones(), tmp_path / "zones.pmtiles")
  assert "install" in str(e.value) and not (tmp_path / "zones.pmtiles").exists()


def test_pmtiles_refuses_another_file_extension(tmp_path, monkeypatch):
  monkeypatch.setattr(convert.shutil, "which", lambda name: "/usr/bin/true")
  with pytest.raises(ValueError, match="must end in .pmtiles"):
    convert.polygons_to_pmtiles(zones(), tmp_path / "zones.mbtiles")


# ---- h3_resolution ----

def test_h3_resolution_is_read_from_the_index_bits():
  assert convert.h3_resolution(H3_RES5[0]) == 5 and convert.h3_resolution(H3_RES9) == 9
  assert convert.h3_resolution(int(H3_RES9, 16)) == 9
  for bad in ("zz", "ffffffffffffffff", 12, None):
    with pytest.raises(ValueError):
      convert.h3_resolution(bad)


# ---- keyed_table ----

def test_a_keyed_h3_table_gets_its_resolution_from_the_cells_and_is_sorted_by_key(tmp_path):
  df = pd.DataFrame({"cell": H3_RES5, "density": [0.5, 1.5, 2.5]})
  out = convert.keyed_table(df, "cell", "h3", dst=tmp_path / "t" / "density.parquet")
  assert out["sdm:spatial_key"] == {"column": "cell", "scheme": "h3", "resolution": 5}
  assert out["table:row_count"] == 3 and out["table:columns"] == [{"name": "cell", "type": "string"},
                                                                 {"name": "density", "type": "float64"}]
  t = pq.read_table(out["path"])
  assert t.column("cell").to_pylist() == sorted(H3_RES5) and b"geo" not in (t.schema.metadata or {})
  assert not list((tmp_path / "t").glob("*.part"))


def test_the_table_functions_check_and_return_the_value_column(tmp_path):
  df = pd.DataFrame({"cell": H3_RES5, "mean": [0.5, 1.5, 2.5], "lo": [0.1, 1.0, 2.0]})
  out = convert.keyed_table(df, "cell", "h3", value_column="mean", dst=tmp_path / "a.parquet")
  assert out["sdm:value_column"] == "mean" and out["value_columns"] == [{"column": "mean"}]
  several = ["mean", {"column": "lo", "uncertainty_type": "ci_lower", "uncertainty_level": 0.95}]
  out = convert.keyed_table(df, "cell", "h3", value_column=several, dst=tmp_path / "b.parquet")
  assert out["sdm:value_column"] == "mean" and [v["column"] for v in out["value_columns"]] == ["mean", "lo"]
  assert "sdm:value_column" not in convert.keyed_table(df, "cell", "h3", dst=tmp_path / "c.parquet")
  with pytest.raises(ValueError, match="density is not a column of the table"):
    convert.keyed_table(df, "cell", "h3", value_column="density", dst=tmp_path / "d.parquet")
  with pytest.raises(ValueError, match="cell holds the key"):
    convert.keyed_table(df, "cell", "h3", value_column="cell", dst=tmp_path / "d.parquet")
  assert not (tmp_path / "d.parquet").exists()   # refused before anything is written
  out = convert.polygons_to_geoparquet(zones(), tmp_path / "z.parquet", value_column="score")
  assert out["sdm:value_column"] == "score"
  with pytest.raises(ValueError, match="geometry holds the key or the geometry"):
    convert.polygons_to_geoparquet(zones(), tmp_path / "y.parquet", value_column="geometry")
  with pytest.raises(ValueError, match="score is not a column of the table"):
    convert.polygons_to_geoparquet(zones(), tmp_path / "y.parquet", columns=["zone"], value_column="score")


def test_a_stated_resolution_must_match_the_cells_and_one_table_holds_one_resolution(tmp_path):
  df = pd.DataFrame({"cell": H3_RES5, "v": [1, 2, 3]})
  assert convert.keyed_table(df, "cell", "h3", 5, dst=tmp_path / "a.parquet")["sdm:spatial_key"]["resolution"] == 5
  with pytest.raises(ValueError, match="resolution is 6, the H3 cells in 'cell' are resolution 5"):
    convert.keyed_table(df, "cell", "h3", 6, dst=tmp_path / "b.parquet")
  mixed = pd.DataFrame({"cell": [H3_RES5[0], H3_RES9], "v": [1, 2]})
  with pytest.raises(ValueError, match=r"mixes H3 resolutions \[5, 9\]"):
    convert.keyed_table(mixed, "cell", "h3", dst=tmp_path / "b.parquet")
  assert not (tmp_path / "b.parquet").exists()


def test_a_places_table_carries_the_href_of_its_geometries_and_reads_csv_and_arrow(tmp_path):
  (tmp_path / "v.csv").write_text("place_id,richness\nb,3\na,7\n")
  out = convert.keyed_table(tmp_path / "v.csv", "place_id", "places", href="https://example.org/places.parquet",
                            dst=tmp_path / "v.parquet")
  assert out["sdm:spatial_key"] == {"column": "place_id", "scheme": "places",
                                    "href": "https://example.org/places.parquet"}
  assert pq.read_table(out["path"]).column("place_id").to_pylist() == ["a", "b"]
  t = pa.table({"k": [2, 1], "v": [0.1, 0.2]})
  assert convert.keyed_table(t, "k", "grid", dst=tmp_path / "g.parquet", sort=False)["table:row_count"] == 2
  assert pq.read_table(tmp_path / "g.parquet").column("k").to_pylist() == [2, 1]


def test_an_existing_parquet_file_is_described_as_it_is(tmp_path):
  p = tmp_path / "have.parquet"
  pq.write_table(pa.table({"cell": H3_RES5[::-1], "v": [1, 2, 3]}), p)
  before = p.read_bytes()
  out = convert.keyed_table(p, "cell", "h3")
  assert out["path"] == p and p.read_bytes() == before and out["sdm:spatial_key"]["resolution"] == 5


def test_keyed_table_refuses_what_is_not_a_keyed_table(tmp_path):
  df = pd.DataFrame({"cell": H3_RES5, "v": [1, 2, 3]})
  with pytest.raises(ValueError, match="key column 'id' is not in the table"):
    convert.keyed_table(df, "id", "h3", dst=tmp_path / "a.parquet")
  with pytest.raises(ValueError, match="has 1 missing values"):
    convert.keyed_table(pd.DataFrame({"cell": ["a", None], "v": [1, 2]}), "cell", "places", dst=tmp_path / "a.parquet")
  with pytest.raises(ValueError, match="no geometry column"):
    convert.keyed_table(zones(), "zone", "places", dst=tmp_path / "a.parquet")
  convert.polygons_to_geoparquet(zones(), tmp_path / "geo.parquet")
  with pytest.raises(ValueError, match="carries GeoParquet metadata"):
    convert.keyed_table(tmp_path / "geo.parquet", "zone", "places")
  with pytest.raises(ValueError, match="scheme is required"):
    convert.keyed_table(df, "cell", "", dst=tmp_path / "a.parquet")
  with pytest.raises(ValueError, match="dst is required"):
    convert.keyed_table(df, "cell", "h3")
  with pytest.raises(DescribeError):   # the Spatial Key Object itself is checked against the schema
    convert.keyed_table(pd.DataFrame({"k": ["a"]}), "k", "s2", -1, dst=tmp_path / "a.parquet")


def test_parquet_columns_names_arrow_types_the_table_extension_way(tmp_path):
  p = tmp_path / "c.parquet"
  pq.write_table(pa.table({"a": pa.array(["x"], pa.large_string()), "b": pa.array([1], pa.int32()),
                           "c": pa.array([1.5]), "d": pa.array([True])}), p)
  assert convert.parquet_columns(p) == [{"name": "a", "type": "string"}, {"name": "b", "type": "int32"},
                                        {"name": "c", "type": "float64"}, {"name": "d", "type": "boolean"}]
