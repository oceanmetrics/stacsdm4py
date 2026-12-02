"""convert.py, rasters: the COG recipe lifted from the Ocean Metrics Atlas pipeline (`atlas_pipeline/convert.py`) with its
tests, plus `to_cog` and `is_cog`. One test per rule, synthetic GeoTIFFs written by rasterio."""

import math
import shutil

import numpy as np
import pytest
import rasterio
from rasterio.transform import from_origin

from stacsdm4py import convert
from stacsdm4py._util import sig

needs_gdal = pytest.mark.skipif(not shutil.which("gdalwarp"), reason="needs the GDAL program gdalwarp")
R = 6378137.0

def merc(lon: float, lat: float) -> tuple[float, float]:
  return R * math.radians(lon), R * math.log(math.tan(math.pi / 4 + math.radians(lat) / 2))


def write_tif(path, bands, transform, nodata=None, dtype="uint8", crs="EPSG:4326", **kw):
  bands = [np.asarray(b) for b in bands]
  h, w = bands[0].shape
  with rasterio.open(path, "w", driver="GTiff", height=h, width=w, count=len(bands), dtype=dtype, crs=crs,
                     transform=transform, nodata=nodata, **kw) as ds:
    for i, b in enumerate(bands, 1):
      ds.write(b.astype(dtype), i)
  return path


def global_half_degree(path):
  """a 0.5 degree global uint8 grid (the AquaMaps native shape): random 1..100, nodata 255 north of 80N, a 5 x 5
  block of 42 centred on 10.25E 20.25N."""
  a = np.random.default_rng(7).integers(1, 101, (360, 720)).astype("uint8")
  a[:20] = 255
  a[137:142, 378:383] = 42
  return write_tif(path, [a], from_origin(-180, 90, 0.5, 0.5), nodata=255)


# ---- web_mercator_copy ----

# ---- web_mercator_copy (lifted) ----

@needs_gdal
def test_web_mercator_copy_is_3857_tiled_256_with_overviews_nodata_and_values_kept(tmp_path):
  src = global_half_degree(tmp_path / "am.tif")
  dst, zoom = convert.web_mercator_copy(src, tmp_path / "am_3857.tif")
  # UPPER: a 0.5 degree file (55 km) stays at zoom 2 (39 km); AUTO dropped it to zoom 1 (78 km)
  assert zoom == (0, 2)
  with rasterio.open(dst) as ds:
    assert ds.crs.to_epsg() == 3857
    assert ds.block_shapes == [(256, 256)] and ds.overviews(1) == [2, 4]
    assert ds.tags(ns="IMAGE_STRUCTURE")["LAYOUT"] == "COG"
    assert ds.tags(ns="IMAGE_STRUCTURE")["COMPRESSION"] == "DEFLATE"
    assert ds.tags(ns="IMAGE_STRUCTURE")["OVERVIEW_RESAMPLING"] == "NEAREST"
    assert ds.tags(ns="TILING_SCHEME")["NAME"] == "GoogleMapsCompatible"
    assert ds.nodata == 255 and ds.count == 1
    # clipped to the mercator limit, not past it
    assert ds.bounds.top <= merc(0, 85.06)[1] and ds.bounds.bottom >= -merc(0, 85.06)[1]
    (v,), (nd,) = ds.sample([merc(10.25, 20.25), merc(0.1, 82.0)])
  assert v == 42 and nd == 255


def test_source_zoom_is_the_upper_zoom_of_the_longitude_pixel():
  assert [convert.source_zoom(r) for r in (0.5, 0.05, 1.0, 0.01)] == [2, 5, 1, 8]


@needs_gdal
def test_a_high_latitude_half_degree_copy_keeps_zoom_2(tmp_path):
  """regression (v7 batch, 2026-10-23): a 0.5 degree AquaMaps file of 68 x 73 cells from 71.5N southwards came out
  at zoom 1 under GDAL's UPPER estimate, coarser than its own longitude pixels."""
  a = np.random.default_rng(3).integers(1, 101, (73, 68)).astype("uint8")
  src = write_tif(tmp_path / "arctic.tif", [a], from_origin(-77, 71.5, 0.5, 0.5), nodata=0)
  _, zoom = convert.web_mercator_copy(src, tmp_path / "arctic_3857.tif")
  assert zoom[1] == 2


def test_the_clip_window_applies_only_past_the_mercator_limit():
  assert convert._clip_window((-180, -80, 180, 80)) == []
  assert convert._clip_window((-130, -90, -110, 90)) == ["-te_srs", "EPSG:4326", "-te", "-130", "-85.0511287798",
                                                     "-110", "85.0511287798"]


@needs_gdal
def test_web_mercator_copy_refuses_a_raster_without_a_crs(tmp_path):
  src = write_tif(tmp_path / "x.tif", [np.ones((4, 4))], from_origin(0, 4, 1, 1), crs=None)
  with pytest.raises(ValueError, match="no CRS"):
    convert.web_mercator_copy(src, tmp_path / "x_3857.tif")


# ---- overview_sizes (lifted) ----

def test_overview_sizes_halve_until_the_larger_side_is_at_most_256():
  assert convert.overview_sizes(7200, 3600) == [(3600, 1800), (1800, 900), (900, 450), (450, 225), (225, 113)]
  assert convert.overview_sizes(720, 283) == [(360, 142), (180, 71)]
  assert convert.overview_sizes(256, 100) == []


# ---- band statistics and histogram (lifted) ----

def write_six(path, crs="EPSG:4326"):
  """the Day 2 fixture: 2 x 3 float32, two bands, nodata -9999 (and a NaN)."""
  return write_tif(path, [[[1, 2, 3], [4, 5, -9999]], [[0.5, 1.5, np.nan], [2.5, 3.5, -9999]]],
                   from_origin(-126, 40, 0.05, 0.05), nodata=-9999.0, dtype="float32", crs=crs)


def test_band_summary_statistics_and_histogram_of_a_six_pixel_band(tmp_path):
  f = write_six(tmp_path / "t.tif")
  b1, b2 = convert.band_summary(f, 1), convert.band_summary(f, 2)
  assert b1["statistics"] == {"minimum": 1.0, "maximum": 5.0, "mean": 3.0, "stddev": 1.41421, "valid_percent": 83.33}
  assert b2["statistics"] == {"minimum": 0.5, "maximum": 3.5, "mean": 2.0, "stddev": 1.11803, "valid_percent": 66.67}
  # 32 equal-width buckets from min to max, the maximum in the last: (v - 1) / 4 * 32 -> 0, 8, 16, 24, 31
  h1 = [0] * 32
  for k in (0, 8, 16, 24, 31):
    h1[k] = 1
  assert b1["histogram"] == {"count": 32, "min": 1.0, "max": 5.0, "buckets": h1}
  h2 = [0] * 32
  for k in (0, 10, 21, 31):   # (v - 0.5) / 3 * 32
    h2[k] = 1
  assert b2["histogram"] == {"count": 32, "min": 0.5, "max": 3.5, "buckets": h2}
  with rasterio.open(f) as ds:   # an open dataset reads the same
    assert convert.band_summary(ds, 1) == b1


def test_band_summary_refuses_a_band_with_no_valid_pixel(tmp_path):
  f = write_tif(tmp_path / "e.tif", [[[-9999] * 3] * 2], from_origin(0, 2, 1, 1), nodata=-9999.0, dtype="float32")
  with pytest.raises(ValueError, match="no valid pixel"):
    convert.band_summary(f, 1)
  assert convert.band_summaries(f) == [None]


def test_band_summary_refuses_the_web_mercator_copy(tmp_path):
  """seeded fault: statistics from the 3857 copy carry the mercator area bias (-23% on the EOV mean)."""
  f = write_six(tmp_path / "m.tif", crs="EPSG:3857")
  with pytest.raises(ValueError, match="not the EPSG:3857 copy"):
    convert.band_summary(f, 1)
  assert convert.band_summary(f, 1, allow_web_mercator=True)["statistics"]["mean"] == 3.0


@needs_gdal
def test_band_summary_reads_full_resolution_not_the_overviews(tmp_path):
  """averaged overviews of a skewed band move its mean; the summary is the full-resolution one."""
  a = np.full((512, 512), 255, dtype="uint8")
  a[::2, ::2] = np.random.default_rng(4).integers(0, 10, (256, 256))
  a[0, 0] = 200
  write_tif(tmp_path / "p.tif", [a], from_origin(0, 51.2, 0.1, 0.1), nodata=255)
  f = tmp_path / "avg.tif"
  convert._run(["gdal_translate", "-q", "-of", "COG", "-co", "OVERVIEW_RESAMPLING=AVERAGE", "-co", "BLOCKSIZE=128",
            str(tmp_path / "p.tif"), str(f)])
  v = a[a != 255].astype("float64")
  s = convert.band_summary(f, 1)["statistics"]
  assert s["mean"] == sig(v.mean()) and s["maximum"] == 200.0 and s["valid_percent"] == 25.0


def test_histogram_clamps_values_outside_the_range_into_the_end_buckets():
  assert convert.histogram([-5, 0, 10, 15], 0, 10, 4) == [2, 0, 0, 2]
  assert convert.histogram([3, 3], 3, 3, 2) == [2, 0]   # a constant band: one bucket


def test_copy_href_puts_the_copy_beside_the_original():
  assert convert.copy_href("../score_risk.tif") == "../score_risk_3857.tif"
  assert convert.copy_href("https://x.org/a/cog/cce_1.tif") == "https://x.org/a/cog/cce_1_3857.tif"
  with pytest.raises(ValueError):
    convert.copy_href("https://x.org/a.b/noext")




# ---- to_cog and is_cog ----

def plain_tif(path, shape=(600, 800), nodata=-9999.0, crs="EPSG:4326"):
  """an untiled float32 GeoTIFF with a block of nodata: not a COG."""
  a = np.random.default_rng(1).random(shape).astype("float32")
  a[:50, :50] = nodata
  return write_tif(path, [a], from_origin(-98, 31, 0.0225, 0.0217), nodata=nodata, dtype="float32", crs=crs)


def test_to_cog_writes_a_valid_cog_with_nearest_overviews_and_keeps_the_values(tmp_path):
  src = plain_tif(tmp_path / "src.tif")
  assert not convert.is_cog(src)
  out = convert.to_cog(src, tmp_path / "out" / "surface.tif", web_mercator=False)
  assert out["cog"] == tmp_path / "out" / "surface.tif" and out["cog_3857"] is None and out["zoom"] is None
  assert out["overviews"] == [[400, 300], [200, 150]] and out["proj:code"] == "EPSG:4326"
  assert convert.is_cog(out["cog"]) and convert.is_cog(out["cog"], strict=True)
  with rasterio.open(src) as a, rasterio.open(out["cog"]) as b:
    assert b.block_shapes == [(512, 512)] and b.overviews(1) == [2, 4] and b.nodata == -9999.0
    assert b.tags()["OVERVIEW_RESAMPLING"] == "NEAREST" and b.compression.name.lower() == "deflate"
    assert np.array_equal(a.read(1), b.read(1)) and a.transform == b.transform and a.crs == b.crs
  assert not list((tmp_path / "out").glob("*.part"))


def test_to_cog_embeds_the_full_resolution_band_statistics_in_the_file(tmp_path):
  out = convert.to_cog(plain_tif(tmp_path / "src.tif"), tmp_path / "surface.tif", web_mercator=False)
  want = convert.band_summary(tmp_path / "src.tif", 1)["statistics"]
  with rasterio.open(out["cog"]) as ds:
    tags = ds.tags(1)
  assert {k: float(v) for k, v in tags.items()} == {
    "STATISTICS_MINIMUM": want["minimum"], "STATISTICS_MAXIMUM": want["maximum"], "STATISTICS_MEAN": want["mean"],
    "STATISTICS_STDDEV": want["stddev"], "STATISTICS_VALID_PERCENT": want["valid_percent"]}
  assert want["valid_percent"] == round(100 * (1 - 2500 / 480000), 2)


@needs_gdal
def test_to_cog_writes_the_web_mercator_copy_beside_the_cog_by_default(tmp_path):
  out = convert.to_cog(plain_tif(tmp_path / "src.tif"), tmp_path / "surface.tif")
  assert out["cog_3857"] == tmp_path / "surface_3857.tif" and out["zoom"] == (4, 6)
  with rasterio.open(out["cog_3857"]) as ds:
    assert ds.crs.to_epsg() == 3857 and ds.block_shapes == [(256, 256)]
    # the web mercator tile grid at zoom 6: 256 px tiles, the origin on a tile corner
    assert ds.res[0] == pytest.approx(2 * math.pi * R / (256 * 2 ** 6))
    assert ((ds.bounds.left + math.pi * R) / (256 * ds.res[0])) % 1 == pytest.approx(0, abs=1e-6)
    assert ds.nodata == -9999.0 and float(ds.tags(1)["STATISTICS_VALID_PERCENT"]) > 0
  assert convert.is_cog(out["cog_3857"])


def test_a_3857_source_gets_no_copy(tmp_path):
  a = np.arange(64, dtype="float32").reshape(8, 8)
  src = write_tif(tmp_path / "m.tif", [a], from_origin(0, 80000, 10000, 10000), dtype="float32", crs="EPSG:3857")
  out = convert.to_cog(src, tmp_path / "m_cog.tif")
  assert out["cog_3857"] is None and out["proj:code"] == "EPSG:3857" and out["overviews"] == []


def test_to_cog_refuses_averaging_and_a_missing_source(tmp_path):
  with pytest.raises(ValueError, match="never averaging"):
    convert.to_cog(plain_tif(tmp_path / "src.tif"), tmp_path / "o.tif", resampling="average")
  with pytest.raises(FileNotFoundError):
    convert.to_cog(tmp_path / "nope.tif", tmp_path / "o.tif")


def test_a_categorical_raster_gets_mode_overviews(tmp_path):
  a = np.zeros((600, 600), dtype="uint8")
  a[::2, ::2] = 7   # nearest would keep only the 7s of the even rows and columns; mode keeps the majority, 0
  src = write_tif(tmp_path / "classes.tif", [a], from_origin(0, 60, 0.1, 0.1))
  out = convert.to_cog(src, tmp_path / "classes_cog.tif", web_mercator=False, resampling="mode")
  with rasterio.open(out["cog"], overview_level=0) as ov:
    assert ov.tags()["OVERVIEW_RESAMPLING"] == "MODE" and int(ov.read(1).max()) == 0


def test_is_cog_is_false_for_a_file_that_is_not_a_raster(tmp_path):
  p = tmp_path / "not.tif"
  p.write_text("hello")
  ok, errors, _ = convert.cog_report(p)
  assert not ok and "not readable as a raster" in errors[0] and not convert.is_cog(p)


def test_the_web_mercator_copy_says_which_program_is_missing(tmp_path, monkeypatch):
  src = plain_tif(tmp_path / "src.tif")
  monkeypatch.setattr(convert.shutil, "which", lambda name: None)
  with pytest.raises(convert.ToolMissing, match="gdalwarp.*not on the PATH.*brew install gdal"):
    convert.web_mercator_copy(src, tmp_path / "c.tif")


def test_a_missing_library_names_the_extra_to_install(monkeypatch):
  import importlib

  from stacsdm4py import _util
  real = importlib.import_module

  def fake(name, *a, **k):
    if name.startswith("rio_cogeo"):
      raise ImportError(name)
    return real(name, *a, **k)

  monkeypatch.setattr(_util.importlib, "import_module", fake)
  with pytest.raises(_util.MissingExtra, match=r"pip install 'stacsdm4py\[convert\]'"):
    convert.is_cog("x.tif")
