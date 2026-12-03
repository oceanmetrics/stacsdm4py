"""odmap.py: reading, checking and drafting an ODMAP protocol through the specification's crosswalk. The ODMAP
dictionary itself (GPL-3) is not in the package: the fixtures below are written here."""

import csv
import json

import pytest

from stacsdm4py import _spec, odmap
from stacsdm4py.describe import describe, evaluation, metric, predictor, taxon


def write(path, rows, header=("section", "subsection", "element", "Value")):
  with open(path, "w", newline="") as f:
    w = csv.writer(f)
    w.writerow(header)
    w.writerows(rows)
  return path


def test_the_crosswalk_is_the_specs_own_file_with_one_row_per_element():
  cw = odmap.crosswalk()
  with open(_spec.crosswalk_path(), newline="") as f:
    raw = list(csv.DictReader(f))
  assert len(cw) == len(raw) == 84 and len({r["element_id"] for r in cw}) == 84
  assert {r["match"] for r in cw} <= {"direct", "partial", "none", "match"} | {r["match"] for r in raw}
  assert all(isinstance(r["optional"], bool) for r in cw)
  assert [r["section"] for r in cw][0] == "Overview" and {r["section"] for r in cw} == {
    "Overview", "Data", "Model", "Assessment", "Prediction"}


def test_the_crosswalk_of_the_released_1_1_0_maps_areas_and_reviews():
  from collections import Counter
  cw = {r["element_id"]: r for r in odmap.crosswalk()}
  assert Counter(r["match"] for r in cw.values()) == {"direct": 28, "partial": 36, "none": 20}
  assert (cw["d_bio_11"]["match"], cw["d_bio_11"]["sdm"]) == ("partial", "sdm:areas with role background")
  assert (cw["a_plausibility_2"]["match"], cw["a_plausibility_2"]["sdm"]) == (
    "direct", "sdm:reviews; sdm:evaluation.notes")
  assert (cw["p_output_2"]["match"], cw["p_output_2"]["sdm"]) == ("partial",
                                                                  "sdm:areas with role mask; sdm:method_detail")


def test_no_copy_of_the_gpl_odmap_dictionary_is_in_the_package():
  import stacsdm4py
  from pathlib import Path
  names = [p.name for p in Path(stacsdm4py.__file__).parent.rglob("*") if p.is_file()]
  assert "odmap_dict.csv" not in names and "odmap-crosswalk.csv" in names


def test_odmap_read_joins_the_app_export_to_the_crosswalk_by_its_three_names(tmp_path):
  p = write(tmp_path / "o.csv", [
    ["Overview", "Authorship", "Study title", "Cod in the North Sea"],
    ["overview", "ALGORITHMS", " Modelling techniques ", "GAM"],
    ["Data", "Biodiversity data", "Taxon names", ""],
    ["Data", "Biodiversity data", "Absence data", "NA"],
    ["My section", "My sub", "My element", "x"]])
  rows = odmap.odmap_read(p)
  assert [(r["element_id"], r["value"]) for r in rows] == [
    ("o_authorship_1", "Cod in the North Sea"), ("o_algorithms_1", "GAM"), ("d_bio_1", None), ("d_bio_10", None),
    (None, "x")]
  assert rows[1]["sdm"] == "sdm:method" and rows[1]["match"] == "direct" and rows[1]["optional"] is False
  assert rows[4]["section"] == "My section"


def test_odmap_read_joins_by_element_id_when_the_file_has_one_and_refuses_another_csv(tmp_path):
  p = write(tmp_path / "o.csv", [["o_algorithms_1", "BRT"]], header=("element_id", "Value"))
  assert [(r["element"], r["value"]) for r in odmap.odmap_read(p)] == [("Modelling techniques", "BRT")]
  with pytest.raises(ValueError, match="not an ODMAP protocol CSV"):
    odmap.odmap_read(write(tmp_path / "x.csv", [["a", "b"]], header=("name", "value")))


def test_objective_key_takes_the_short_and_the_full_names():
  assert odmap.objective_key("mapping") == "mapping" and odmap.objective_key(None) is None
  assert odmap.objective_key("Mapping and interpolation") == "mapping"
  assert odmap.objective_key("Forecast and transfer") == "transfer"
  assert odmap.objective_key("Inference and explanation") == "inference"
  with pytest.raises(ValueError):
    odmap.objective_key("fun")


def test_an_empty_protocol_is_incomplete_and_every_missing_element_is_advice_not_an_error(tmp_path):
  res = odmap.odmap_check(write(tmp_path / "o.csv", []))
  required = [r for r in odmap.crosswalk() if not r["optional"]]
  assert res.required == len(required) and res.filled == 0 and not res.complete and res.completeness == 0
  assert [a.pointer for a in res.advice] == [r["element_id"] for r in required]
  assert {a.rule for a in res.advice} == {"odmap-completeness"} and {a.stage for a in res.advice} == {"advice"}
  by_id = {a.pointer: a for a in res.advice}
  assert by_id["o_algorithms_1"].message == "Overview / Algorithms / Modelling techniques is empty"
  assert by_id["o_algorithms_1"].fix_hint == "the STAC metadata can supply it (sdm:method)"
  assert by_id["o_objective_1"].message == "Overview / Model objective is empty"


def test_the_objective_drops_the_elements_it_does_not_ask_for(tmp_path):
  p = write(tmp_path / "o.csv", [])
  every, inference, mapping, transfer = (odmap.odmap_check(p, o) for o in (None, "inference", "mapping", "transfer"))
  cw = odmap.crosswalk()
  prediction = sum(1 for r in cw if r["section"] == "Prediction" and not r["optional"])
  transfer_data = sum(1 for r in cw if r["subsection"] == "Transfer data" and not r["optional"])
  assert prediction > 0 and transfer_data > 0
  assert transfer.required == every.required
  assert mapping.required == every.required - transfer_data
  assert inference.required == every.required - transfer_data - prediction
  assert not any(m["section"] == "Prediction" for m in inference.missing)


def test_the_objective_is_read_from_the_protocols_own_answer(tmp_path):
  p = write(tmp_path / "o.csv", [["Overview", "Model objective", "Model objective", "Inference and explanation"]])
  res = odmap.odmap_check(p)
  assert res.objective == "inference" and res.filled == 1
  assert res.summary().splitlines()[0].startswith("ODMAP (Inference and explanation): 1 of ")
  free = write(tmp_path / "f.csv", [["Overview", "Model objective", "Model objective", "to map cod"]])
  assert odmap.odmap_check(free).objective is None


def test_a_filled_protocol_is_complete_and_an_unknown_row_is_noted(tmp_path):
  rows = [[r["section"], r["subsection"], r["element"], "answered"] for r in odmap.crosswalk()]
  res = odmap.odmap_check(write(tmp_path / "o.csv", rows + [["X", "Y", "Z", "?"]]), "transfer")
  assert res.complete and res.completeness == 1.0 and res.filled == res.required
  assert res.optional_filled == sum(1 for r in odmap.crosswalk() if r["optional"])
  assert [(a.rule, a.message) for a in res.advice] == [
    ("odmap-unknown-element", "'X / Y / Z' is not an ODMAP element of the crosswalk")]


ITEM = {
  "type": "Feature", "stac_version": "1.1.0", "id": "cod", "bbox": [-4, 51, 9, 62],
  "stac_extensions": [_spec.SDM_1_1_0],
  "geometry": None,
  "properties": {
    "title": "Cod in the North Sea", "datetime": None, "start_datetime": "2000-01-01T00:00:00Z",
    "end_datetime": "2019-12-31T00:00:00Z", "sci:doi": "10.1234/example",
    **describe("probability", "gam", "Example Marine Institute", value_unit="probability", value_range=[0, 1],
               method_detail="thin plate splines", taxon=taxon("Gadus morhua", "Atlantic cod"),
               predictors=[predictor("sst", unit="degC"), "depth"],
               evaluation=evaluation([metric("auc", 0.88, "cv")], "reviewed by an expert"))},
  "assets": {"data": {"href": "https://example.org/cod.tif", "roles": ["data"]}},
  "links": [],
}


def test_odmap_draft_prefills_the_elements_the_item_can_answer():
  rows = odmap.odmap_draft(ITEM)
  assert [r["element_id"] for r in rows] == [r["element_id"] for r in odmap.crosswalk()]
  val = {r["element_id"]: r["value"] for r in rows}
  assert val["o_authorship_1"] == "Cod in the North Sea"
  assert val["o_algorithms_1"] == "gam" and val["o_objective_2"] == "probability"
  assert val["d_bio_1"] == "Gadus morhua" and val["d_pred_1"] == "sst, depth"
  assert "Example Marine Institute" in val["o_authorship_2"] and "10.1234/example" in val["o_authorship_4"]
  assert "probability" in val["p_output_1"] and "thin plate splines" in val["m_settings_1"]
  assert val["a_plausibility_2"] == "reviewed by an expert"   # direct, and one field answers: its value
  assert val["o_authorship_2"].startswith("sdm:source_authority: ")   # partial: labelled with its field
  assert val["d_bio_11"] is None   # no sdm:areas in this Item
  assert val["o_objective_1"] is None
  src = {r["element_id"]: r["source"] for r in rows}
  assert src["o_algorithms_1"] == "direct" and src["o_authorship_2"] == "partial" and src["o_objective_1"] is None
  # an element the crosswalk maps to nothing stays empty
  assert all(r["value"] is None for r in rows if r["match"] == "none" and not r["stac"])


def test_odmap_draft_answers_background_post_processing_and_expert_judgement_from_areas_and_reviews():
  from stacsdm4py.describe import area, review
  item = json.loads(json.dumps(ITEM))
  item["properties"]["sdm:areas"] = [
    area("background", title="Realms with a record", scheme="marine_realms", gazetteer="https://example.org/places",
         ids=["marine_realms:3", 11]),
    area("mask", scheme="iucn_range", asset="range"),
    area(["background", "mask"], scheme="buffer", description="200 km around the records",
         href="https://example.org/buffer.parquet")]
  item["properties"]["sdm:reviews"] = [
    review({"name": "Josiah Carberry", "id": "https://orcid.org/0000-0002-1825-0097",
            "affiliation": "Example Marine Institute"}, "2026-11-20", rating=4, comment="Core range is right.",
           version="2"),
    review("https://example.org/reviewers/r-0042", "2026-11-21")]
  rows = {r["element_id"]: r for r in odmap.odmap_draft(item)}
  # background data: the areas with role background, not the one that is only a mask
  assert rows["d_bio_11"]["source"] == "partial" and rows["d_bio_11"]["value"] == (
    "sdm:areas: Realms with a record [background] (scheme marine_realms; https://example.org/places: "
    "marine_realms:3, 11) | buffer [background, mask] (https://example.org/buffer.parquet; 200 km around the records)")
  # post-processing: the areas with role mask, beside the free text of sdm:method_detail
  assert rows["p_output_2"]["value"] == (
    "sdm:areas: iucn_range [mask] (asset range) | buffer [background, mask] (https://example.org/buffer.parquet; "
    "200 km around the records); sdm:method_detail: thin plate splines")
  # expert judgement: reviewer, date, rating and comment of each review, then the notes
  assert rows["a_plausibility_2"]["source"] == "direct" and rows["a_plausibility_2"]["value"] == (
    "sdm:reviews: 4/5 by Josiah Carberry, Example Marine Institute (https://orcid.org/0000-0002-1825-0097), "
    "2026-11-20, version 2: Core range is right. | reviewed by https://example.org/reviewers/r-0042, 2026-11-21; "
    "sdm:evaluation.notes: reviewed by an expert")
  # reviews alone answer the element with their text, unlabelled
  del item["properties"]["sdm:evaluation"]["notes"]
  item["properties"]["sdm:reviews"].pop()
  assert {r["element_id"]: r["value"] for r in odmap.odmap_draft(item)}["a_plausibility_2"].startswith(
    "4/5 by Josiah Carberry")
  # an Item whose only areas are masks says nothing about the background
  item["properties"]["sdm:areas"] = [area("mask", scheme="eez", href="https://example.org/eez.parquet")]
  assert {r["element_id"]: r["value"] for r in odmap.odmap_draft(item)}["d_bio_11"] is None


def test_an_empty_expert_judgement_is_advised_with_the_fields_that_can_supply_it(tmp_path):
  by_id = {a.pointer: a for a in odmap.odmap_check(write(tmp_path / "o.csv", [])).advice}
  assert by_id["a_plausibility_2"].fix_hint == "the STAC metadata can supply it (sdm:reviews; sdm:evaluation.notes)"
  assert by_id["d_bio_11"].fix_hint is None   # partial: the area, not the sample size ODMAP asks for


def test_odmap_draft_under_an_objective_names_it_and_leaves_out_what_it_does_not_ask_for():
  rows = odmap.odmap_draft(ITEM, "inference")
  assert not any(r["section"] == "Prediction" for r in rows)
  assert {r["element_id"]: r["value"] for r in rows}["o_objective_1"] == "Inference and explanation"


def test_a_draft_written_as_csv_reads_back_and_checks(tmp_path):
  p = odmap.odmap_write(odmap.odmap_draft(ITEM, "mapping"), tmp_path / "out" / "odmap.csv")
  with open(p, newline="") as f:
    assert next(csv.reader(f)) == ["section", "subsection", "element", "Value"]
  back = odmap.odmap_read(p)
  assert {r["element_id"]: r["value"] for r in back}["o_algorithms_1"] == "gam"
  res = odmap.odmap_check(p)
  assert res.objective == "mapping" and 0 < res.filled < res.required
  assert "o_algorithms_1" not in [a.pointer for a in res.advice]


def test_odmap_draft_takes_a_pystac_item():
  import pystac
  rows = odmap.odmap_draft(pystac.Item.from_dict(json.loads(json.dumps(ITEM)), migrate=False))
  assert {r["element_id"]: r["value"] for r in rows}["o_algorithms_1"] == "gam"
