"""diagnostics.py: the diagnostics bundle (response curves, variable importance, evaluation) and diagnostic assets."""

import json

import numpy as np
import pystac
import pytest

from stacsdm4py import _spec, diagnostics as dg
from stacsdm4py.describe import describe
from stacsdm4py.validate import validate

X = [0.0, 10.0, 20.0]
EVAL = {"metrics": [{"name": "auc", "value": 0.9, "partition": "cv"}],
        "roc": {"fpr": [0, 0.2, 1], "tpr": [0, 0.8, 1]}}


def item(**sdm):
  return {"type": "Feature", "stac_version": "1.1.0", "stac_extensions": [_spec.SDM_1_1_0], "id": "cod",
          "geometry": None, "properties": {"datetime": "2020-01-01T00:00:00Z",
                                           **describe("probability", "gam", "Example Institute", **sdm)},
          "links": [], "assets": {}}


def test_the_spec_example_bundle_is_valid():
  for p in (_spec.examples_dir() / "diagnostics").glob("*.json"):
    assert dg.validate_diagnostics(json.loads(p.read_text())).ok


def test_a_bundle_is_built_validated_and_written(tmp_path):
  b = dg.diagnostics_bundle(
    tmp_path / "d" / "diagnostics.json", title="Cod GAM",
    response_curves={"sst": (X, [0.1, 0.5, 0.2]), "depth": {"x": X, "y": [0.3, 0.2, 0.1], "unit": "m",
                                                           "type": "partial", "lower": [0.2, 0.1, 0.0],
                                                           "upper": [0.4, 0.3, 0.2]}},
    variable_importance={"sst": 0.7, "depth": (0.3, 0.05)}, importance_metric="permutation", evaluation=EVAL)
  assert b["$schema"] == _spec.DIAGNOSTICS_1_1_0 and b["title"] == "Cod GAM"
  assert b["response_curves"][0] == {"predictor": "sst", "x": X, "y": [0.1, 0.5, 0.2]}
  assert b["response_curves"][1]["type"] == "partial" and b["response_curves"][1]["unit"] == "m"
  assert b["variable_importance"] == [{"predictor": "sst", "value": 0.7, "metric": "permutation"},
                                      {"predictor": "depth", "value": 0.3, "sd": 0.05, "metric": "permutation"}]
  assert json.loads((tmp_path / "d" / "diagnostics.json").read_text()) == b
  assert validate(tmp_path / "d" / "diagnostics.json").ok


def test_numpy_arrays_are_written_as_lists_and_nan_as_null():
  b = dg.diagnostics_bundle(response_curves=[{"predictor": "sst", "x": np.array([1.0, 2.0]),
                                              "y": np.array([np.nan, np.float32(0.5)])}])
  assert b["response_curves"][0]["x"] == [1.0, 2.0] and b["response_curves"][0]["y"] == [None, 0.5]
  json.dumps(b)


def test_a_bundle_needs_one_block_and_arrays_of_one_curve_of_one_length(tmp_path):
  p = tmp_path / "d.json"
  with pytest.raises(dg.DiagnosticsError):
    dg.diagnostics_bundle(p)
  with pytest.raises(dg.DiagnosticsError) as e:
    dg.diagnostics_bundle(p, response_curves={"sst": (X, [0.1, 0.5])})
  assert e.value.issues[0].pointer == "/response_curves/0/y" and "3" in str(e.value)
  with pytest.raises(dg.DiagnosticsError) as e:
    dg.diagnostics_bundle(p, response_curves={"sst": {"x": X, "y": X, "type": "wiggly"}})
  assert e.value.issues[0].pointer == "/response_curves/0/type"
  with pytest.raises(dg.DiagnosticsError) as e:
    dg.diagnostics_bundle(p, evaluation={"roc": {"fpr": [0, 1], "tpr": [0, 0.5, 1]}})
  assert e.value.issues[0].pointer == "/evaluation/roc/tpr"
  with pytest.raises(ValueError, match="key of the bundle itself"):
    dg.diagnostics_bundle(p, variable_importance={"sst": 1}, extra={"variable_importance": []})
  assert not p.exists()


def test_importance_to_predictors_carries_the_bundle_values_into_the_item_field():
  b = dg.diagnostics_bundle(variable_importance={"sst": 0.7, "depth": 0.3}, importance_metric="gain")
  assert dg.importance_to_predictors(b) == [{"name": "sst", "importance": {"value": 0.7, "metric": "gain"}},
                                            {"name": "depth", "importance": {"value": 0.3, "metric": "gain"}}]
  assert dg.importance_to_predictors(b, [{"name": "depth", "unit": "m"}, "chl"]) == [
    {"name": "depth", "unit": "m", "importance": {"value": 0.3, "metric": "gain"}}, {"name": "chl"}]


def test_add_diagnostic_attaches_a_bundle_with_role_kind_and_file_info(tmp_path):
  p = tmp_path / "diagnostics.json"
  dg.diagnostics_bundle(p, variable_importance={"sst": 1.0})
  it = dg.add_diagnostic(item(predictors=["sst"]), p, "bundle")
  a = it["assets"]["diagnostics"]
  assert a["href"] == "./diagnostics.json" and a["type"] == "application/json" and a["roles"] == ["diagnostic"]
  assert a["sdm:diagnostic"] == "bundle" and a["file:size"] == p.stat().st_size
  assert a["file:checksum"].startswith("1220") and len(a["file:checksum"]) == 68
  res = validate(it)
  assert res.ok and "diagnostics" not in [x.rule for x in res.advice]


def test_add_diagnostic_names_a_figure_after_its_kind_and_predictor(tmp_path):
  png = tmp_path / "rc_sst.png"
  png.write_bytes(b"\x89PNG\r\n\x1a\n")
  it = dg.add_diagnostic(item(predictors=["sst", {"name": "depth"}]), png, "response_curve", "sst",
                         href="https://example.org/rc_sst.png", title="SST response")
  assert it["assets"]["response_curve_sst"] == {
    "href": "https://example.org/rc_sst.png", "type": "image/png", "roles": ["diagnostic"], "title": "SST response",
    "sdm:diagnostic": "response_curve", "sdm:predictor": "sst", "file:size": 8,
    "file:checksum": it["assets"]["response_curve_sst"]["file:checksum"]}
  dg.add_diagnostic(it, tmp_path / "roc.svg", "roc", file_info=False)
  assert it["assets"]["roc"]["type"] == "image/svg+xml" and "file:size" not in it["assets"]["roc"]
  assert validate(it, core=False).ok


def test_add_diagnostic_refuses_what_would_not_be_a_usable_diagnostic(tmp_path):
  png = tmp_path / "f.png"
  png.write_bytes(b"x")
  it = item(predictors=["sst"])
  with pytest.raises(ValueError, match="give predictor"):
    dg.add_diagnostic(it, png, "response_curve")
  with pytest.raises(ValueError, match="'depth' is not in sdm:predictors"):
    dg.add_diagnostic(it, png, "response_curve", "depth")
  with pytest.raises(ValueError, match="give media_type"):
    dg.add_diagnostic(it, tmp_path / "f.figure", "roc")
  dg.add_diagnostic(it, png, "roc")
  with pytest.raises(ValueError, match="already in use"):
    dg.add_diagnostic(it, png, "roc")
  bad = tmp_path / "bad.json"
  bad.write_text(json.dumps({"response_curves": [{"predictor": "sst", "x": [1], "y": [1, 2]}]}))
  with pytest.raises(dg.DiagnosticsError):
    dg.add_diagnostic(it, bad, "bundle")
  with pytest.raises(FileNotFoundError):
    dg.add_diagnostic(it, tmp_path / "none.json", "bundle")
  assert list(it["assets"]) == ["roc"]


def test_add_diagnostic_takes_a_pystac_item(tmp_path):
  png = tmp_path / "vi.png"
  png.write_bytes(b"x")
  it = pystac.Item.from_dict(item(), migrate=False)
  dg.add_diagnostic(it, png, "variable_importance")
  a = it.assets["variable_importance"]
  assert a.roles == ["diagnostic"] and a.extra_fields["sdm:diagnostic"] == "variable_importance"
  assert a.extra_fields["file:size"] == 1 and any("file" in u for u in it.stac_extensions)
