"""every verdict of the vendored conformance manifest, and that the vendored copy is the specification's."""

from __future__ import annotations

import json

import pytest

from stacsdm4py import _spec
from stacsdm4py.validate import validate

MANIFEST = _spec.manifest()
FIXTURES = MANIFEST["fixtures"]
UNKNOWN_IDENTIFIER_RULE = [f["rule"] for f in FIXTURES if f["path"] == "invalid/item-missing-identifier.json"][0]


def _doc(f):
  return json.loads((_spec.conformance_dir() / f["path"]).read_text())


def test_the_manifest_lists_86_fixtures_and_the_three_bundled_schemas():
  assert len(FIXTURES) == 86
  assert sum(f["valid"] for f in FIXTURES) == 19 and sum(not f["valid"] for f in FIXTURES) == 67
  # the released 1.1.0: sdm:areas and sdm:reviews have their fixtures
  assert sum("/item-areas" in f["path"] for f in FIXTURES) == 6 and sum("/item-reviews" in f["path"]
                                                                        for f in FIXTURES) == 10
  assert set(MANIFEST["schemas"]) == set(_spec.SCHEMAS)
  for key, s in MANIFEST["schemas"].items():
    assert _spec.identifier(key) == s["id"]
    assert _spec.schema(key)["$id"].rstrip("#") == s["id"]
    assert _spec.SCHEMAS[key][1] == s["path"]


def test_the_manifest_and_the_folders_list_the_same_files():
  on_disk = sorted(f"{d}/{p.name}" for d in ("valid", "invalid") for p in (_spec.conformance_dir() / d).glob("*.json"))
  assert sorted(f["path"] for f in FIXTURES) == on_disk


@pytest.mark.parametrize("f", FIXTURES, ids=[f["path"] for f in FIXTURES])
def test_verdict_with_the_schema_picked_from_the_document(f):
  """the way a user calls it: no schema is passed, it is picked from `stac_extensions` (a diagnostics bundle is
  recognised as not being a STAC document)."""
  res = validate(_doc(f), core=False)
  assert res.ok is f["valid"], res.summary()
  if f["valid"]:
    assert res.schemas == [f["schema"]]
    return
  # each invalid fixture breaks exactly one rule: one error, at error_pointer
  assert [e.pointer for e in res.errors] == [f["error_pointer"]], res.summary()
  # judged by the schema the manifest names, or by none at all when the identifier is of no released version
  assert res.schemas in ([f["schema"]], [])
  assert res.schemas == [] if f["rule"] == UNKNOWN_IDENTIFIER_RULE else res.schemas == [f["schema"]]


@pytest.mark.parametrize("f", FIXTURES, ids=[f["path"] for f in FIXTURES])
def test_verdict_against_the_schema_the_manifest_names(f):
  res = validate(_doc(f), schema=f["schema"], core=False)
  assert res.schemas == [f["schema"]]
  assert res.ok is f["valid"], res.summary()
  if f["valid"]:
    return
  assert [e.pointer for e in res.errors] == [f["error_pointer"]], res.summary()


def test_an_unknown_stac_sdm_identifier_is_invalid_and_never_judged_by_another_version():
  """regression (spec 1eebdba): `invalid/item-missing-identifier.json` names v9.9.9, a version that was never
  released. Picking the schema from `stac_extensions` must not fall back to 1.1.0 or 1.0.0: the document is invalid
  at /stac_extensions, with no schema applied."""
  f = [f for f in FIXTURES if f["path"] == "invalid/item-missing-identifier.json"][0]
  doc = _doc(f)
  unknown = [u for u in doc["stac_extensions"] if "/stac-sdm/" in u]
  assert unknown == ["https://oceanmetrics.io/stac-sdm/v9.9.9/schema.json"] and f["error_pointer"] == "/stac_extensions"
  res = validate(doc, core=False)
  assert not res.ok and res.schemas == [] and res.sdm
  assert [(e.pointer, e.rule, e.actual) for e in res.errors] == [("/stac_extensions", "unknown-identifier", unknown[0])]
  assert "no other version's schema is applied" in res.errors[0].message
  # the same document is a perfectly good 1.1.0 Item once it names the 1.1.0 identifier: nothing else was wrong
  doc["stac_extensions"] = [_spec.SDM_1_1_0 if u == unknown[0] else u for u in doc["stac_extensions"]]
  assert validate(doc, core=False).ok
  # and one that breaks a 1.1.0 rule too is still reported for the identifier alone: no schema was applied
  doc = _doc(f)
  doc["properties"]["sdm:response_type"] = "likelihood"
  assert [e.pointer for e in validate(doc, core=False).errors] == ["/stac_extensions"]


def test_sdm_fields_without_any_stac_sdm_identifier_are_invalid_at_stac_extensions():
  doc = _doc([f for f in FIXTURES if f["path"] == "invalid/item-missing-identifier.json"][0])
  doc["stac_extensions"] = [u for u in doc["stac_extensions"] if "/stac-sdm/" not in u]
  res = validate(doc, core=False)
  assert res.schemas == [] and [(e.pointer, e.rule) for e in res.errors] == [("/stac_extensions",
                                                                              "undeclared-extension")]


def test_the_download_location_of_the_1_0_0_schema_is_not_an_identifier():
  """`https://oceanmetrics.io/stac-sdm/v1.0.0/schema.json` serves a copy of the 1.0.0 schema. A document citing it is
  judged by the 1.0.0 schema, and so by that schema's own rule that `stac_extensions` contains the 1.0.0 identifier:
  invalid at /stac_extensions, valid once the identifier is named."""
  f = [f for f in FIXTURES if f["schema"] == "sdm-1.0.0" and f["valid"] and _doc(f).get("type") == "Feature"][0]
  doc = _doc(f)
  assert _spec.SDM_1_0_0 in doc["stac_extensions"] and validate(doc, core=False).ok
  doc["stac_extensions"] = [_spec.SDM_1_0_0_ALIAS if u == _spec.SDM_1_0_0 else u for u in doc["stac_extensions"]]
  res = validate(doc, core=False)
  assert not res.ok and res.schemas == ["sdm-1.0.0"]
  assert [(e.pointer, e.rule) for e in res.errors] == [("/stac_extensions", "identifier-download-location")]
  assert _spec.SDM_1_0_0 in res.errors[0].message and res.errors[0].expected == _spec.SDM_1_0_0
  # exactly what the 1.0.0 schema itself says
  import jsonschema
  assert not jsonschema.Draft7Validator(_spec.schema("sdm-1.0.0")).is_valid(doc)
  # the other 1.0.0 rules are applied too: a 1.1.0 value is reported beside the identifier
  doc["properties"]["sdm:temporal_interval"] = "annual"
  assert sorted(e.pointer for e in validate(doc, core=False).errors) == ["/properties/sdm:temporal_interval",
                                                                         "/stac_extensions"]
  # naming both is fine: the identifier is there
  doc = _doc(f)
  doc["stac_extensions"].append(_spec.SDM_1_0_0_ALIAS)
  assert validate(doc, core=False).ok
  assert _spec.SDM_1_0_0_ALIAS not in _spec.IDENTIFIERS and set(_spec.IDENTIFIERS) == {_spec.SDM_1_1_0, _spec.SDM_1_0_0}


@pytest.mark.parametrize("f", [f for f in FIXTURES if "schema_valid" in f], ids=lambda f: f["path"])
def test_schema_valid_says_what_the_schema_alone_says(f):
  import jsonschema
  ok = jsonschema.Draft7Validator(_spec.schema(f["schema"])).is_valid(_doc(f))
  assert ok is f["schema_valid"]
  res = validate(_doc(f), schema=f["schema"], core=False)
  assert not res.ok and res.errors[0].rule == "diagnostics-equal-lengths"


@pytest.mark.parametrize("f", FIXTURES, ids=[f["path"] for f in FIXTURES])
def test_the_whole_schema_agrees_with_the_explained_verdict(f):
  """the issues are an explanation of the plain jsonschema verdict, never a second opinion."""
  import jsonschema
  doc = _doc(f)
  plain = jsonschema.Draft7Validator(_spec.schema(f["schema"])).is_valid(doc)
  res = validate(doc, schema=f["schema"], core=False)
  if not plain:
    assert not res.ok and res.errors
  elif f.get("schema_valid") is True and not f["valid"]:
    assert not res.ok   # the reader check beyond the schema
  else:
    assert res.ok


@pytest.mark.parametrize("f", [f for f in FIXTURES if f["rule"] in ("reviewer-no-contact", "reviewer-id-url")],
                         ids=lambda f: f["path"])
def test_a_contact_detail_in_a_review_is_reported_without_repeating_it(f):
  """regression: the default JSON Schema message quotes the value that failed, and a harvest writes the messages of
  invalid records to a public status file. The address is the thing the rule keeps out of public records."""
  doc = _doc(f)
  who = doc["properties"]["sdm:reviews"][0]["reviewer"]
  value = who[f["error_pointer"].rsplit("/", 1)[-1]]
  assert "@" in value
  e, = validate(doc, core=False).errors
  assert e.rule == "pattern" and value not in e.message and "example.org" not in e.message
  assert e.message.startswith(f"reviewer {f['error_pointer'].rsplit('/', 1)[-1]} holds an @: ")
  assert "ORCID iD" in e.message and "OceanExpert" in e.message and "out of the public record" in e.message
  assert e.fix_hint and value not in json.dumps(e.to_dict())


def test_the_vendored_copy_is_the_sibling_checkout(spec_sibling):
  assert _spec.diff_with(spec_sibling) == []


def test_diff_with_reports_a_changed_a_missing_and_an_extra_file(tmp_path):
  import shutil
  for rel, kind in _spec.VENDORED:
    src, dst = _spec.SPEC_DIR / rel, tmp_path / rel
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(src, dst) if kind == "dir" else shutil.copyfile(src, dst)
  assert _spec.diff_with(tmp_path) == []
  (tmp_path / "json-schema" / "schema.json").write_text("{}")
  (tmp_path / "conformance" / "valid" / "item-minimal.json").unlink()
  (tmp_path / "examples" / "item-new.json").write_text("{}")
  assert _spec.diff_with(tmp_path) == [
    "json-schema/schema.json: differs",
    "conformance/valid/item-minimal.json: vendored, not in the specification",
    "examples/item-new.json: in the specification, not vendored",
  ]
