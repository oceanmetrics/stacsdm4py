"""every verdict of the vendored conformance manifest, and that the vendored copy is the specification's."""

from __future__ import annotations

import json

import pytest

from stacsdm4py import _spec
from stacsdm4py.validate import validate

MANIFEST = _spec.manifest()
FIXTURES = MANIFEST["fixtures"]


def _doc(f):
  return json.loads((_spec.conformance_dir() / f["path"]).read_text())


def test_the_manifest_lists_62_fixtures_and_the_three_bundled_schemas():
  assert len(FIXTURES) == 62
  assert sum(f["valid"] for f in FIXTURES) == 15 and sum(not f["valid"] for f in FIXTURES) == 47
  assert set(MANIFEST["schemas"]) == set(_spec.SCHEMAS)
  for key, s in MANIFEST["schemas"].items():
    assert _spec.identifier(key) == s["id"]
    assert _spec.schema(key)["$id"].rstrip("#") == s["id"]
    assert _spec.SCHEMAS[key][1] == s["path"]


def test_the_manifest_and_the_folders_list_the_same_files():
  on_disk = sorted(f"{d}/{p.name}" for d in ("valid", "invalid") for p in (_spec.conformance_dir() / d).glob("*.json"))
  assert sorted(f["path"] for f in FIXTURES) == on_disk


@pytest.mark.parametrize("f", FIXTURES, ids=[f["path"] for f in FIXTURES])
def test_verdict_against_the_schema_the_manifest_names(f):
  res = validate(_doc(f), schema=f["schema"], core=False)
  assert res.schemas == [f["schema"]]
  assert res.ok is f["valid"], res.summary()
  if f["valid"]:
    return
  # each invalid fixture breaks exactly one rule: one error, at error_pointer
  assert [e.pointer for e in res.errors] == [f["error_pointer"]], res.summary()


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


# the one fixture whose verdict is about another schema than the one its identifier selects
AUTO_EXCEPTIONS = {"invalid/item-missing-identifier.json"}


@pytest.mark.parametrize("f", FIXTURES, ids=[f["path"] for f in FIXTURES])
def test_the_schema_is_picked_from_the_document(f):
  res = validate(_doc(f), core=False)
  if f["path"] in AUTO_EXCEPTIONS:
    # it names the 1.0.0 identifier and is a valid 1.0.0 document; the manifest judges it by 1.1.0
    assert res.schemas == ["sdm-1.0.0"] and res.ok
    return
  assert res.schemas == [f["schema"]]
  assert res.ok is f["valid"], res.summary()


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
