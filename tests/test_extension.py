"""extension.py: the pystac extension. Every example of the spec round-trips; one test per rule of the class."""

import json

import pystac
import pytest

from stacsdm4py import _spec, extension
from stacsdm4py.extension import FIELDS, PREFIX, SCHEMA_URI, SdmExtension
from stacsdm4py.validate import validate

EXAMPLES = sorted(p for p in _spec.examples_dir().glob("*.json"))


def sdm_fields(d):
  return {k: v for k, v in d.items() if k.startswith(PREFIX)}


def test_the_spec_has_examples_and_every_field_of_the_schema_is_a_property():
  assert len(EXAMPLES) >= 8
  schema_fields = set(_spec.schema("sdm-1.1.0")["definitions"]["fields"]["properties"])
  assert {PREFIX + f for f in FIELDS} == schema_fields
  for f in FIELDS:
    assert isinstance(getattr(SdmExtension, f), extension._Field)


@pytest.mark.parametrize("path", EXAMPLES, ids=lambda p: p.name)
def test_every_spec_example_round_trips_through_pystac_and_the_extension(path):
  doc = json.loads(path.read_text())
  cls = pystac.Item if doc["type"] == "Feature" else pystac.Collection
  obj = cls.from_dict(json.loads(path.read_text()), migrate=False)   # as written: no extension is migrated
  assert SdmExtension.has_extension(obj) and SdmExtension.declared_version(obj) == "1.1.0"
  out = obj.to_dict(include_self_link=False, transform_hrefs=False)
  # the document survives pystac untouched in everything the extension defines
  holder = doc["properties"] if doc["type"] == "Feature" else doc
  out_holder = out["properties"] if doc["type"] == "Feature" else out
  assert sdm_fields(out_holder) == sdm_fields(holder)
  assert out["stac_extensions"] == doc["stac_extensions"]
  for key, asset in (doc.get("assets") or {}).items():
    assert sdm_fields(out["assets"][key]) == sdm_fields(asset)
  for key, asset in (doc.get("item_assets") or {}).items():
    assert sdm_fields(out["item_assets"][key]) == sdm_fields(asset)
  assert validate(out, core=False).ok
  # the typed properties read exactly what the document holds, and writing them back changes nothing
  ext = SdmExtension.ext(obj)
  assert ext.to_dict() == sdm_fields(holder)
  for name in FIELDS:
    assert getattr(ext, name) == holder.get(PREFIX + name)
  ext.apply(**{name: getattr(ext, name) for name in FIELDS})
  again = obj.to_dict(include_self_link=False, transform_hrefs=False)
  assert sdm_fields(again["properties"] if doc["type"] == "Feature" else again) == sdm_fields(holder)
  for key, asset in (doc.get("assets") or {}).items():
    a = SdmExtension.ext(obj.assets[key])
    assert a.to_dict() == sdm_fields(asset)
    for name in FIELDS:   # an asset reads its own field, else the one it inherits from its Item or Collection
      assert getattr(a, name) == asset.get(PREFIX + name, holder.get(PREFIX + name))
  if doc["type"] == "Collection":
    for key, asset in (doc.get("item_assets") or {}).items():
      assert SdmExtension.ext(obj.item_assets[key]).to_dict() == sdm_fields(asset)
    s = SdmExtension.summaries(obj)
    for name in ("response_type", "method", "source_authority", "temporal_interval"):
      assert getattr(s, name) == (doc.get("summaries") or {}).get(PREFIX + name)


def new_item():
  return pystac.Item("x", {"type": "Point", "coordinates": [0, 0]}, [0, 0, 0, 0], None,
                     {"start_datetime": "2019-01-01T00:00:00Z", "end_datetime": "2019-12-31T00:00:00Z"})


def test_ext_refuses_an_item_without_the_extension_and_adds_it_on_request():
  item = new_item()
  with pytest.raises(pystac.ExtensionNotImplemented):
    SdmExtension.ext(item)
  ext = SdmExtension.ext(item, add_if_missing=True)
  assert item.stac_extensions == [SCHEMA_URI]
  ext.apply(response_type="probability", method="gam", source_authority="Example Institute",
            temporal_interval="static", predictors=["sst", {"name": "depth", "unit": "m"}])
  assert item.properties["sdm:method"] == "gam" and ext.predictor_names == ["sst", "depth"]
  assert validate(item.to_dict(include_self_link=False), core=False).ok


def test_a_field_set_to_none_is_removed_and_an_unknown_field_is_refused():
  ext = SdmExtension.ext(new_item(), add_if_missing=True)
  ext.value_unit = "probability"
  assert ext.item.properties["sdm:value_unit"] == "probability"
  ext.value_unit = None
  assert "sdm:value_unit" not in ext.item.properties
  with pytest.raises(KeyError, match="colour"):
    ext.apply(colour="red")


def test_areas_and_reviews_are_typed_properties_and_rating_mean_averages_the_ratings_given():
  from stacsdm4py import area, review
  ext = SdmExtension.ext(new_item(), add_if_missing=True)
  ext.apply(response_type="probability", method="gam", source_authority="Example Institute", temporal_interval="static")
  assert ext.areas is None and ext.reviews is None and ext.rating_mean is None
  ext.areas = [area("mask", scheme="eez", href="https://example.org/eez.parquet")]
  ext.reviews = [review("https://orcid.org/0000-0002-1825-0097", "2026-11-20", rating=4),
                 review("Josiah Carberry", "2026-11-21", rating=5), review("Josiah Carberry", "2026-11-22")]
  assert ext.item.properties["sdm:areas"] == [{"roles": ["mask"], "scheme": "eez",
                                               "href": "https://example.org/eez.parquet"}]
  assert [r.get("rating") for r in ext.reviews] == [4, 5, None] and ext.rating_mean == 4.5
  assert validate(ext.item.to_dict(include_self_link=False), core=False).ok
  ext.reviews = ext.reviews[2:]
  assert ext.rating_mean is None   # looked at, not rated
  ext.reviews = None
  assert "sdm:reviews" not in ext.item.properties


def test_a_document_on_a_released_identifier_has_the_extension_and_no_other_url_counts():
  for uri, version in ((_spec.SDM_1_0_0, "1.0.0"), (SCHEMA_URI, "1.1.0")):
    item = new_item()
    item.stac_extensions = [uri]
    assert SdmExtension.has_extension(item) and SdmExtension.declared_version(item) == version
    SdmExtension.ext(item)   # does not raise
  assert SdmExtension.declared_version(new_item()) is None
  # a download location of a schema, or an unreleased version, is not an identifier
  for uri in (_spec.SDM_1_0_0_ALIAS, "https://oceanmetrics.io/stac-sdm/v9.9.9/schema.json"):
    item = new_item()
    item.stac_extensions = [uri]
    assert not SdmExtension.has_extension(item) and SdmExtension.declared_version(item) is None
    with pytest.raises(pystac.ExtensionNotImplemented):
      SdmExtension.ext(item)


def test_ext_works_on_assets_and_refuses_other_objects():
  item = new_item()
  SdmExtension.ext(item, add_if_missing=True)
  item.add_asset("se", pystac.Asset("https://example.org/se.tif", roles=["uncertainty"]))
  a = SdmExtension.ext(item.assets["se"])
  a.apply(uncertainty_type="se", of="data")
  assert item.assets["se"].extra_fields == {"sdm:uncertainty_type": "se", "sdm:of": "data"}
  with pytest.raises(pystac.ExtensionTypeError):
    SdmExtension.ext(pystac.Catalog("c", "d"))


def test_the_migration_hook_is_opt_in_and_moves_the_identifier_to_1_1_0():
  doc = new_item().to_dict(include_self_link=False)
  doc["stac_extensions"] = [_spec.SDM_1_0_0]
  before = pystac.read_dict(json.loads(json.dumps(doc)))
  assert before.stac_extensions == doc["stac_extensions"]
  extension.register_hooks()
  try:
    after = pystac.read_dict(json.loads(json.dumps(doc)))
    assert SCHEMA_URI in after.stac_extensions
    assert not any(u in after.stac_extensions for u in (_spec.SDM_1_0_0, _spec.SDM_1_0_0_ALIAS))
  finally:
    pystac.EXTENSION_HOOKS.remove_extension_hooks(SCHEMA_URI)
