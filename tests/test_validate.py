"""validate.py beyond the conformance manifest (tests/test_conformance.py): which schema a document is judged by,
STAC core, advice, catalog trees, and the `conformant` level (native asset checks, rashid)."""

import copy
import json

import numpy as np
import pandas as pd
import pytest
import rasterio
from rasterio.transform import from_origin

import stacsdm4py as s
from stacsdm4py import _spec, convert
from stacsdm4py.validate import Issue, ValidationResult, validate

SDM = s.describe("probability", "gam", "Example Marine Institute", taxon="Gadus morhua")


def make_item(sdm=SDM, identifier=_spec.SDM_1_1_0, **assets):
  return {"type": "Feature", "stac_version": "1.1.0", "stac_extensions": [identifier] if identifier else [],
          "id": "cod", "bbox": [-10.0, 40.0, 0.0, 50.0],
          "geometry": {"type": "Polygon", "coordinates": [[[-10, 40], [0, 40], [0, 50], [-10, 50], [-10, 40]]]},
          "links": [], "assets": assets or {"data": {"href": "https://example.org/cod.tif", "roles": ["data"]}},
          "properties": {"datetime": "2019-01-01T00:00:00Z", **sdm}}


def rules(res):
  return [a.rule for a in res.advice]


# ---- which schema ----

def test_the_schema_is_picked_from_the_identifier_the_document_names():
  r11 = validate(make_item())
  assert r11.ok and r11.schemas == ["sdm-1.1.0"] and r11.sdm and r11.kind == "Feature" and r11.level == "valid"
  sdm10 = s.describe("probability", "gam", "Example Marine Institute", version="1.0.0")
  r10 = validate(make_item(sdm10, _spec.SDM_1_0_0))
  assert r10.ok and r10.schemas == ["sdm-1.0.0"] and "identifier-alias" not in rules(r10)


def test_a_1_1_0_field_under_the_1_0_0_identifier_is_an_error_with_its_pointer():
  annual = {**SDM, "sdm:temporal_interval": "annual"}
  assert validate(make_item(annual)).ok
  res = validate(make_item(annual, _spec.SDM_1_0_0))
  assert not res.ok and res.achieved == "invalid"
  assert [(e.pointer, e.schema, e.stage) for e in res.errors] == [
    ("/properties/sdm:temporal_interval", "sdm-1.0.0", "schema")]
  assert "annual" in res.errors[0].message


def test_the_download_url_of_the_1_0_0_schema_is_judged_by_that_schemas_own_identifier_rule():
  sdm10 = s.describe("probability", "gam", "Example Marine Institute", version="1.0.0")
  res = validate(make_item(sdm10, _spec.SDM_1_0_0_ALIAS))
  assert not res.ok and res.schemas == ["sdm-1.0.0"]
  assert [(e.rule, e.pointer) for e in res.errors] == [("identifier-download-location", "/stac_extensions")]
  assert _spec.SDM_1_0_0 in res.errors[0].fix_hint


def test_an_unknown_stac_sdm_identifier_and_sdm_fields_without_one_are_errors_and_no_schema_is_applied():
  res = validate(make_item(identifier="https://oceanmetrics.io/stac-sdm/v9.9.9/schema.json"))
  assert [(e.rule, e.pointer) for e in res.errors] == [("unknown-identifier", "/stac_extensions")]
  assert "1.1.0" in res.errors[0].message and res.schemas == []
  res = validate(make_item(identifier=None))
  assert [(e.rule, e.pointer) for e in res.errors] == [("undeclared-extension", "/stac_extensions")]
  assert _spec.SDM_1_1_0 in (res.errors[0].fix_hint or res.errors[0].message) and res.schemas == []


def test_a_document_without_sdm_is_core_checked_and_says_the_sdm_check_was_skipped():
  item = make_item({}, None)
  res = validate(item)
  assert res.ok and not res.sdm and res.schemas == [] and "stac-core-1.1.0" in res.checks
  assert res.skipped == ["stac-sdm: the document does not declare the SDM extension and has no sdm: field"]


def test_a_forced_schema_overrides_the_identifier_and_an_unknown_key_is_refused():
  annual = make_item({**SDM, "sdm:temporal_interval": "annual"}, _spec.SDM_1_0_0)
  assert not validate(annual).ok
  forced = validate(annual, schema="sdm-1.1.0")
  # judged by 1.1.0: the interval is fine, the identifier is now the wrong one
  assert [e.pointer for e in forced.errors] == ["/stac_extensions"] and forced.schemas == ["sdm-1.1.0"]
  with pytest.raises(ValueError, match="sdm-2.0.0"):
    validate(annual, schema="sdm-2.0.0")
  with pytest.raises(ValueError, match="level"):
    validate(annual, "perfect")


def test_validate_takes_a_path_a_dict_a_json_string_and_a_pystac_object(tmp_path):
  import pystac
  item = make_item()
  p = tmp_path / "item.json"
  p.write_text(json.dumps(item))
  for obj in (p, str(p), item, json.dumps(item), pystac.Item.from_dict(copy.deepcopy(item), migrate=False)):
    assert validate(obj).ok
  with pytest.raises(FileNotFoundError):
    validate(tmp_path / "none.json")
  res = validate([1, 2])
  assert not res.ok and res.errors[0].pointer == ""


def test_a_diagnostics_bundle_is_recognised_and_checked_with_its_own_schema(tmp_path):
  good = {"variable_importance": [{"predictor": "sst", "value": 0.7}]}
  res = validate(good)
  assert res.ok and res.schemas == ["diagnostics-1.1.0"] and res.kind == "diagnostics"
  bad = {"response_curves": [{"predictor": "sst", "x": [1, 2], "y": [1]}]}
  res = validate(bad)
  assert [(e.rule, e.pointer) for e in res.errors] == [("diagnostics-equal-lengths", "/response_curves/0/y")]


# ---- STAC core and the other extensions ----

def test_core_errors_are_reported_with_stage_core_and_core_can_be_left_out():
  item = make_item()
  del item["geometry"]
  res = validate(item)
  assert not res.ok and {e.stage for e in res.errors} == {"core"} and "stac-core-1.1.0" in res.checks
  assert any("geometry" in e.message for e in res.errors)
  off = validate(item, core=False)
  assert off.ok and "stac-core: not asked for (core=False)" in off.skipped and "stac-core-1.1.0" not in off.checks


def test_a_schema_that_is_not_bundled_is_listed_as_skipped_never_silently():
  item = make_item()
  item["stac_version"] = "1.0.0"
  item["stac_extensions"].append("https://stac-extensions.github.io/web-map-links/v1.3.0/schema.json")
  item["stac_extensions"].append("https://stac-extensions.github.io/projection/v2.0.0/schema.json")
  res = validate(item)
  assert res.ok and "projection-v2.0.0" in res.checks and "stac-core-1.0.0" not in res.checks
  assert len(res.skipped) == 2
  assert any(k.startswith("stac-core-1.0.0") and "network=True" in k for k in res.skipped)
  assert any(k.startswith("web-map-links-v1.3.0") and "not bundled" in k for k in res.skipped)


def test_an_error_in_another_declared_extension_is_reported_against_that_extension():
  item = make_item()
  item["stac_extensions"].append("https://stac-extensions.github.io/projection/v2.0.0/schema.json")
  item["properties"]["proj:shape"] = "wide"
  res = validate(item)
  assert not res.ok and [(e.stage, e.schema) for e in res.errors] == [("extension", "projection-v2.0.0")]
  assert res.errors[0].pointer == "/properties/proj:shape"


# ---- the result ----

def test_the_result_serialises_summarises_and_raises():
  res = validate(make_item({**SDM, "sdm:response_type": "likelihood"}))
  d = res.to_dict()
  assert d["ok"] is False and d["achieved"] == "invalid" and d["level"] == "valid" and d["schemas"] == ["sdm-1.1.0"]
  assert d["errors"][0]["pointer"] == "/properties/sdm:response_type" and "message" in d["errors"][0]
  json.dumps(d)
  assert res.summary().splitlines()[0].startswith("INVALID (invalid; 1 error")
  assert "/properties/sdm:response_type" in res.summary()
  with pytest.raises(ValueError, match="sdm:response_type"):
    res.raise_for_errors()
  ok = validate(make_item())
  assert ok.raise_for_errors() is ok and ok.summary().startswith("ok (valid; 0 errors")
  assert str(Issue("/a", "is wrong", rule="x")) == "/a: is wrong"
  assert isinstance(ok, ValidationResult) and ok.achieved == "valid"


# ---- advice ----

def test_advice_never_makes_a_document_invalid_and_can_be_turned_off():
  res = validate(make_item())
  assert res.ok and set(rules(res)) == {"predictors", "evaluation", "report", "checksum"}
  assert {a.stage for a in res.advice} == {"advice"}
  assert validate(make_item(), advice=False).advice == []


def full_item():
  """an Item that follows every recommendation."""
  sdm = s.describe("probability", "gam", "Example Marine Institute", taxon="Gadus morhua",
                   predictors=[s.predictor("sst", asset="sst"), "depth"],
                   evaluation=s.evaluation([s.metric("auc", 0.9, "cv")]))
  sha = "1220" + "ab" * 32
  return make_item(sdm, data={"href": "https://example.org/cod.tif", "roles": ["data"], "file:checksum": sha},
                   se={"href": "https://example.org/se.tif", "roles": ["uncertainty"], "sdm:uncertainty_type": "se",
                       "sdm:of": "data", "file:checksum": sha},
                   sst={"href": "https://example.org/sst.tif", "roles": ["predictor"], "sdm:predictor": "sst"},
                   diagnostics={"href": "https://example.org/d.json", "roles": ["diagnostic"],
                                "sdm:diagnostic": "bundle"},
                   odmap={"href": "https://example.org/odmap.csv", "roles": ["report"],
                          "sdm:report_standard": "odmap"})


def test_an_item_that_follows_the_recommendations_gets_no_advice():
  res = validate(full_item())
  assert res.ok and res.advice == []


def change(fn):
  item = full_item()
  fn(item)
  res = validate(item, core=False)
  assert res.ok, res.summary()
  return [(a.rule, a.pointer) for a in res.advice]


@pytest.mark.parametrize("fn, expected", [
  (lambda i: i["properties"].pop("sdm:predictors"), [("predictors", "/properties/sdm:predictors")]),
  (lambda i: i["properties"].pop("sdm:evaluation"), [("evaluation", "/properties/sdm:evaluation")]),
  (lambda i: i["properties"]["sdm:evaluation"]["metrics"][0].pop("partition"),
   [("evaluation-partition", "/properties/sdm:evaluation/metrics")]),
  (lambda i: i["properties"]["sdm:evaluation"]["metrics"][0].update(partition="train"),
   [("evaluation-held-out", "/properties/sdm:evaluation/metrics")]),
  (lambda i: i["assets"].pop("diagnostics"), [("diagnostics", "/assets")]),
  (lambda i: i["assets"]["diagnostics"].update({"sdm:diagnostic": "roc"}), [("diagnostics", "/assets")]),
  (lambda i: i["assets"]["diagnostics"].pop("sdm:diagnostic"), [("diagnostics", "/assets"),
                                                               ("diagnostic-kind", "/assets/diagnostics")]),
  (lambda i: i["assets"].update(rc={"href": "https://example.org/rc.png", "roles": ["diagnostic"],
                                    "sdm:diagnostic": "response_curve"}),
   [("diagnostic-predictor", "/assets/rc")]),
  (lambda i: i["assets"]["sst"].update({"sdm:predictor": "sss"}), [("predictor-name", "/assets/sst/sdm:predictor")]),
  (lambda i: i["assets"]["sst"].pop("sdm:predictor"), [("predictor-name", "/assets/sst")]),
  (lambda i: i["properties"]["sdm:predictors"][0].update(asset="nope"),
   [("predictor-asset", "/properties/sdm:predictors/0/asset")]),
  (lambda i: i["properties"]["sdm:predictors"].append("depth"), [("predictor-name", "/properties/sdm:predictors")]),
  (lambda i: i["assets"]["se"].pop("sdm:uncertainty_type"), [("uncertainty-type", "/assets/se")]),
  (lambda i: (i["assets"]["se"].pop("sdm:of"),
              i["assets"].update(d2={"href": "https://example.org/2.tif", "roles": ["data"], "file:checksum": "12"}),
              i["assets"].update(d3={"href": "https://example.org/3.tif", "roles": ["data"], "file:checksum": "12"})),
   [("uncertainty-of", "/assets/se")]),
  (lambda i: i["assets"]["se"].update({"sdm:uncertainty_type": "ci_lower"}), [("uncertainty-level", "/assets/se")]),
  (lambda i: i["assets"]["se"].update({"sdm:of": "nope"}), [("of-key", "/assets/se/sdm:of")]),
  (lambda i: i["properties"].pop("sdm:taxon"), [("taxon", "/properties/sdm:taxon")]),
  (lambda i: i["assets"]["data"].update({"sdm:h3_resolution": 5}), [("deprecated", "/assets/data/sdm:h3_resolution")]),
  (lambda i: i["assets"]["data"].update({"sdm:spatial_key": {"column": "cell", "scheme": "h3"},
                                         "sdm:value_column": "v"}),
   [("spatial-key", "/assets/data/sdm:spatial_key")]),
  (lambda i: i["assets"]["data"].update({"sdm:spatial_key": {"column": "id", "scheme": "places"},
                                         "sdm:value_column": "v"}),
   [("spatial-key", "/assets/data/sdm:spatial_key")]),
  # the level of an interval bound or a quantile (1.1.0)
  (lambda i: i["assets"]["se"].update({"sdm:uncertainty_type": "quantile"}), [("uncertainty-level", "/assets/se")]),
  (lambda i: i["assets"]["se"].update({"sdm:uncertainty_level": 0.95}),
   [("uncertainty-level-type", "/assets/se/sdm:uncertainty_level")]),
  (lambda i: i["assets"]["data"].update({"sdm:uncertainty_level": 0.5}),
   [("uncertainty-level-type", "/assets/data/sdm:uncertainty_level")]),
  # the value column of a table asset (1.1.0)
  (lambda i: i["assets"]["data"].update({"type": "application/vnd.apache.parquet"}), [("value-column", "/assets/data")]),
  (lambda i: i["assets"]["se"].update({"table:columns": [{"name": "se", "type": "double"}]}),
   [("value-column", "/assets/se")]),
  (lambda i: i["assets"]["data"].update({"sdm:spatial_key": {"column": "cell", "scheme": "h3", "resolution": 5}}),
   [("value-column", "/assets/data")]),
  (lambda i: i["assets"]["data"].update({"type": "application/vnd.apache.parquet", "sdm:value_column": "p",
                                         "table:columns": [{"name": "cell"}, {"name": "prob"}]}),
   [("value-column-name", "/assets/data/sdm:value_column")]),
  # the areas that limit the model (1.1.0): a geometry a client can fetch, and an asset that is there
  (lambda i: i["properties"].update({"sdm:areas": [{"roles": ["mask"], "scheme": "eez"}]}),
   [("area-geometry", "/properties/sdm:areas/0")]),
  (lambda i: i["properties"].update({"sdm:areas": [
    {"roles": ["mask"], "href": "https://example.org/eez.parquet"},
    {"roles": ["background"], "ids": ["fao:27"]}]}), [("area-geometry", "/properties/sdm:areas/1")]),
  (lambda i: i["properties"].update({"sdm:areas": [{"roles": ["mask"], "gazetteer": "https://example.org/places"}]}),
   [("area-geometry", "/properties/sdm:areas/0")]),
  (lambda i: i["properties"].update({"sdm:areas": [{"roles": ["mask"], "asset": "range"}]}),
   [("area-asset", "/properties/sdm:areas/0/asset")]),
  (lambda i: i["properties"].update({"sdm:areas": [{"roles": ["mask"], "asset": "sst"}]}),
   [("area-role", "/assets/sst")]),
  (lambda i: i["assets"].update(range={"href": "https://example.org/range.parquet", "roles": ["area"]}),
   [("area-role", "/assets/range")]),
  (lambda i: i["assets"]["odmap"].pop("sdm:report_standard"), [("report-standard", "/assets/odmap")]),
  (lambda i: i["assets"].pop("odmap"), [("report", "/assets")]),
  (lambda i: i["assets"]["se"].pop("file:checksum"), [("checksum", "/assets")]),
], ids=lambda v: v[0][0] + ("" if len(v) == 1 else f"+{len(v) - 1}") if isinstance(v, list) else None)
def test_each_recommendation_not_followed_is_one_piece_of_advice_at_its_pointer(fn, expected):
  got = change(fn)
  assert [r for r, _ in got] == [r for r, _ in expected]
  assert all(want is None or ptr == want for (_, ptr), (_, want) in zip(got, expected))


@pytest.mark.parametrize("fn", [
  lambda i: i["assets"]["se"].update({"sdm:uncertainty_type": "ci_lower", "sdm:uncertainty_level": 0.95}),
  lambda i: i["assets"]["se"].update({"sdm:uncertainty_type": "quantile", "sdm:uncertainty_level": 0.05}),
  lambda i: i["assets"]["data"].update({"type": "application/vnd.apache.parquet", "sdm:value_column": "prob",
                                        "table:columns": [{"name": "cell"}, {"name": "prob"}]}),
  lambda i: i["assets"]["data"].update({"type": "application/vnd.apache.parquet", "sdm:value_column": "prob"}),
  # an area is named by gazetteer identifiers, by an asset with role area, or by an href; reviews ask for nothing
  lambda i: i["properties"].update({"sdm:areas": [
    {"roles": ["background", "mask"], "gazetteer": "https://example.org/places", "ids": ["fao:27", 21]}]}),
  lambda i: (i["properties"].update({"sdm:areas": [{"roles": ["mask"], "asset": "range"}]}),
             i["assets"].update(range={"href": "https://example.org/range.parquet", "roles": ["area"]})),
  lambda i: i["properties"].update({"sdm:areas": [{"roles": ["mask"], "href": "https://example.org/eez.parquet"}]}),
  lambda i: i["properties"].update({"sdm:reviews": [{"reviewer": {"id": "https://orcid.org/0000-0002-1825-0097"},
                                                     "date": "2026-11-20"}]}),
  # a raster has bands, not a value column; a table that is not data (the item index, a taxa list) is not asked
  lambda i: i["assets"]["data"].update({"type": "image/tiff; application=geotiff; profile=cloud-optimized"}),
  lambda i: i["assets"].update(taxa={"href": "https://example.org/taxa.parquet", "roles": ["taxa"],
                                     "type": "application/vnd.apache.parquet"}),
])
def test_the_level_and_the_value_column_used_as_the_specification_says_get_no_advice(fn):
  assert change(fn) == []


def test_the_value_column_is_not_asked_of_a_1_0_0_document():
  sdm10 = s.describe("probability", "gam", "Example Marine Institute", taxon="Gadus morhua", version="1.0.0")
  table = {"href": "https://example.org/cod.parquet", "roles": ["data"], "type": "application/vnd.apache.parquet"}
  res = validate(make_item(sdm10, _spec.SDM_1_0_0, data=dict(table)), core=False)
  assert res.ok and "value-column" not in rules(res)   # 1.0.0 has no such field
  assert "value-column" in rules(validate(make_item(data=dict(table)), core=False))


def test_the_specifications_own_fixtures_for_the_two_fields_get_none_of_this_advice():
  for name in ("valid/item-value-column.json", "valid/item-uncertainty-level.json"):
    res = validate(json.loads((_spec.conformance_dir() / name).read_text()), core=False)
    assert res.ok and not {"value-column", "value-column-name", "uncertainty-level", "uncertainty-level-type"} & set(
      rules(res)), (name, res.summary())


def test_the_advice_on_an_area_says_what_is_missing_and_the_specifications_fixtures_get_none():
  item = full_item()
  item["properties"]["sdm:areas"] = [{"roles": ["mask"], "scheme": "eez"}, {"roles": ["mask"], "ids": [3]},
                                     {"roles": ["mask"], "asset": "nope"}]
  res = validate(item, core=False)
  assert res.ok
  a, b, c = res.advice
  assert a.message == ("the area gives no geometry a client can fetch: give gazetteer with ids (preferred), or asset, "
                       "or href")
  assert b.message.endswith("(ids without gazetteer do not say where they resolve)")
  assert (c.rule, c.message, c.actual) == ("area-asset", "'nope' is not an asset key of this document", "nope")
  for name in ("valid/item-areas.json", "valid/item-reviews.json"):
    res = validate(json.loads((_spec.conformance_dir() / name).read_text()), core=False)
    assert res.ok and not {"area-geometry", "area-asset", "area-role"} & set(rules(res)), (name, res.summary())
  am = validate(json.loads((_spec.examples_dir() / "item-am-static.json").read_text()), core=False)
  assert am.ok and not {"area-geometry", "area-asset", "area-role"} & set(rules(am))


def test_the_areas_of_a_collection_are_advised_against_the_collections_own_assets():
  coll = {"type": "Collection", "stac_version": "1.1.0", "stac_extensions": [_spec.SDM_1_1_0], "id": "c",
          "description": "d", "license": "CC-BY-4.0", "links": [],
          "extent": {"spatial": {"bbox": [[-10, 40, 0, 50]]}, "temporal": {"interval": [[None, None]]}},
          **SDM, "sdm:areas": [{"roles": ["mask"], "asset": "range"}, {"roles": ["background"]}],
          "assets": {"range": {"href": "https://example.org/range.parquet", "roles": ["area"]}}}
  res = validate(coll, core=False)
  assert res.ok and [(a.rule, a.pointer) for a in res.advice if a.rule.startswith("area")] == [
    ("area-geometry", "/sdm:areas/1")]
  del coll["assets"]
  assert ("area-asset", "/sdm:areas/0/asset") in [(a.rule, a.pointer) for a in validate(coll, core=False).advice]


def test_advice_for_multi_taxon_surfaces_and_a_describedby_link():
  rich = s.describe("richness", "stack", "Example Agency", taxa=["Gadus morhua", "Clupea harengus"],
                    aggregation=s.aggregation("sum", n_taxa=3), predictors=["sst"],
                    evaluation=s.evaluation([s.metric("auc", 0.8, "cv")]))
  item = make_item(rich)
  item["links"].append({"rel": "describedby", "href": "https://example.org/rmm.json"})
  res = validate(item, core=False)
  assert ("n-taxa", "/properties/sdm:aggregation/n_taxa") in [(a.rule, a.pointer) for a in res.advice]
  assert "report" not in rules(res) and "taxon" not in rules(res)
  n = [a for a in res.advice if a.rule == "n-taxa"][0]
  assert (n.expected, n.actual) == (2, 3)
  no_agg = make_item({k: v for k, v in rich.items() if k != "sdm:aggregation"})
  assert "aggregation" in rules(validate(no_agg, core=False))


def test_a_range_polygon_is_not_asked_for_predictors_or_an_evaluation():
  item = make_item(s.describe("range", "expert_range_polygon", "Example Agency", taxon="Gadus morhua"))
  assert set(rules(validate(item))) == {"checksum"}


# ---- a catalog tree ----

def write_tree(root, break_item=False):
  a, b = make_item(), make_item()
  b["id"] = "b"
  if break_item:
    b["properties"]["sdm:response_type"] = "likelihood"
  coll = s.collection("cod", "Cod", [a], license="CC-BY-4.0")
  s.write_catalog(s.catalog("demo", "Demo"), root, {"cod": (coll, [a, b])}, index=False)
  return root


def test_a_folder_or_its_catalog_json_is_validated_as_a_tree(tmp_path):
  root = write_tree(tmp_path / "ok")
  for target in (root, root / "catalog.json", str(root)):
    res = validate(target)
    assert res.ok and res.documents == 4 and res.kind == "tree"
  bad = validate(write_tree(tmp_path / "bad", break_item=True))
  assert not bad.ok and len(bad.errors) == 1
  e = bad.errors[0]
  assert e.path == "cod/items/b.json" and e.pointer == "/properties/sdm:response_type"
  assert str(e).startswith("cod/items/b.json: /properties/sdm:response_type")
  assert all(a.path for a in bad.advice)


def test_a_tree_with_a_link_to_a_missing_document_is_an_error(tmp_path):
  root = write_tree(tmp_path / "t")
  (root / "cod" / "items" / "b.json").unlink()
  res = validate(root)
  assert not res.ok and res.documents == 3
  assert [(e.rule, e.path, e.pointer) for e in res.errors] == [("broken-link", "cod/collection.json", "/links/3/href")]
  assert "./items/b.json" in res.errors[0].message


# ---- conformant: the native asset checks ----

@pytest.fixture(scope="module")
def site(tmp_path_factory):
  """a folder holding an Item `cod.json` with a COG, a keyed Parquet table and a PMTiles file, and a plain GeoTIFF."""
  d = tmp_path_factory.mktemp("site")
  a = np.random.default_rng(1).random((600, 800)).astype("float32")
  with rasterio.open(d / "plain.tif", "w", driver="GTiff", height=600, width=800, count=1, dtype="float32",
                     crs="EPSG:4326", transform=from_origin(-98, 31, 0.0225, 0.0217), nodata=-9999) as ds:
    ds.write(a, 1)
  convert.to_cog(d / "plain.tif", d / "surface.tif", web_mercator=False)
  kt = convert.keyed_table(pd.DataFrame({"cell": ["85283473fffffff", "85283447fffffff"], "v": [1.0, 2.0]}), "cell",
                           "h3", dst=d / "cells.parquet")
  (d / "zones.pmtiles").write_bytes(b"PMTiles\x03" + b"\0" * 200)
  item = s.item_from_raster(d / "surface.tif", SDM, id="cod", datetime="2019-01-01T00:00:00Z")
  item["assets"]["cells"] = {"href": "./cells.parquet", "type": "application/vnd.apache.parquet", "roles": ["data"],
                             "sdm:spatial_key": kt["sdm:spatial_key"], "table:columns": kt["table:columns"]}
  item["assets"]["tiles"] = {"href": "./zones.pmtiles", "type": "application/vnd.pmtiles", "roles": ["visual"]}
  s.add_file_info(item, d)
  (d / "cod.json").write_text(json.dumps(item))
  return d, item


def conformance(res):
  return [(e.rule, e.pointer) for e in res.errors if e.stage == "conformance"]


def test_an_item_with_sound_local_assets_is_conformant(site):
  d, item = site
  res = validate(d / "cod.json", "conformant")
  assert res.ok and res.achieved == "conformant" and res.level == "conformant"
  assert res.checks[-1] == "assets: native (range probe, layout, size, checksum)"
  assert validate(item, "conformant", base_href=str(d / "cod.json")).achieved == "conformant"
  assert validate(d / "cod.json").achieved == "valid"   # the level asked for bounds the level reported


def test_over_http_the_assets_are_probed_with_range_requests(site, serve):
  d, item = site
  url, handler = serve(d)
  res = validate(f"{url}/cod.json", "conformant")
  assert res.ok and res.achieved == "conformant", res.summary()
  got = [(p, status) for _, p, status in handler.log]
  assert ("/cod.json", 200) in got and ("/surface.tif", 206) in got and ("/cells.parquet", 206) in got
  assert ("/zones.pmtiles", 206) in got
  # the Parquet footer is read in ranges: the table is never downloaded whole except to verify its checksum
  assert [status for p, status in got if p == "/cells.parquet"].count(200) <= 1


def test_a_host_that_ignores_range_is_valid_but_not_conformant(site, serve):
  d, item = site
  url, _ = serve(d, ranges=False)
  res = validate(item, "conformant", base_href=f"{url}/cod.json")
  assert not res.ok and res.achieved == "valid"
  got = conformance(res)
  assert ("asset-range", "/assets/data/href") in got and ("asset-range", "/assets/cells/href") in got
  assert ("asset-range", "/assets/tiles/href") in got
  rng = [e for e in res.errors if e.rule == "asset-range"][0]
  assert "200, not 206" in rng.message and "Range header" in rng.fix_hint


def test_each_broken_asset_is_one_conformance_error_at_its_pointer(site, serve):
  d, item = site
  url, _ = serve(d)
  bad = copy.deepcopy(item)
  bad["assets"]["data"]["href"] = "./plain.tif"
  bad["assets"]["cells"]["sdm:spatial_key"] = {"column": "h3", "scheme": "h3", "resolution": 5}
  bad["assets"]["cells"]["table:columns"] = [{"name": "cell", "type": "string"}, {"name": "nope", "type": "string"}]
  bad["assets"]["cells"]["file:size"] += 1
  bad["assets"]["tiles"]["href"] = "./cells.parquet"
  bad["assets"]["tiles"].pop("file:size"), bad["assets"]["tiles"].pop("file:checksum")
  bad["assets"]["gone"] = {"href": "./gone.tif", "type": item["assets"]["data"]["type"], "roles": ["data"]}
  bad["assets"]["notpq"] = {"href": "./zones.pmtiles", "type": "application/vnd.apache.parquet", "roles": ["data"]}
  res = validate(bad, "conformant", base_href=f"{url}/cod.json")
  assert res.achieved == "valid" and conformance(res) == [
    ("asset-size", "/assets/data/file:size"), ("asset-cog", "/assets/data"),
    ("asset-checksum", "/assets/data/file:checksum"),
    ("asset-size", "/assets/cells/file:size"),
    ("asset-spatial-key", "/assets/cells/sdm:spatial_key/column"),
    ("asset-columns", "/assets/cells/table:columns/1/name"),
    ("asset-pmtiles", "/assets/tiles"), ("asset-reachable", "/assets/gone/href"), ("asset-parquet", "/assets/notpq")]
  size = [e for e in res.errors if e.rule == "asset-size"][0]
  assert size.expected == (d / "plain.tif").stat().st_size and size.actual == item["assets"]["data"]["file:size"]
  assert "not tiled" in [e for e in res.errors if e.rule == "asset-cog"][0].message
  assert "HTTP 404" in [e for e in res.errors if e.rule == "asset-reachable"][0].message


def test_a_relative_href_with_nothing_to_resolve_it_against_is_said_so(site):
  _, item = site
  res = validate(item, "conformant")
  assert conformance(res) == [("asset-reachable", f"/assets/{k}/href") for k in ("data", "cells", "tiles")]
  assert "pass base_href" in res.errors[0].message


def test_a_file_too_large_to_download_has_its_checksum_skipped_not_assumed(site, serve):
  d, item = site
  url, _ = serve(d)
  res = validate(item, "conformant", base_href=f"{url}/cod.json", max_checksum_bytes=1000)
  assert res.ok and res.achieved == "conformant"
  assert any(k.startswith("assets/data: checksum not verified") for k in res.skipped)
  assert not any("assets/tiles" in k for k in res.skipped)   # 208 bytes: verified


def test_an_item_without_assets_is_conformant_with_a_note():
  item = make_item()
  item["assets"] = {}
  res = validate(item, "conformant", core=False)
  assert res.achieved == "conformant" and "assets: none to check" in res.checks


# ---- conformant: rashid ----

def cog_tree(tmp_path):
  src = tmp_path / "src.tif"
  a = np.random.default_rng(1).random((600, 800)).astype("float32")
  with rasterio.open(src, "w", driver="GTiff", height=600, width=800, count=1, dtype="float32", crs="EPSG:4326",
                     transform=from_origin(-98, 31, 0.0225, 0.0217), nodata=-9999) as ds:
    ds.write(a, 1)
  root = tmp_path / "cat"
  cog = convert.to_cog(src, root / "cod" / "items" / "surface.tif", web_mercator=False)["cog"]
  item = s.item_from_raster(cog, SDM, id="cod", datetime="2019-01-01T00:00:00Z")
  s.write_catalog(s.catalog("demo", "Demo"), root, {"cod": (s.collection("cod", "Cod", [item], license="CC-BY-4.0"),
                                                           [item])})
  return root, src


def test_rashid_judges_a_catalog_root_and_a_cog_written_by_to_cog_passes(tmp_path):
  pytest.importorskip("rashid_core")
  root, _ = cog_tree(tmp_path)
  res = validate(root, "conformant", engine="rashid")
  assert res.ok and res.achieved == "conformant", res.summary()
  assert any(c.startswith("assets: rashid-core") for c in res.checks)
  assert validate(root, "conformant").checks[-1].startswith("assets: rashid-core")   # auto: rashid when installed
  native = validate(root, "conformant", engine="native")
  assert native.achieved == "conformant" and any(c.startswith("assets: native") for c in native.checks)
  assert not any(c.startswith("assets: rashid") for c in native.checks)


def test_rashid_findings_keep_their_rule_id_pointer_and_fix_hint(tmp_path):
  pytest.importorskip("rashid_core")
  root, src = cog_tree(tmp_path)
  (root / "cod" / "items" / "surface.tif").write_bytes(src.read_bytes())   # a plain GeoTIFF in the COG's place
  res = validate(root, "conformant", engine="rashid")
  assert not res.ok and res.achieved == "valid"
  found = {e.rule: e for e in res.errors if e.stage == "conformance"}
  assert {"PTL-DAT-001", "PTL-DAT-002", "PTL-DAT-004"} <= set(found)
  assert all(e.path == "cod/items/cod.json" and e.pointer.startswith("/assets/data") for e in found.values())
  assert found["PTL-DAT-002"].pointer == "/assets/data/file:size"
  assert found["PTL-DAT-002"].expected == src.stat().st_size and "not tiled" in found["PTL-DAT-004"].message
  from stacsdm4py.validate import RASHID_DISABLED
  assert not set(found) & RASHID_DISABLED


def fake_rashid(monkeypatch, version, findings=()):
  """a stand-in for rashid_core with the 0.5.1 surface this package uses; returns what `validate` was called with."""
  import enum
  import types

  from stacsdm4py import _conformance, _util

  class Severity(enum.Enum):
    ERROR, WARNING, INFO = "error", "warning", "info"

  seen = {}

  def fake_validate(root, *, options=None):
    seen.update(root=root, options=options)
    return types.SimpleNamespace(findings=[
      types.SimpleNamespace(**{"object_id": None, "data": None, "fix_hint": None, "expected": None, "actual": None,
                               **f, "severity": Severity(f["severity"])}) for f in findings])

  fake = types.SimpleNamespace(validate=fake_validate, RulesConfig=lambda disabled: ("rules", disabled),
                               ValidationOptions=lambda **kw: kw)
  monkeypatch.setattr(_util, "need", lambda module, extra, what: fake)
  monkeypatch.setattr(_conformance, "rashid_version", lambda: version)
  return seen


def test_a_rashid_finding_maps_to_an_issue_by_the_tools_own_severity_with_its_fix_hint(tmp_path, monkeypatch):
  from stacsdm4py import _conformance
  seen = fake_rashid(monkeypatch, "9.9.9", [
    dict(rule_id="PTL-DAT-004", severity="error", message="not a COG", path="cod/items/cod.json",
         json_pointer="/assets/data/type", fix_hint="rewrite it with rio cogeo create", expected="COG", actual="GTiff"),
    dict(rule_id="PTL-DAT-030", severity="warning", message="row groups are large", path="cod/collection.json",
         json_pointer="/assets/items"),
    dict(rule_id="PTL-DAT-031", severity="info", message="no page index", path="cod/collection.json",
         json_pointer="/assets/items")])
  res = ValidationResult(level="conformant")
  _conformance.run_rashid(tmp_path, res)
  e = res.errors[0]
  assert (e.rule, e.pointer, e.path, e.stage) == ("PTL-DAT-004", "/assets/data/type", "cod/items/cod.json",
                                                  "conformance")
  assert (e.fix_hint, e.expected, e.actual) == ("rewrite it with rio cogeo create", "COG", "GTiff")
  assert len(res.errors) == 1 and res.ok is False
  assert [(a.rule, a.stage, a.path) for a in res.advice] == [("PTL-DAT-030", "advice", "cod/collection.json"),
                                                            ("PTL-DAT-031", "advice", "cod/collection.json")]
  assert res.checks == ["assets: rashid-core 9.9.9 (data passes)"]
  opts = seen["options"]
  # the data pass only: Portolan's structural, extension and schema passes and its metadata rules are off
  assert (opts["data"], opts["structural"], opts["extensions"], opts["schema"]) == (True, False, False, False)
  assert opts["rules"] == ()   # rashid: an empty sequence skips its metadata rules (None would select them)
  from stacsdm4py.validate import RASHID_DISABLED
  assert opts["config"] == ("rules", frozenset(RASHID_DISABLED)) and seen["root"] == str(tmp_path)


def test_the_options_this_package_passes_exist_in_the_installed_rashid():
  """against the real library: the names used by run_rashid are fields of rashid-core's own dataclasses."""
  rc = pytest.importorskip("rashid_core")
  import dataclasses
  import inspect

  from stacsdm4py import _conformance
  from stacsdm4py.validate import RASHID_DISABLED
  assert _conformance.rashid_too_old() is None, _conformance.rashid_too_old()
  opts = {f.name for f in dataclasses.fields(rc.ValidationOptions)}
  assert {"config", "rules", "structural", "extensions", "schema", "data", "live"} <= opts
  assert "an empty sequence skips them" in rc.ValidationOptions.__doc__   # what rules=() relies on
  assert {f.name for f in dataclasses.fields(rc.RulesConfig)} >= {"disabled"}
  assert {"rule_id", "severity", "message", "path", "json_pointer", "fix_hint", "expected", "actual"} <= {
    f.name for f in dataclasses.fields(rc.Finding)}
  assert list(inspect.signature(rc.validate).parameters) == ["catalog_path", "options"]
  assert {s.value for s in rc.Severity} == {"error", "warning", "info"}
  assert RASHID_DISABLED <= set(rc.CHECKS)   # every rule this package turns off is a rule rashid has


def test_an_older_rashid_is_refused_with_a_clear_message_and_auto_falls_back_to_the_native_checks(tmp_path, monkeypatch):
  from stacsdm4py import _conformance
  assert _conformance.rashid_too_old("0.5.1") is None and _conformance.rashid_too_old("0.6.0") is None
  assert _conformance.rashid_too_old("1.0") is None
  msg = _conformance.rashid_too_old("0.1.8")
  assert "rashid-core 0.1.8 is installed" in msg and "0.5.1 or later" in msg and "stacsdm4py[rashid]" in msg
  root, _ = cog_tree(tmp_path)
  seen = fake_rashid(monkeypatch, "0.1.8")
  with pytest.raises(RuntimeError, match="rashid-core 0.1.8 is installed.*0.5.1 or later"):
    validate(root, "conformant", engine="rashid")
  res = validate(root, "conformant")   # engine="auto"
  assert res.achieved == "conformant" and any(c.startswith("assets: native") for c in res.checks)
  assert any(k.startswith("rashid: rashid-core 0.1.8 is installed") and "native asset checks" in k for k in res.skipped)
  assert seen == {}   # the old library was never called


def test_asking_for_rashid_without_it_names_the_extra(tmp_path, monkeypatch):
  import importlib

  from stacsdm4py import _util
  real = importlib.import_module
  monkeypatch.setattr(_util.importlib, "import_module",
                      lambda name, *a, **k: (_ for _ in ()).throw(ImportError(name)) if name.startswith("rashid")
                      else real(name, *a, **k))
  root = write_tree(tmp_path / "t")
  with pytest.raises(_util.MissingExtra, match=r"stacsdm4py\[rashid\]"):
    validate(root, "conformant", engine="rashid")


def test_an_extension_declared_but_not_used_is_one_error_not_one_per_schema_branch():
  """regression (live Atlas items, 2026-12-02): datacube declared without cube:dimensions came out as six lines, one
  per anyOf branch, and told an Item it should have been a Collection."""
  item = make_item(data={"href": "https://example.org/a.tif", "roles": ["data"]},
                   other={"href": "https://example.org/b.tif", "roles": ["data"]})
  item["stac_extensions"].append("https://stac-extensions.github.io/datacube/v2.2.0/schema.json")
  res = validate(item, advice=False)
  assert [(e.pointer, e.message, e.schema, e.stage) for e in res.errors] == [
    ("/properties/cube:dimensions", "cube:dimensions is required", "datacube-v2.2.0", "extension")]
  del item["geometry"]
  assert [e.pointer for e in validate(item, advice=False).errors if e.stage == "core"] == ["/geometry"]
