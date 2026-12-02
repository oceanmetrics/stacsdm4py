"""describe.py: building the `sdm:` block. One test per rule; every refusal names the field by JSON Pointer."""

import json
import sys

import pytest

import stacsdm4py  # noqa: F401

d = sys.modules["stacsdm4py.describe"]   # the package attribute `describe` is the function
from stacsdm4py.describe import DescribeError

CORE = dict(response_type="probability", method="gam", source_authority="Example Marine Institute")


def test_the_four_required_fields_make_the_smallest_block_with_static_as_the_default_interval():
  assert d.describe(**CORE) == {
    "sdm:response_type": "probability", "sdm:method": "gam", "sdm:source_authority": "Example Marine Institute",
    "sdm:temporal_interval": "static"}


def test_every_keyword_lands_under_its_prefixed_name_and_none_is_left_out():
  b = d.describe("density", "density_surface_model", "Example Agency", "monthly", value_unit="animals_km2",
                 value_range=[0, 12.5], method_detail="tweedie", derived_from=["a", "b"], month=7, climatological=True,
                 env_datetime=["1993-01-01T00:00:00Z", None], taxon=d.taxon("Balaenoptera musculus", "blue whale",
                                                                            worms=137090, redlist_code="EN"),
                 predictors=["sst", d.predictor("depth", unit="m", temporal="static", importance=0.4,
                                                importance_metric="permutation")],
                 evaluation=d.evaluation([d.metric("auc", 0.91, "cv"), d.metric("tss", 0.6, "test", threshold=0.4)],
                                         "spatial blocks"),
                 sql_template="SELECT 1")
  assert b["sdm:taxon"] == {"scientific_name": "Balaenoptera musculus", "common_name": "blue whale",
                            "authorities": {"worms": 137090}, "redlist_code": "EN"}
  assert b["sdm:predictors"] == ["sst", {"name": "depth", "unit": "m", "temporal": "static",
                                         "importance": {"value": 0.4, "metric": "permutation"}}]
  assert b["sdm:evaluation"] == {"metrics": [{"name": "auc", "value": 0.91, "partition": "cv"},
                                             {"name": "tss", "value": 0.6, "partition": "test", "threshold": 0.4}],
                                 "notes": "spatial blocks"}
  assert b["sdm:env_datetime"] == ["1993-01-01T00:00:00Z", None] and b["sdm:month"] == 7
  assert "sdm:season" not in b and "sdm:taxa" not in b


def test_a_taxon_may_be_given_as_a_scientific_name():
  assert d.describe(**CORE, taxon="Gadus morhua")["sdm:taxon"] == {"scientific_name": "Gadus morhua"}
  b = d.describe("richness", "stack", "Example Agency", taxa=["Gadus morhua", d.taxon("Clupea harengus")],
                 aggregation=d.aggregation("sum", of="probability", level="species", n_taxa=2))
  assert b["sdm:taxa"] == [{"scientific_name": "Gadus morhua"}, {"scientific_name": "Clupea harengus"}]
  assert b["sdm:aggregation"] == {"method": "sum", "of": "probability", "level": "species", "n_taxa": 2}


@pytest.mark.parametrize("kw, pointer", [
  (dict(response_type="likelihood"), "/sdm:response_type"),
  (dict(month=13), "/sdm:month"),
  (dict(season="autumn"), "/sdm:season"),
  (dict(value_range=[1]), "/sdm:value_range"),
  (dict(taxon={"common_name": "cod"}), "/sdm:taxon/scientific_name"),
  (dict(taxon=d.taxon("Gadus morhua", redlist_code="XX")), "/sdm:taxon/redlist_code"),
  (dict(taxon="Gadus morhua", taxa=["Clupea harengus"]), "/sdm:taxa"),
  (dict(predictors=[{"unit": "m"}]), "/sdm:predictors/0/name"),
  (dict(evaluation={"metrics": [{"name": "auc"}]}), "/sdm:evaluation/metrics/0/value"),
])
def test_a_value_the_schema_rejects_raises_with_the_pointer_of_the_field(kw, pointer):
  with pytest.raises(DescribeError) as e:
    d.describe(**{**CORE, **kw})
  assert pointer in [p for p, _ in e.value.issues], e.value.issues


def test_a_weekly_or_daily_interval_is_refused_and_the_message_says_the_spec_has_none():
  for interval in ("weekly", "daily"):
    with pytest.raises(DescribeError, match="no finer interval than monthly") as e:
      d.describe(**CORE, temporal_interval=interval)
    assert e.value.issues[0][0] == "/sdm:temporal_interval"


def test_the_1_0_0_schema_refuses_what_1_1_0_added():
  assert d.describe(**CORE, predictors=["sst"], version="1.0.0")["sdm:predictors"] == ["sst"]
  for kw in (dict(temporal_interval="annual"), dict(response_type="richness"), dict(predictors=[d.predictor("sst")]),
             dict(evaluation=d.evaluation(notes="x")), dict(taxa=["Gadus morhua"])):
    with pytest.raises(DescribeError):
      d.describe(**{**CORE, **kw, "version": "1.0.0"})
    d.describe(**{**CORE, **kw})   # fine in 1.1.0


def test_the_builders_refuse_an_empty_evaluation_and_an_importance_metric_without_a_value():
  with pytest.raises(ValueError, match="metrics, notes"):
    d.evaluation()
  with pytest.raises(ValueError, match="importance_metric without importance"):
    d.predictor("sst", importance_metric="gain")


def test_describe_asset_needs_no_required_field_and_checks_the_asset_vocabularies():
  assert d.describe_asset(uncertainty_type="se", of="data") == {"sdm:uncertainty_type": "se", "sdm:of": "data"}
  assert d.describe_asset(spatial_key=d.spatial_key("cell", "h3", 5, "https://example.org/cells.parquet")) == {
    "sdm:spatial_key": {"column": "cell", "scheme": "h3", "resolution": 5,
                        "href": "https://example.org/cells.parquet"}}
  with pytest.raises(DescribeError) as e:
    d.describe_asset(uncertainty_type="variance")
  assert e.value.issues[0][0] == "/sdm:uncertainty_type"
  assert d.describe_asset(report_standard="odmap") == {"sdm:report_standard": "odmap"}   # an open vocabulary
  with pytest.raises(DescribeError):
    d.describe_asset(diagnostic="")


def test_describe_asset_takes_the_value_column_and_the_uncertainty_level():
  assert d.describe_asset(value_column="density") == {"sdm:value_column": "density"}
  assert d.describe_asset(uncertainty_type="ci_lower", uncertainty_level=0.95, of="data", value_column="lo") == {
    "sdm:uncertainty_type": "ci_lower", "sdm:uncertainty_level": 0.95, "sdm:of": "data", "sdm:value_column": "lo"}
  assert d.describe_asset(uncertainty_type="quantile", uncertainty_level=0.05)["sdm:uncertainty_level"] == 0.05
  for bad in (0, 1, 95, -0.1, "0.95"):   # a proportion above 0 and below 1, not a percentage
    with pytest.raises(DescribeError) as e:
      d.describe_asset(uncertainty_type="ci_upper", uncertainty_level=bad)
    assert e.value.issues[0][0] == "/sdm:uncertainty_level"
  with pytest.raises(DescribeError) as e:
    d.describe_asset(value_column="")
  assert e.value.issues[0][0] == "/sdm:value_column"
  # which type a level accompanies is advice of validate(), not a rule of the schema
  assert d.describe_asset(uncertainty_type="se", uncertainty_level=0.9)["sdm:uncertainty_level"] == 0.9
  # both fields are 1.1.0 additions
  for kw in ({"value_column": "v"}, {"uncertainty_type": "ci_lower", "uncertainty_level": 0.9}):
    with pytest.raises(DescribeError):
      d.describe_asset(version="1.0.0", **kw)


def test_value_columns_lists_one_entry_per_asset_and_refuses_what_cannot_be_listed():
  assert d.value_columns("density") == [{"column": "density"}]
  got = d.value_columns(["mean", {"column": "lo", "uncertainty_type": "ci_lower", "uncertainty_level": 0.95},
                         {"column": "se", "uncertainty_type": "se", "of": "mean", "key": "mean_se", "title": "SE"}],
                        columns=["cell", "mean", "lo", "se"], reserved=["cell"])
  assert got == [{"column": "mean"}, {"column": "lo", "uncertainty_type": "ci_lower", "uncertainty_level": 0.95},
                 {"column": "se", "uncertainty_type": "se", "of": "mean", "key": "mean_se", "title": "SE"}]
  assert d.value_columns(got) == got   # what a table function returns is taken as is
  for bad, says in [
    ([], "name the column"), ("", "column name"), ([3], "column name"), (["a", "a"], "listed twice"),
    ([{"column": "a", "level": 0.9}], "unknown key level"),
    ([{"column": "lo", "uncertainty_type": "ci_lower"}], "first entry is the data column"),
    (["a", {"column": "b", "uncertainty_level": 0.9}], "give its uncertainty_type"),
    (["a", {"column": "b", "uncertainty_type": "se", "of": "c"}], "of 'c' is not a data column listed"),
  ]:
    with pytest.raises(ValueError, match=says):
      d.value_columns(bad)
  with pytest.raises(ValueError, match="nope is not a column of the table"):
    d.value_columns("nope", columns=["cell", "v"])
  with pytest.raises(ValueError, match="cell holds the key or the geometry"):
    d.value_columns("cell", columns=["cell", "v"], reserved=["cell"])


def test_normalize_method_maps_known_spellings_and_keeps_an_unknown_name_as_a_slug():
  assert [d.normalize_method(m) for m in ("MaxEnt", "maxnet", "Random Forest", "GBM", "Generalized  Additive Model",
                                          "Point-Process Model")] == \
    ["maxent", "maxent", "random_forest", "brt", "gam", "point_process_model"]


# ---- RMMS ----

RMM = {
  "authorship": {"names": ["Example Marine Institute"], "rmmName": "cod_maxent"},
  "data": {"occurrence": {"taxon": "Gadus morhua"},
           "environment": {"variableNames": ["sst", "depth"], "yearMin": 1993, "yearMax": 2019}},
  "model": {"algorithms": "maxnet", "algorithm": {"maxnet": {"featureSet": "LQ", "regularizationMultiplierSet": 1}}},
  "prediction": {"continuous": {"units": "relative occurrence rate", "minVal": 0, "maxVal": 1}},
  "assessment": {"trainingDataStats": {"AUC": 0.91}, "testingDataStats": {"AUC": 0.84, "boyce": "NA"},
                 "notes": "checked by a regional expert"},
}


def test_from_rmms_reads_the_fields_the_spec_maps():
  assert d.from_rmms(RMM) == {
    "sdm:response_type": "suitability", "sdm:value_unit": "relative occurrence rate", "sdm:value_range": [0.0, 1.0],
    "sdm:method": "maxent", "sdm:method_detail": "maxnet: featureSet=LQ, regularizationMultiplierSet=1",
    "sdm:source_authority": "Example Marine Institute", "sdm:predictors": ["sst", "depth"],
    "sdm:env_datetime": ["1993-01-01T00:00:00Z", "2019-12-31T23:59:59Z"], "sdm:temporal_interval": "static",
    "sdm:taxon": {"scientific_name": "Gadus morhua"},
    "sdm:evaluation": {"metrics": [{"name": "auc", "value": 0.91, "partition": "train"},
                                   {"name": "auc", "value": 0.84, "partition": "validation"}],
                       "notes": "checked by a regional expert"}}


def test_from_rmms_takes_a_path_flattened_keys_overrides_and_several_algorithms(tmp_path):
  p = tmp_path / "rmm.json"
  p.write_text(json.dumps({"model$algorithms": "glm; gam", "authorship$names": "Example Agency",
                           "data$occurrence$taxon": ["Gadus morhua", "Clupea harengus"],
                           "prediction": {"binary": {"thresholdRule": "p10"}}}))
  b = d.from_rmms(p, temporal_interval="annual", value_unit="unitless")
  assert b["sdm:method"] == "ensemble" and b["sdm:method_detail"] == "algorithms: glm, gam"
  assert b["sdm:response_type"] == "range" and b["sdm:temporal_interval"] == "annual"
  assert [t["scientific_name"] for t in b["sdm:taxa"]] == ["Gadus morhua", "Clupea harengus"] and "sdm:taxon" not in b
  assert b["sdm:value_unit"] == "unitless"


def test_from_rmms_says_what_the_record_lacks():
  with pytest.raises(DescribeError, match=r"no model\$algorithms.*no authorship\$names"):
    d.from_rmms({"data": {}})


# ---- ENMeval ----

ENM = [
  {"fc": "L", "rm": "1", "tune.args": "fc.L_rm.1", "auc.train": "0.80", "auc.val.avg": "0.78", "cbi.val.avg": "0.7",
   "or.10p.avg": "0.12", "AICc": "1010.2", "delta.AICc": "4.1", "ncoef": "3"},
  {"fc": "LQ", "rm": "2", "tune.args": "fc.LQ_rm.2", "auc.train": "0.86", "auc.val.avg": "0.81", "cbi.val.avg": "NA",
   "or.10p.avg": "0.10", "AICc": "1006.1", "delta.AICc": "0", "ncoef": "5"},
  {"fc": "H", "rm": "1", "tune.args": "fc.H_rm.1", "auc.train": "0.93", "auc.val.avg": "0.83", "cbi.val.avg": "0.6",
   "or.10p.avg": "0.21", "AICc": "NA", "delta.AICc": "NA", "ncoef": "40"},
]


def test_from_enmeval_takes_the_lowest_delta_aicc_row_by_default():
  b = d.from_enmeval(ENM, "suitability", "Example Marine Institute", taxon="Gadus morhua")
  assert b["sdm:method"] == "maxent" and b["sdm:taxon"] == {"scientific_name": "Gadus morhua"}
  assert b["sdm:method_detail"] == ("ENMeval fc.LQ_rm.2; feature classes LQ; regularization multiplier 2; "
                                    "coefficients 5; AICc 1006.1; selected by delta.AICc among 3 models")
  assert b["sdm:evaluation"]["metrics"] == [
    {"name": "auc", "value": 0.86, "partition": "train"}, {"name": "auc", "value": 0.81, "partition": "cv"},
    {"name": "omission_10p", "value": 0.10, "partition": "cv"}]


def test_from_enmeval_selects_by_a_higher_is_better_column_or_by_name_and_reads_a_csv(tmp_path):
  import csv
  p = tmp_path / "results.csv"
  with open(p, "w", newline="") as f:
    w = csv.DictWriter(f, list(ENM[0]))
    w.writeheader()
    w.writerows(ENM)
  assert "fc.H_rm.1" in d.from_enmeval(p, "suitability", "X", select="-auc.val.avg")["sdm:method_detail"]
  b = d.from_enmeval(p, "suitability", "X", tune_args="fc.L_rm.1", algorithm="maxnet")
  assert "ENMeval fc.L_rm.1" in b["sdm:method_detail"] and "selected by tune.args" in b["sdm:method_detail"]
  with pytest.raises(DescribeError, match="no row with tune.args"):
    d.from_enmeval(p, "suitability", "X", tune_args="fc.Q_rm.9")
  with pytest.raises(DescribeError, match="no numeric values in column 'nope'"):
    d.from_enmeval(p, "suitability", "X", select="nope")
  with pytest.raises(DescribeError, match="empty"):
    d.from_enmeval([], "suitability", "X")


# ---- ODMAP ----

def odmap_csv(path, rows):
  import csv
  with open(path, "w", newline="") as f:
    w = csv.writer(f)
    w.writerow(["section", "subsection", "element", "Value"])
    w.writerows(rows)
  return path


def test_from_odmap_reads_the_one_to_one_elements_of_the_crosswalk(tmp_path):
  p = odmap_csv(tmp_path / "odmap.csv", [
    ["Overview", "Authorship", "Author names", "Example Marine Institute"],
    ["Overview", "Algorithms", "Modelling techniques", "GAM"],
    ["Data", "Biodiversity data", "Taxon names", "Gadus morhua"],
    ["Data", "Predictor variables", "Predictor variables", "sst, depth; chlorophyll"],
    ["Model", "Model settings", "Model settings (fitting)", "thin plate splines, k=5"],
    ["Assessment", "Plausibility check", "Expert judgement", "reviewed by two regional experts"],
    ["Prediction", "Prediction output", "Prediction unit", "probability"]])
  assert d.from_odmap(p, response_type="probability") == {
    "sdm:response_type": "probability", "sdm:value_unit": "probability", "sdm:method": "gam",
    "sdm:method_detail": "thin plate splines, k=5", "sdm:source_authority": "Example Marine Institute",
    "sdm:predictors": ["sst", "depth", "chlorophyll"], "sdm:temporal_interval": "static",
    "sdm:taxon": {"scientific_name": "Gadus morhua"},
    "sdm:evaluation": {"notes": "reviewed by two regional experts"}}


def test_from_odmap_names_what_only_the_caller_can_supply(tmp_path):
  p = odmap_csv(tmp_path / "odmap.csv", [["Overview", "Focal Taxon", "Focal Taxon", "Gadus morhua"]])
  with pytest.raises(DescribeError) as e:
    d.from_odmap(p)
  assert [ptr for ptr, _ in e.value.issues] == ["/sdm:response_type", "/sdm:method", "/sdm:source_authority"]
