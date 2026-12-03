"""harvest.py: end to end against two small static catalogs served by a local HTTP server (one all valid with an item
index, one with an invalid Item and one that is not an SDM), then again for the conditional requests (304) and the
rule for records that vanish; an API node through a mock transport."""

import hashlib
import json
import sys

import httpx
import pyarrow.parquet as pq
import pytest

import stacsdm4py as s
from stacsdm4py import _spec

hv = sys.modules["stacsdm4py.harvest"]
T1, T2, T3 = "2026-12-01T00:00:00Z", "2026-12-02T00:00:00Z", "2026-12-03T00:00:00Z"


def make_item(id, **over):
  item = {"type": "Feature", "stac_version": "1.1.0", "stac_extensions": [_spec.SDM_1_1_0], "id": id,
          "bbox": [-10.0, 40.0, 0.0, 50.0],
          "geometry": {"type": "Polygon", "coordinates": [[[-10, 40], [0, 40], [0, 50], [-10, 50], [-10, 40]]]},
          "links": [], "assets": {"data": {"href": f"https://example.org/data/{id}.tif", "type": "image/tiff",
                                           "roles": ["data"]}},
          "properties": {"datetime": None, "start_datetime": "2000-01-01T00:00:00Z",
                         "end_datetime": "2019-12-31T00:00:00Z",
                         **s.describe("probability", "gam", "Example Marine Institute", taxon="Gadus morhua")}}
  item["properties"].update(over)
  return item


def plain_item(id):
  item = make_item(id)
  item["stac_extensions"] = []
  item["properties"] = {"datetime": "2019-01-01T00:00:00Z"}
  return item


@pytest.fixture
def nodes(tmp_path, serve):
  """two nodes on a local server and the registry file that lists them."""
  good, mixed = tmp_path / "good", tmp_path / "mixed"
  a, b = make_item("a"), make_item("b", **{"sdm:method": "brt"})
  s.write_catalog(s.catalog("good", "A node whose records are all valid"), good,
                  {"cod": (s.collection("cod", "Cod", [a, b], license="CC-BY-4.0"), [a, b])})
  ok, bad, plain = make_item("ok"), make_item("bad", **{"sdm:response_type": "likelihood"}), plain_item("plain")
  s.write_catalog(s.catalog("mixed", "A node with a record that is not valid"), mixed,
                  {"whales": (s.collection("whales", "Whales", [ok], license="CC-BY-4.0"), [ok, bad, plain])},
                  index=False)
  (g_url, g_log), (m_url, m_log) = serve(good), serve(mixed)
  registry = tmp_path / "nodes.json"
  registry.write_text(json.dumps([
    {"id": "good", "title": "Good node", "url": f"{g_url}/catalog.json", "kind": "static",
     "contact": "info@oceanmetrics.io", "added": "2026-12-01"},
    {"id": "mixed", "title": "Mixed node", "url": f"{m_url}/catalog.json", "kind": "static",
     "contact": "info@oceanmetrics.io", "added": "2026-12-01"}]))
  return {"registry": registry, "good": good, "mixed": mixed, "good_url": g_url, "mixed_url": m_url,
          "good_log": g_log.log, "mixed_log": m_log.log, "out": tmp_path / "federation"}


def rows_of(out):
  return {(r["node"], r["collection"], r["id"]): r for r in hv.read_ledger(out)}


def test_the_first_run_writes_the_ledger_of_valid_items_and_says_what_was_wrong(nodes):
  res = s.harvest(nodes["registry"], nodes["out"], now=T1)
  ledger = nodes["out"] / "ledger"
  assert res["ledger"] == ledger and res["items"] == 3 and res["deprecated"] == 0
  assert sorted(p.name for p in ledger.iterdir()) == ["catalog.json", "collections.json", "items.parquet",
                                                      "nodes-status.json"]
  table = pq.read_table(ledger / "items.parquet")
  assert table.column_names == ["node", "collection", "id", "canonical", "harvested", "level", "checksum",
                                "sdm:response_type", "sdm:method", "sdm:source_authority", "sdm:temporal_interval",
                                "n_reviews", "rating_mean", "bbox", "datetime", "start_datetime", "end_datetime",
                                "deprecated", "deprecated_since", "item"]
  assert table.column_names == hv.LEDGER_COLUMNS
  assert str(table.schema.field("n_reviews").type) == "int32" and str(table.schema.field("rating_mean").type) == "double"
  rows = rows_of(nodes["out"])
  assert sorted(rows) == [("good", "cod", "a"), ("good", "cod", "b"), ("mixed", "whales", "ok")]
  r = rows[("mixed", "whales", "ok")]
  origin = json.loads((nodes["mixed"] / "whales" / "items" / "ok.json").read_text())
  assert r["canonical"] == f"{nodes['mixed_url']}/whales/items/ok.json" and r["harvested"] == T1
  assert r["level"] == "valid" and r["deprecated"] is False and r["deprecated_since"] is None
  assert json.loads(r["item"]) == origin
  assert r["checksum"] == hashlib.sha256(hv.canonical_item(origin)).hexdigest()
  assert (r["sdm:response_type"], r["sdm:method"], r["sdm:source_authority"], r["sdm:temporal_interval"]) == (
    "probability", "gam", "Example Marine Institute", "static")
  assert r["bbox"] == [-10.0, 40.0, 0.0, 50.0] and r["datetime"] is None
  assert r["n_reviews"] == 0 and r["rating_mean"] is None   # no sdm:reviews: none counted, no mean
  assert (r["start_datetime"], r["end_datetime"]) == ("2000-01-01T00:00:00Z", "2019-12-31T00:00:00Z")
  assert rows[("good", "cod", "b")]["sdm:method"] == "brt"
  assert rows[("good", "cod", "a")]["canonical"] == f"{nodes['good_url']}/cod/items/a.json"

  status = json.loads((ledger / "nodes-status.json").read_text())
  assert status == res["nodes"] and sorted(status) == ["good", "mixed"]
  g, m = status["good"], status["mixed"]
  assert g["reachable"] and g["last_seen"] == T1 and g["etag"] and g["collections"] == 1 and g["items"] == 2
  assert g["counts"] == {"valid": 2, "conformant": 0, "invalid": 0, "not_sdm": 0} and g["errors"] == []
  assert m["counts"] == {"valid": 1, "conformant": 0, "invalid": 1, "not_sdm": 1} and m["items"] == 3
  assert len(m["errors"]) == 1 and m["errors"][0]["count"] == 1
  assert m["errors"][0]["message"].startswith("[sdm-1.1.0] /properties/sdm:response_type:")
  assert m["errors"][0]["examples"] == [f"{nodes['mixed_url']}/whales/items/bad.json"]

  colls = json.loads((ledger / "collections.json").read_text())
  assert [(c["node"], c["id"], c["items"], c["source"]) for c in colls] == [
    ("good", "cod", 2, "index"), ("mixed", "whales", 3, "links")]
  assert colls[0]["canonical"] == f"{nodes['good_url']}/cod/collection.json" and colls[0]["collection"]["id"] == "cod"

  cat = json.loads((ledger / "catalog.json").read_text())
  assert cat["type"] == "Catalog" and [(l["rel"], l["href"]) for l in cat["links"] if l["rel"] == "child"] == [
    ("child", f"{nodes['good_url']}/catalog.json"), ("child", f"{nodes['mixed_url']}/catalog.json")]
  core = s.validate(cat)
  assert core.ok and "stac-core-1.1.0" in core.checks
  # the node with an item index was read from that one file: no request for an Item document
  assert not [p for _, p, _ in nodes["good_log"] if "/items/" in p]
  assert ("GET", "/cod/items.parquet", 200) in nodes["good_log"]
  assert (nodes["out"] / "state.json").is_file()


def test_a_second_run_is_answered_by_304_and_changes_nothing_but_the_time(nodes):
  s.harvest(nodes["registry"], nodes["out"], now=T1)
  before = rows_of(nodes["out"])
  nodes["good_log"].clear(), nodes["mixed_log"].clear()
  res = s.harvest(nodes["registry"], nodes["out"], now=T2)
  assert res["requests"] == {"fetched": 0, "not_modified": 3 + 5}   # catalog, collection, index; catalog, collection, 3 items
  assert {status for _, _, status in nodes["good_log"] + nodes["mixed_log"]} == {304}
  after = rows_of(nodes["out"])
  assert sorted(after) == sorted(before) and res["deprecated"] == 0
  for k in before:
    assert after[k]["harvested"] == T2 and after[k]["checksum"] == before[k]["checksum"]
    assert after[k]["item"] == before[k]["item"]
  assert res["nodes"]["mixed"]["counts"] == {"valid": 1, "conformant": 0, "invalid": 1, "not_sdm": 1}
  assert res["nodes"]["good"]["etag"] == json.loads((nodes["out"] / "state.json").read_text())["docs"][
    f"{nodes['good_url']}/catalog.json"]["etag"]


def remove_item(folder, coll, id):
  (folder / coll / "items" / f"{id}.json").unlink()
  p = folder / coll / "collection.json"
  doc = json.loads(p.read_text())
  doc["links"] = [l for l in doc["links"] if not l["href"].endswith(f"/{id}.json")]
  p.write_text(json.dumps(doc))


def test_a_record_gone_at_its_origin_is_kept_deprecated_for_thirty_days_then_dropped(nodes):
  s.harvest(nodes["registry"], nodes["out"], now=T1)
  remove_item(nodes["mixed"], "whales", "ok")
  res = s.harvest(nodes["registry"], nodes["out"], now=T2)
  r = rows_of(nodes["out"])[("mixed", "whales", "ok")]
  assert r["deprecated"] is True and r["deprecated_since"] == T2 and r["harvested"] == T1
  assert res["deprecated"] == 1 and res["nodes"]["mixed"]["deprecated"] == 1 and res["items"] == 3
  assert res["nodes"]["mixed"]["counts"]["valid"] == 0 and res["nodes"]["mixed"]["ledger_rows"] == 1
  assert rows_of(nodes["out"])[("good", "cod", "a")]["deprecated"] is False
  # still gone later: the date it was first missed stays
  s.harvest(nodes["registry"], nodes["out"], now="2026-12-31T00:00:00Z")
  assert rows_of(nodes["out"])[("mixed", "whales", "ok")]["deprecated_since"] == T2
  # more than 30 days after it was first missed: dropped
  res = s.harvest(nodes["registry"], nodes["out"], now="2027-01-02T00:00:01Z")
  assert ("mixed", "whales", "ok") not in rows_of(nodes["out"]) and res["items"] == 2 and res["deprecated"] == 0


def test_a_record_that_comes_back_is_no_longer_deprecated(nodes):
  s.harvest(nodes["registry"], nodes["out"], now=T1)
  keep = (nodes["mixed"] / "whales" / "items" / "ok.json").read_text()
  coll = (nodes["mixed"] / "whales" / "collection.json").read_text()
  remove_item(nodes["mixed"], "whales", "ok")
  s.harvest(nodes["registry"], nodes["out"], now=T2)
  (nodes["mixed"] / "whales" / "items" / "ok.json").write_text(keep)
  (nodes["mixed"] / "whales" / "collection.json").write_text(coll + " ")
  s.harvest(nodes["registry"], nodes["out"], now=T3)
  r = rows_of(nodes["out"])[("mixed", "whales", "ok")]
  assert r["deprecated"] is False and r["deprecated_since"] is None and r["harvested"] == T3


def test_an_item_that_turns_invalid_leaves_the_ledger_at_once(nodes):
  s.harvest(nodes["registry"], nodes["out"], now=T1)
  p = nodes["mixed"] / "whales" / "items" / "ok.json"
  doc = json.loads(p.read_text())
  del doc["properties"]["sdm:method"]
  p.write_text(json.dumps(doc))
  res = s.harvest(nodes["registry"], nodes["out"], now=T2)
  assert ("mixed", "whales", "ok") not in rows_of(nodes["out"])
  assert res["nodes"]["mixed"]["counts"]["invalid"] == 2 and res["deprecated"] == 0


def test_an_unreachable_node_is_flagged_and_its_rows_are_kept(nodes, tmp_path):
  s.harvest(nodes["registry"], nodes["out"], now=T1)
  registry = json.loads(nodes["registry"].read_text())
  registry[0]["url"] = "http://127.0.0.1:9/catalog.json"   # nothing listens there
  res = s.harvest(registry, nodes["out"], now=T2)
  g = res["nodes"]["good"]
  assert g["reachable"] is False and g["last_seen"] == T1 and g["last_tried"] == T2 and g["collections"] == 1
  assert "node not reachable at http://127.0.0.1:9/catalog.json" in g["errors"][0]["message"]
  rows = rows_of(nodes["out"])
  assert rows[("good", "cod", "a")]["harvested"] == T1 and rows[("good", "cod", "a")]["deprecated"] is False
  assert g["ledger_rows"] == 2 and res["items"] == 3 and res["deprecated"] == 0
  assert [c["id"] for c in json.loads((nodes["out"] / "ledger" / "collections.json").read_text())] == ["cod", "whales"]


def test_a_capped_collection_is_read_in_part_and_its_unseen_rows_are_not_deprecated(nodes):
  s.harvest(nodes["registry"], nodes["out"], now=T1)
  res = s.harvest(nodes["registry"], nodes["out"], now=T2, max_items_per_collection=1)
  assert res["nodes"]["good"]["items"] == 1 and res["nodes"]["good"]["partial"] == ["cod"]
  assert res["nodes"]["mixed"]["items"] == 1 and res["nodes"]["mixed"]["partial"] == ["whales"]
  rows = rows_of(nodes["out"])
  assert len(rows) == 3 and not any(r["deprecated"] for r in rows.values())
  assert sorted(r["harvested"] for r in rows.values()) == [T1, T2, T2]
  colls = json.loads((nodes["out"] / "ledger" / "collections.json").read_text())
  assert [c.get("truncated") for c in colls] == [1, 2]


def test_a_node_whose_index_cannot_be_read_falls_back_to_its_item_links(nodes):
  (nodes["good"] / "cod" / "items.parquet").write_bytes(b"not parquet")
  res = s.harvest(nodes["registry"], nodes["out"], now=T1)
  g = res["nodes"]["good"]
  assert g["counts"]["valid"] == 2 and "item index not read" in g["errors"][0]["message"]
  assert [p for _, p, _ in nodes["good_log"] if "/items/" in p] == ["/cod/items/a.json", "/cod/items/b.json"]


def test_the_state_file_can_live_elsewhere_and_the_user_agent_is_generic(nodes, tmp_path):
  seen = []
  transport = httpx.HTTPTransport()
  client = httpx.Client(transport=transport, event_hooks={"request": [lambda r: seen.append(r.headers["user-agent"])]})
  s.harvest(nodes["registry"], nodes["out"], tmp_path / "st" / "state.json", now=T1, client=client)
  assert (tmp_path / "st" / "state.json").is_file() and (tmp_path / "st" / "state-cache").is_dir()
  assert not (nodes["out"] / "state.json").exists()
  assert set(seen) == {f"stacsdm4py/{s.__version__} (harvester)"}


def test_canonical_item_is_key_order_whitespace_and_null_independent():
  a = {"type": "Feature", "id": "x", "geometry": None, "bbox": [1.0, 2, 3, 4.5],
       "properties": {"datetime": None, "sdm:method": "gam", "title": "é"}}
  b = {"properties": {"title": "é", "sdm:month": None, "sdm:method": "gam", "datetime": None}, "bbox": [1, 2.0, 3, 4.5],
       "collection": None, "geometry": None, "id": "x", "type": "Feature"}
  assert hv.canonical_item(a) == hv.canonical_item(b)
  assert hv.canonical_item(a) == ('{"bbox":[1,2,3,4.5],"geometry":null,"id":"x","properties":{"datetime":null,'
                                  '"sdm:method":"gam","title":"é"},"type":"Feature"}').encode()
  assert hv.canonical_item({**a, "id": "y"}) != hv.canonical_item(a)


@pytest.mark.parametrize("registry, says", [
  ({"id": "x"}, "JSON array"),
  ([{"id": "x", "url": "ftp://example.org/catalog.json"}], "http"),
  ([{"url": "https://example.org/catalog.json"}], "id and an http"),
  ([{"id": "x", "url": "https://example.org/c.json", "kind": "wfs"}], "not static or api"),
])
def test_a_registry_that_is_not_one_is_refused(tmp_path, registry, says):
  p = tmp_path / "nodes.json"
  p.write_text(json.dumps(registry))
  with pytest.raises(ValueError, match=says):
    s.harvest(p, tmp_path / "out")
  with pytest.raises(ValueError, match="twice"):
    s.harvest([{"id": "x", "url": "https://example.org/a.json"}, {"id": "x", "url": "https://example.org/b.json"}],
              tmp_path / "out")


def test_merge_ledger_keeps_the_rows_of_a_node_that_left_the_registry():
  old = [{"node": "gone", "collection": "c", "id": "i", "deprecated": False, "deprecated_since": None}]
  assert hv.merge_ledger(old, [], T2) == old


def test_an_api_node_is_paged_through_its_collections_and_items(tmp_path):
  items = [make_item(f"i{n}") for n in range(5)] + [make_item("bad", **{"sdm:temporal_interval": "weekly"})]
  base = "https://api.example.org/stac"
  log = []

  def api(request: httpx.Request) -> httpx.Response:
    path, q = request.url.path.removeprefix("/stac"), dict(request.url.params)
    log.append((path, q.get("page")))
    if path in ("", "/"):
      return httpx.Response(200, json={"type": "Catalog", "id": "api", "links": []}, headers={"ETag": '"root-1"'})
    if path == "/collections":
      return httpx.Response(200, json={"collections": [{"type": "Collection", "id": "fish", "title": "Fish"}],
                                       "links": []})
    if path == "/collections/fish/items":
      page = int(q.get("page", 1))
      chunk = items[(page - 1) * 4:page * 4]
      links = [{"rel": "next", "href": f"{base}/collections/fish/items?page={page + 1}"}] if page * 4 < len(items) else []
      feats = [{**it, "links": [{"rel": "self", "href": f"{base}/collections/fish/items/{it['id']}"}]} for it in chunk]
      return httpx.Response(200, json={"type": "FeatureCollection", "features": feats, "links": links})
    return httpx.Response(404)

  registry = [{"id": "api", "title": "An API node", "url": base, "kind": "api"}]
  client = httpx.Client(transport=httpx.MockTransport(api))
  res = s.harvest(registry, tmp_path / "out", now=T1, client=client)
  st = res["nodes"]["api"]
  assert st["counts"] == {"valid": 5, "conformant": 0, "invalid": 1, "not_sdm": 0} and st["kind"] == "api"
  assert st["etag"] is None or st["etag"] == '"root-1"'
  assert "/properties/sdm:temporal_interval" in st["errors"][0]["message"]
  assert [l for l in log if l[0] == "/collections/fish/items"] == [("/collections/fish/items", None),
                                                                 ("/collections/fish/items", "2")]
  rows = rows_of(tmp_path / "out")
  assert sorted(k[2] for k in rows) == ["i0", "i1", "i2", "i3", "i4"]
  assert rows[("api", "fish", "i0")]["canonical"] == f"{base}/collections/fish/items/i0"
  colls = json.loads((tmp_path / "out" / "ledger" / "collections.json").read_text())
  assert [(c["id"], c["items"], c["source"]) for c in colls] == [("fish", 6, "api")]
  capped = s.harvest(registry, tmp_path / "capped", now=T1, client=client, max_items_per_collection=2)
  assert capped["nodes"]["api"]["items"] == 2 and capped["nodes"]["api"]["partial"] == ["fish"]


# ---- reviews in the ledger ----

ORCID = "https://orcid.org/0000-0002-1825-0097"   # the fictional Josiah Carberry


def test_review_stats_counts_the_reviews_and_averages_the_ratings_given():
  rated = lambda *stars: {"properties": {"sdm:reviews": [
    {"reviewer": {"id": ORCID}, "date": "2026-11-20", **({"rating": n} if n else {})} for n in stars]}}
  assert hv.review_stats(rated(4, 5, None)) == (3, 4.5)
  assert hv.review_stats(rated(2)) == (1, 2.0)
  assert hv.review_stats(rated(None, None)) == (2, None)   # looked at, never rated: no mean, not zero
  assert hv.review_stats({"properties": {}}) == (0, None) and hv.review_stats({}) == (0, None)
  assert hv.review_stats({"properties": {"sdm:reviews": "x"}}) == (0, None)


def test_the_ledger_counts_the_reviews_of_each_item_and_gives_the_mean_rating(tmp_path, serve):
  r = lambda day, **kw: s.review(ORCID, day, **kw)
  items = [make_item("two-rated", **{"sdm:reviews": [r("2026-11-20", rating=4), r("2026-11-21", rating=5),
                                                     r("2026-11-22", comment="looked at")]}),
           make_item("unrated", **{"sdm:reviews": [r("2026-11-20")]}),
           make_item("none")]
  node = tmp_path / "node"
  s.write_catalog(s.catalog("node", "A node with reviewed surfaces"), node,
                  {"cod": (s.collection("cod", "Cod", items, license="CC-BY-4.0"), items)})
  url, _ = serve(node)
  s.harvest([{"id": "n", "title": "N", "url": f"{url}/catalog.json", "kind": "static"}], tmp_path / "out", now=T1)
  got = {k[2]: (v["n_reviews"], v["rating_mean"]) for k, v in rows_of(tmp_path / "out").items()}
  assert got == {"two-rated": (3, 4.5), "unrated": (1, None), "none": (0, None)}
  table = pq.read_table(tmp_path / "out" / "ledger" / "items.parquet")
  assert table.column("rating_mean").null_count == 2 and table.column("n_reviews").null_count == 0


# ---- contact details stay at the origin ----

CONTACTS = [{"name": "Josiah Carberry", "organization": "Example Marine Institute", "position": "Curator",
             "roles": ["host"], "emails": [{"value": "j.carberry@example.org", "roles": ["work"]}],
             "phones": [{"value": "+1 555 0100"}],
             "links": [{"href": "https://example.org/people/jc", "rel": "about"},
                       {"href": "mailto:j.carberry@example.org", "rel": "about"}]},
            {"organization": "Example Marine Institute", "emails": [{"value": "data@example.org"}]}]
PROVIDERS = [{"name": "Example Marine Institute", "roles": ["producer"], "url": "https://example.org",
              "email": "data@example.org", "phone": "+1 555 0101"}]


def test_without_contacts_removes_emails_and_phones_and_keeps_who_and_where():
  doc = {"type": "Collection", "id": "c", "contacts": CONTACTS, "providers": PROVIDERS,
         "geometry": {"type": "Point", "coordinates": [0, 0]},
         "assets": {"report": {"href": "https://example.org/r.pdf", "contacts": [{"name": "Josiah Carberry",
                                                                                 "emails": [{"value": "x@example.org"}]}]}},
         "properties": {"contacts": CONTACTS[:1], "providers": [{"name": "A lab", "url": "mailto:lab@example.org"}],
                        "sdm:reviews": [{"reviewer": {"name": "Josiah Carberry", "id": ORCID}, "date": "2026-11-20"}]}}
  before = json.dumps(doc, sort_keys=True)
  out = hv.without_contacts(doc)
  assert json.dumps(doc, sort_keys=True) == before   # the document given is not changed
  text = json.dumps(out)
  assert "@" not in text and "555" not in text and "mailto:" not in text
  assert out["contacts"] == [
    {"name": "Josiah Carberry", "organization": "Example Marine Institute", "position": "Curator", "roles": ["host"],
     "links": [{"href": "https://example.org/people/jc", "rel": "about"}]},
    {"organization": "Example Marine Institute"}]
  assert out["providers"] == [{"name": "Example Marine Institute", "roles": ["producer"], "url": "https://example.org"}]
  assert out["assets"]["report"] == {"href": "https://example.org/r.pdf", "contacts": [{"name": "Josiah Carberry"}]}
  assert out["properties"]["providers"] == [{"name": "A lab"}]
  # a review holds no contact detail by its schema, and is kept whole
  assert out["properties"]["sdm:reviews"] == doc["properties"]["sdm:reviews"] and out["geometry"] == doc["geometry"]
  # only the entries of contacts and providers are touched: another key named email is not this function's business
  assert hv.without_contacts({"id": "x", "email": "a@example.org", "contacts": "see the website"}) == {
    "id": "x", "email": "a@example.org", "contacts": "see the website"}


@pytest.fixture
def contact_node(tmp_path, serve):
  """a node whose Collection and Item carry contacts and providers with email addresses and telephone numbers."""
  item = make_item("a", contacts=CONTACTS, providers=PROVIDERS)
  coll = s.collection("cod", "Cod", [item], license="CC-BY-4.0", providers=PROVIDERS, extra={"contacts": CONTACTS})
  root = tmp_path / "node"
  s.write_catalog(s.catalog("node", "A node that names its people"), root, {"cod": (coll, [item])}, index=False)
  url, _ = serve(root)
  origin = json.loads((root / "cod" / "items" / "a.json").read_text())
  assert "j.carberry@example.org" in json.dumps(origin) and "@" in (root / "cod" / "collection.json").read_text()
  return {"registry": [{"id": "n", "title": "N", "url": f"{url}/catalog.json", "kind": "static"}],
          "origin": origin, "out": tmp_path / "out", "root": root}


def test_the_ledger_does_not_republish_contact_details(contact_node):
  out = contact_node["out"]
  s.harvest(contact_node["registry"], out, now=T1)
  row, = hv.read_ledger(out)
  assert "@" not in row["item"] and "555" not in row["item"]
  item = json.loads(row["item"])
  assert [c.get("name") for c in item["properties"]["contacts"]] == ["Josiah Carberry", None]
  assert item["properties"]["contacts"][0]["organization"] == "Example Marine Institute"
  assert item["properties"]["contacts"][0]["links"] == [{"href": "https://example.org/people/jc", "rel": "about"}]
  assert item["properties"]["providers"] == [{"name": "Example Marine Institute", "roles": ["producer"],
                                              "url": "https://example.org"}]
  assert item == hv.without_contacts(contact_node["origin"])   # nothing else differs from the origin
  # the checksum is the one of the Item at its origin, not of the copy held here
  assert row["checksum"] == hashlib.sha256(hv.canonical_item(contact_node["origin"])).hexdigest()
  assert row["checksum"] != hashlib.sha256(hv.canonical_item(item)).hexdigest()
  text = (out / "ledger" / "collections.json").read_text()
  coll = json.loads(text)[0]["collection"]
  assert "@" not in json.dumps(coll["contacts"]) and "@" not in json.dumps(coll["providers"]) and "@" not in text
  assert "555" not in text and coll["contacts"][0]["name"] == "Josiah Carberry"
  assert coll["providers"][0]["name"] == "Example Marine Institute"
  assert "leave out the email addresses" in json.loads((out / "ledger" / "catalog.json").read_text())["description"]
  # nothing at the origin was touched
  assert json.loads((contact_node["root"] / "cod" / "items" / "a.json").read_text()) == contact_node["origin"]


def test_redact_contacts_false_keeps_the_documents_as_the_node_serves_them(contact_node):
  out = contact_node["out"]
  s.harvest(contact_node["registry"], out, now=T1, redact_contacts=False)
  row, = hv.read_ledger(out)
  assert json.loads(row["item"]) == contact_node["origin"] and "j.carberry@example.org" in row["item"]
  assert row["checksum"] == hashlib.sha256(hv.canonical_item(json.loads(row["item"]))).hexdigest()
  coll = json.loads((out / "ledger" / "collections.json").read_text())[0]["collection"]
  assert coll["contacts"] == CONTACTS and coll["providers"] == PROVIDERS
  assert "leave out" not in json.loads((out / "ledger" / "catalog.json").read_text())["description"]


def test_rows_and_collections_kept_from_an_earlier_ledger_are_redacted_too(contact_node, tmp_path):
  """a ledger written with the contact details (by an earlier version, or with redact_contacts=False) loses them at
  the next run, also for a node that cannot be reached and whose rows are therefore kept, not read again."""
  out = contact_node["out"]
  s.harvest(contact_node["registry"], out, now=T1, redact_contacts=False)
  assert "@" in hv.read_ledger(out)[0]["item"]
  gone = [{**contact_node["registry"][0], "url": "http://127.0.0.1:9/catalog.json"}]
  res = s.harvest(gone, out, now=T2)
  assert res["nodes"]["n"]["reachable"] is False and res["items"] == 1
  row, = hv.read_ledger(out)
  assert row["harvested"] == T1 and "@" not in row["item"] and "555" not in row["item"]
  assert json.loads(row["item"]) == hv.without_contacts(contact_node["origin"])
  assert row["checksum"] == hashlib.sha256(hv.canonical_item(contact_node["origin"])).hexdigest()
  assert "@" not in (out / "ledger" / "collections.json").read_text()
  # and with redact_contacts=False a kept row stays as it is
  s.harvest(contact_node["registry"], tmp_path / "kept", now=T1, redact_contacts=False)
  s.harvest(gone, tmp_path / "kept", now=T2, redact_contacts=False)
  assert "j.carberry@example.org" in hv.read_ledger(tmp_path / "kept")[0]["item"]


def test_a_ledger_written_before_the_review_columns_gets_them_from_its_items(tmp_path, serve):
  item = make_item("a", **{"sdm:reviews": [s.review(ORCID, "2026-11-20", rating=3)]})
  plain = make_item("b")
  root = tmp_path / "node"
  s.write_catalog(s.catalog("node", "A node"), root,
                  {"cod": (s.collection("cod", "Cod", [item, plain], license="CC-BY-4.0"), [item, plain])})
  url, _ = serve(root)
  out = tmp_path / "out"
  s.harvest([{"id": "n", "title": "N", "url": f"{url}/catalog.json", "kind": "static"}], out, now=T1)
  path = out / "ledger" / "items.parquet"
  pq.write_table(pq.read_table(path).drop_columns(["n_reviews", "rating_mean"]), path)   # as 0.1.0 wrote it
  assert "n_reviews" not in hv.read_ledger(out)[0]
  s.harvest([{"id": "n", "title": "N", "url": "http://127.0.0.1:9/catalog.json", "kind": "static"}], out, now=T2)
  got = {k[2]: (v["harvested"], v["n_reviews"], v["rating_mean"]) for k, v in rows_of(out).items()}
  assert got == {"a": (T1, 1, 3.0), "b": (T1, 0, None)}
