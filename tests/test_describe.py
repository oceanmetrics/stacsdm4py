"""describe.py: building the `sdm:` block. One test per rule; every refusal names the field by JSON Pointer."""

import datetime as dt
import json
import sys

import pytest

import stacsdm4py  # noqa: F401
from stacsdm4py import _spec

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


# ---- areas and expert reviews (1.1.0) ----

ORCID = "https://orcid.org/0000-0002-1825-0097"   # the fictional Josiah Carberry
FIXTURE = lambda name: json.loads((_spec.conformance_dir() / "valid" / name).read_text())["properties"]


def test_area_builds_the_area_object_of_the_specifications_fixture():
  first, second = FIXTURE("item-areas.json")["sdm:areas"]
  assert d.area(["background", "mask"], title="Marine realms that hold at least one record",
                description="Realms of Costello et al. (2017) that contain a cleaned occurrence record.",
                scheme="marine_realms", gazetteer="https://example.org/places", ids=["marine_realms:3", 11],
                href="https://example.org/places/marine_realms.parquet",
                citation="Costello et al. (2017). https://doi.org/10.1038/s41467-017-01121-2") == first
  assert d.area("mask", scheme="iucn_range", asset="range") == second
  assert list(first) == [k for k in d.AREA_KEYS if k in first]   # the keys in the order of the specification


def test_area_takes_one_role_or_id_as_such_and_an_open_role_vocabulary():
  assert d.area("mask") == {"roles": ["mask"]}
  assert d.area(("background",), gazetteer="https://example.org/places", ids=21) == {
    "roles": ["background"], "gazetteer": "https://example.org/places", "ids": [21]}
  assert d.area("mask", ids="fao:27")["ids"] == ["fao:27"]
  import numpy as np
  ids = d.area("mask", ids=[np.int64(21), 27.0, "fao:31"])["ids"]   # as a pandas column gives them
  assert ids == [21, 27, "fao:31"] and [type(i) for i in ids] == [int, int, str] and json.dumps(ids)
  assert d.area("extrapolation_limit")["roles"] == ["extrapolation_limit"]   # recommended values, not an enum
  assert d.AREA_ROLES == ("background", "mask")


@pytest.mark.parametrize("args, kw, says", [
  (([],), {}, "roles is one or several"),
  ((None,), {}, "roles is one or several"),
  (([""],), {}, "roles is one or several"),
  ((["mask", 3],), {}, "roles is one or several"),
  ((["mask", "mask"],), {}, "listed twice"),
  (("mask",), {"ids": []}, "ids is one or several identifiers"),
  (("mask",), {"ids": [1.5]}, "each text or a whole number"),
  (("mask",), {"ids": [True]}, "each text or a whole number"),
  (("mask",), {"ids": {"a": 1}}, "ids is one or several identifiers"),
  (("mask",), {"title": ""}, "area title: non-empty text"),
  (("mask",), {"scheme": 3}, "area scheme: non-empty text"),
  (("mask",), {"gazetteer": " "}, "area gazetteer: non-empty text"),
  (("mask",), {"asset": ""}, "area asset: non-empty text"),
  (("mask",), {"href": ""}, "area href: non-empty text"),
  (("mask",), {"citation": ""}, "area citation: non-empty text"),
  (("mask",), {"description": 3}, "area description: text"),
])
def test_area_refuses_what_is_not_an_area_and_says_which_argument(args, kw, says):
  with pytest.raises(ValueError, match=says):
    d.area(*args, **kw)


def test_reviewer_and_review_build_the_review_object_of_the_specifications_fixture():
  first, second = FIXTURE("item-reviews.json")["sdm:reviews"]
  who = d.reviewer("Josiah Carberry", id=ORCID, affiliation="Example Marine Institute")
  assert who == first["reviewer"]
  assert d.review(who, "2026-11-20", rating=4, comment="Core range is right.", version="2") == first
  # a reviewer who is not named: a publisher-issued id alone, given as the URL itself
  assert d.review("https://example.org/reviewers/r-0042", "2026-11-21") == {**second, "date": "2026-11-21"}
  assert list(first) == list(d.REVIEW_KEYS) and list(first["reviewer"]) == list(d.REVIEWER_KEYS)


def test_a_reviewer_is_an_object_a_name_or_an_id_url():
  assert d.review("Josiah Carberry", "2026-11-20")["reviewer"] == {"name": "Josiah Carberry"}
  assert d.review(ORCID, "2026-11-20")["reviewer"] == {"id": ORCID}
  assert d.review({"affiliation": "Example Marine Institute"}, "2026-11-20")["reviewer"] == {
    "affiliation": "Example Marine Institute"}
  assert d.reviewer(affiliation="Example Marine Institute") == {"affiliation": "Example Marine Institute"}
  with pytest.raises(ValueError, match="give name, id or affiliation"):
    d.reviewer()
  with pytest.raises(ValueError, match="give name, id or affiliation"):
    d.review({}, "2026-11-20")
  with pytest.raises(ValueError, match="reviewer is a Reviewer Object"):
    d.review(42, "2026-11-20")
  with pytest.raises(ValueError, match="reviewer name: non-empty text"):
    d.reviewer("")


@pytest.mark.parametrize("kw, says", [
  (dict(name="j.carberry@example.org"), "reviewer name holds an @"),
  (dict(name="Josiah Carberry <j.carberry@example.org>"), "reviewer name holds an @"),
  (dict(name="Josiah Carberry", affiliation="Example Marine Institute, info@example.org"),
   "reviewer affiliation holds an @"),
  (dict(id="mailto:j.carberry@example.org"), "reviewer id holds an @"),
  (dict(id="j.carberry@example.org"), "reviewer id holds an @"),
  (dict(id="https://j.carberry@example.org/me"), "reviewer id holds an @"),
  (dict(id="tel:+15550100"), "reviewer id is not an http\\(s\\) URL"),
  (dict(id="orcid.org/0000-0002-1825-0097"), "reviewer id is not an http\\(s\\) URL"),
  (dict(id="https://example.org/reviewers/r 42"), "reviewer id is not an http\\(s\\) URL"),
  (dict(id=42), "reviewer id is not text"),
])
def test_a_contact_detail_in_a_reviewer_is_refused_and_the_message_says_what_to_use_instead(kw, says):
  for build in (lambda: d.reviewer(**kw), lambda: d.review(kw, "2026-11-20")):
    with pytest.raises(ValueError, match=says) as e:
      build()
    msg = str(e.value)
    assert "ORCID iD" in msg and "OceanExpert profile URL" in msg and "out of the public record" in msg
    assert "example.org/me" not in msg and "j.carberry" not in msg   # the detail itself is not repeated


def test_a_bare_orcid_id_is_refused_with_the_url_to_write():
  with pytest.raises(ValueError, match="write the ORCID iD as a URL, https://orcid.org/0000-0002-1825-0097"):
    d.reviewer(id="0000-0002-1825-0097")


def test_a_reviewer_object_with_another_key_is_refused_because_it_would_be_a_contact_detail():
  with pytest.raises(ValueError, match="unknown key phone") as e:
    d.review({"name": "Josiah Carberry", "phone": "+1 555 0100"}, "2026-11-20")
  assert "name, id, affiliation" in str(e.value) and "out of the public record" in str(e.value)
  assert "555" not in str(e.value)


@pytest.mark.parametrize("rating, stars", [(1, 1), (5, 5), (4.0, 4)])
def test_a_rating_is_a_whole_number_of_stars_from_1_to_5(rating, stars):
  got = d.review("Josiah Carberry", "2026-11-20", rating=rating)["rating"]
  assert got == stars and type(got) is int


@pytest.mark.parametrize("rating", [0, 6, -1, 4.5, "4", True, [4]])
def test_a_rating_outside_1_to_5_or_not_whole_is_refused(rating):
  with pytest.raises(ValueError, match="review rating .*a whole number of stars from 1 to 5"):
    d.review("Josiah Carberry", "2026-11-20", rating=rating)


def test_a_numpy_integer_is_a_whole_number_too():
  import numpy as np
  assert d.review("Josiah Carberry", "2026-11-20", rating=np.int64(3))["rating"] == 3


@pytest.mark.parametrize("given, written", [
  (dt.date(2026, 11, 20), "2026-11-20"),
  (dt.datetime(2026, 11, 20, 23, 59), "2026-11-20"),
  (dt.datetime(2026, 11, 20, 23, 59, tzinfo=dt.timezone(dt.timedelta(hours=-8))), "2026-11-20"),
  ("2026-11-20", "2026-11-20"),
  ("2026-11-21T09:30:00Z", "2026-11-21"),
])
def test_the_date_of_a_review_is_written_as_a_day(given, written):
  assert d.review("Josiah Carberry", given)["date"] == written


def test_the_date_of_a_review_defaults_to_today():
  before = dt.date.today().isoformat()
  got = d.review("Josiah Carberry")["date"]
  assert got in (before, dt.date.today().isoformat())


@pytest.mark.parametrize("bad", ["20 November 2026", "2026-11", "2026-13-01", "2026-02-30", "11/20/2026", 20261120, ""])
def test_a_date_that_is_not_one_is_refused(bad):
  with pytest.raises(ValueError, match="review date .*YYYY-MM-DD"):
    d.review("Josiah Carberry", bad)


def test_a_review_carries_its_comment_and_the_version_reviewed_as_text():
  r = d.review("Josiah Carberry", "2026-11-20", comment="Too far north.", version=7)
  assert r == {"reviewer": {"name": "Josiah Carberry"}, "date": "2026-11-20", "comment": "Too far north.",
               "version": "7"}
  assert "rating" not in r   # a review with no rating only says the surface was looked at
  for bad in ("", " ", 1.5, True):
    with pytest.raises(ValueError, match="review version"):
      d.review("Josiah Carberry", "2026-11-20", version=bad)
  with pytest.raises(ValueError, match="review comment: text"):
    d.review("Josiah Carberry", "2026-11-20", comment=3)


def test_describe_takes_one_area_or_review_or_a_list_of_them():
  a, r = d.area("mask", scheme="eez", href="https://example.org/eez.parquet"), d.review(ORCID, "2026-11-20", rating=5)
  one = d.describe(**CORE, areas=a, reviews=r)
  assert one["sdm:areas"] == [a] and one["sdm:reviews"] == [r]
  a2 = d.area("background", scheme="buffer", description="200 km around the records", asset="background")
  many = d.describe(**CORE, areas=[a, a2], reviews=(r, d.review("Josiah Carberry", "2026-11-21")))
  assert many["sdm:areas"] == [a, a2] and [x["date"] for x in many["sdm:reviews"]] == ["2026-11-20", "2026-11-21"]
  assert "sdm:areas" not in d.describe(**CORE)


@pytest.mark.parametrize("kw, pointer", [
  (dict(areas=[]), "/sdm:areas"),
  (dict(areas={"title": "no roles"}), "/sdm:areas/0/roles"),
  (dict(areas={"roles": []}), "/sdm:areas/0/roles"),
  (dict(areas={"roles": ["mask"], "ids": [1.5]}), "/sdm:areas/0/ids/0"),
  (dict(areas={"roles": ["mask"], "geometry": {"type": "Point", "coordinates": [0, 0]}}), "/sdm:areas/0/geometry"),
  (dict(reviews=[]), "/sdm:reviews"),
  (dict(reviews={"date": "2026-11-20"}), "/sdm:reviews/0/reviewer"),
  (dict(reviews={"reviewer": {"name": "Josiah Carberry"}}), "/sdm:reviews/0/date"),
  (dict(reviews={"reviewer": {}, "date": "2026-11-20"}), "/sdm:reviews/0/reviewer"),
  (dict(reviews={"reviewer": {"name": "Josiah Carberry", "phone": "+1 555 0100"}, "date": "2026-11-20"}),
   "/sdm:reviews/0/reviewer/phone"),
  (dict(reviews={"reviewer": {"name": "Josiah Carberry"}, "date": "2026-11-20", "rating": 6}), "/sdm:reviews/0/rating"),
  (dict(reviews={"reviewer": {"name": "Josiah Carberry"}, "date": "2026-11-20", "rating": 4.5}),
   "/sdm:reviews/0/rating"),
  (dict(reviews={"reviewer": {"name": "Josiah Carberry"}, "date": "November 2026"}), "/sdm:reviews/0/date"),
])
def test_an_area_or_review_the_schema_rejects_raises_with_the_pointer_of_the_key(kw, pointer):
  with pytest.raises(DescribeError) as e:
    d.describe(**{**CORE, **kw})
  assert [p for p, _ in e.value.issues] == [pointer], e.value.issues


@pytest.mark.parametrize("who, key", [
  ({"name": "j.carberry@example.org"}, "name"),
  ({"id": "mailto:j.carberry@example.org"}, "id"),
  ({"name": "Josiah Carberry", "affiliation": "j.carberry@example.org"}, "affiliation"),
])
def test_a_review_object_written_by_hand_with_a_contact_detail_is_refused_without_repeating_it(who, key):
  with pytest.raises(DescribeError) as e:
    d.describe(**CORE, reviews={"reviewer": who, "date": "2026-11-20"})
  (pointer, message), = e.value.issues
  assert pointer == f"/sdm:reviews/0/reviewer/{key}" and message.startswith(f"reviewer {key} holds an @")
  assert "ORCID iD" in message and "out of the public record" in message and "j.carberry" not in str(e.value)


def test_areas_and_reviews_are_1_1_0_fields():
  for kw in (dict(areas=d.area("mask")), dict(reviews=d.review("Josiah Carberry", "2026-11-20"))):
    with pytest.raises(DescribeError):
      d.describe(**{**CORE, **kw, "version": "1.0.0"})


def new_doc(kind="Feature", identifier=None):
  doc = {"type": kind, "stac_version": "1.1.0", "stac_extensions": [identifier or _spec.SDM_1_1_0], "id": "cod",
         "links": [], "assets": {}}
  if kind == "Feature":
    return {**doc, "geometry": None, "properties": {"datetime": "2019-01-01T00:00:00Z", **d.describe(**CORE)}}
  return {**doc, **d.describe(**CORE)}


def test_add_review_and_add_area_append_to_an_item_dict_and_return_it():
  item = new_doc()
  r1, r2 = d.review(ORCID, "2026-11-20", rating=4, version="1"), d.review("Josiah Carberry", "2026-12-01", rating=2)
  assert d.add_review(item, r1) is item and item["properties"]["sdm:reviews"] == [r1]
  d.add_review(item, r2)
  assert item["properties"]["sdm:reviews"] == [r1, r2]   # an earlier review stays
  a = d.area("mask", scheme="eez", href="https://example.org/eez.parquet")
  assert d.add_area(item, a) is item and item["properties"]["sdm:areas"] == [a]
  from stacsdm4py.validate import validate
  assert validate(item, core=False).ok
  r1["rating"] = 1
  assert item["properties"]["sdm:reviews"][0]["rating"] == 4   # the object given is copied


def test_add_review_and_add_area_append_to_a_collection_and_to_pystac_objects():
  import pystac
  coll = new_doc("Collection")
  d.add_area(coll, d.area("background", scheme="lme", href="https://example.org/lme.parquet"))
  d.add_review(coll, d.review(ORCID, "2026-11-20"))
  assert coll["sdm:areas"][0]["scheme"] == "lme" and coll["sdm:reviews"][0]["reviewer"] == {"id": ORCID}
  item = pystac.Item.from_dict(new_doc(), migrate=False)
  assert d.add_review(item, d.review(ORCID, "2026-11-20", rating=5)) is item
  d.add_area(item, d.area("mask", asset="range"))
  assert item.properties["sdm:reviews"][0]["rating"] == 5 and item.properties["sdm:areas"] == [
    {"roles": ["mask"], "asset": "range"}]
  pc = pystac.Collection("c", "d", pystac.Extent(pystac.SpatialExtent([[-1, -1, 1, 1]]),
                                                 pystac.TemporalExtent([[None, None]])))
  pc.stac_extensions = [_spec.SDM_1_1_0]
  d.add_review(pc, d.review("Josiah Carberry", "2026-11-20"))
  assert pc.extra_fields["sdm:reviews"][0]["date"] == "2026-11-20"


def test_add_review_refuses_what_the_schema_rejects_and_leaves_the_item_as_it_was():
  item = new_doc()
  for bad, pointer in (({"reviewer": {"name": "j.carberry@example.org"}, "date": "2026-11-20"},
                        "/sdm:reviews/0/reviewer/name"),
                       ({"reviewer": {"name": "Josiah Carberry"}, "date": "2026-11-20", "rating": 9},
                        "/sdm:reviews/0/rating")):
    with pytest.raises(DescribeError) as e:
      d.add_review(item, bad)
    assert e.value.issues[0][0] == pointer
  with pytest.raises(DescribeError) as e:
    d.add_area(item, {"title": "no roles"})
  assert e.value.issues[0][0] == "/sdm:areas/0/roles"
  assert "sdm:reviews" not in item["properties"] and "sdm:areas" not in item["properties"]
  with pytest.raises(ValueError, match="give one object"):
    d.add_review(item, [d.review("Josiah Carberry", "2026-11-20")])


def test_add_review_refuses_a_1_0_0_document_and_what_is_not_an_item_or_collection():
  old = new_doc(identifier=_spec.SDM_1_0_0)
  with pytest.raises(ValueError, match="names stac-sdm 1.0.0, which has no sdm:reviews"):
    d.add_review(old, d.review("Josiah Carberry", "2026-11-20"))
  with pytest.raises(ValueError, match="names stac-sdm 1.0.0, which has no sdm:areas"):
    d.add_area(old, d.area("mask"))
  assert "sdm:reviews" not in old["properties"]
  for other in ({"type": "Catalog", "id": "c"}, [], "item.json"):
    with pytest.raises(ValueError, match="give a STAC Item or Collection"):
      d.add_review(other, d.review("Josiah Carberry", "2026-11-20"))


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
