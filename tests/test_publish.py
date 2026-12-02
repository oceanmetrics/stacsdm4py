"""publish.py: a folder, an object store (obstore, in memory and on disk), a STAC API and the hosted Ocean Metrics API
(both through `httpx.MockTransport`: no request leaves the machine)."""

import email
import email.policy
import json
import sys

import httpx
import pytest

import stacsdm4py as s
from stacsdm4py import _spec
from stacsdm4py.publish import (HostedError, QuotaExceeded, check_names, check_quota, hosted_assets, item_errors,
                                rewrite_hrefs, store_options)

pub = sys.modules["stacsdm4py.publish"]
TOKEN = "tok_secret_0123456789"
API = "https://publish.example.org/v1"
TIFF = b"II*\x00" + b"\0" * 996            # 1000 bytes with the TIFF magic
PARQUET = b"PAR1" + b"\0" * 492 + b"PAR1"  # 500 bytes


def make_item(id, assets):
  return {"type": "Feature", "stac_version": "1.1.0", "stac_extensions": [_spec.SDM_1_1_0], "id": id,
          "bbox": [-10, 40, 0, 50], "links": [], "assets": assets,
          "geometry": {"type": "Polygon", "coordinates": [[[-10, 40], [0, 40], [0, 50], [-10, 50], [-10, 40]]]},
          "properties": {"datetime": "2019-01-01T00:00:00Z",
                         **s.describe("probability", "gam", "Example Marine Institute", taxon="Gadus morhua")}}


@pytest.fixture
def tree(tmp_path):
  """catalog/ with one collection `cod` of two Items; `a` has a COG and a table beside it, `b` an external asset."""
  root = tmp_path / "catalog"
  items = root / "cod" / "items"
  items.mkdir(parents=True)
  (items / "a.tif").write_bytes(TIFF)
  (items / "a.parquet").write_bytes(PARQUET)
  a = make_item("a", {"data": {"href": "./a.tif", "type": "image/tiff; application=geotiff; profile=cloud-optimized",
                               "roles": ["data"]},
                      "table": {"href": "./a.parquet", "type": "application/vnd.apache.parquet", "roles": ["data"]}})
  b = make_item("b", {"data": {"href": "https://example.org/elsewhere/b.tif", "type": "image/tiff", "roles": ["data"]}})
  coll = s.collection("cod", "Cod surfaces", [a, b], license="CC-BY-4.0", title="Cod")
  s.write_catalog(s.catalog("demo", "Demo node"), root, {"cod": (coll, [a, b])}, index=False)
  return root


def files_of(folder):
  return sorted(p.relative_to(folder).as_posix() for p in folder.rglob("*") if p.is_file())


# ---- a folder ----

def test_a_folder_target_gets_the_tree_as_it_is(tree, tmp_path):
  out = s.publish(tree, tmp_path / "www")
  assert out["kind"] == "folder" and out["files"] == 6 and out["rewritten"] == 0
  assert files_of(tmp_path / "www") == files_of(tree) == [
    "catalog.json", "cod/collection.json", "cod/items/a.json", "cod/items/a.parquet", "cod/items/a.tif",
    "cod/items/b.json"]
  for f in files_of(tree):
    assert (tmp_path / "www" / f).read_bytes() == (tree / f).read_bytes()


def test_base_url_makes_every_href_absolute_and_adds_self_links(tree, tmp_path):
  out = s.publish(tree, (tmp_path / "www").as_uri(), base_url="https://example.org/sdm/")
  assert out["rewritten"] == 4 and out["root"] == "https://example.org/sdm/catalog.json"
  item = json.loads((tmp_path / "www" / "cod" / "items" / "a.json").read_text())
  assert item["assets"]["data"]["href"] == "https://example.org/sdm/cod/items/a.tif"
  assert {l["rel"]: l["href"] for l in item["links"]} == {
    "root": "https://example.org/sdm/catalog.json", "parent": "https://example.org/sdm/cod/collection.json",
    "collection": "https://example.org/sdm/cod/collection.json", "self": "https://example.org/sdm/cod/items/a.json"}
  b = json.loads((tmp_path / "www" / "cod" / "items" / "b.json").read_text())
  assert b["assets"]["data"]["href"] == "https://example.org/elsewhere/b.tif"   # an absolute href is left alone
  cat = json.loads((tmp_path / "www" / "catalog.json").read_text())
  assert ("child", "https://example.org/sdm/cod/collection.json") in [(l["rel"], l["href"]) for l in cat["links"]]
  assert (tmp_path / "www" / "cod" / "items" / "a.tif").read_bytes() == TIFF
  assert json.loads((tree / "cod" / "items" / "a.json").read_text())["assets"]["data"]["href"] == "./a.tif"


def test_base_url_rewrites_the_hrefs_inside_the_item_index_as_in_the_json(tree, tmp_path):
  """regression: the index (items.parquet) holds whole Items; published under base_url it kept their relative hrefs
  while the Item files beside it had absolute ones."""
  pytest.importorskip("pyarrow")
  from stacsdm4py.assemble import multihash_sha256
  s.write_item_index(tree / "cod")
  before = (tree / "cod" / "items.parquet").read_bytes()
  assert [i["assets"]["data"]["href"] for i in s.read_item_index(tree / "cod" / "items.parquet")] == [
    "./a.tif", "https://example.org/elsewhere/b.tif"]
  www = tmp_path / "www"
  out = s.publish(tree, www, base_url="https://example.org/sdm")
  assert out["rewritten"] == 4 and out["indexes"] == 1 and out["files"] == 7
  index = s.read_item_index(www / "cod" / "items.parquet")
  assert [i["id"] for i in index] == ["a", "b"]
  for row in index:
    doc = json.loads((www / "cod" / "items" / f"{row['id']}.json").read_text())
    assert {k: a["href"] for k, a in row["assets"].items()} == {k: a["href"] for k, a in doc["assets"].items()}
    assert [(l["rel"], l["href"]) for l in row["links"]] == [(l["rel"], l["href"]) for l in doc["links"]]
    hrefs = [a["href"] for a in row["assets"].values()] + [l["href"] for l in row["links"]]
    assert hrefs and all(h.startswith("https://example.org/") for h in hrefs)
  assert index[0]["assets"]["data"]["href"] == "https://example.org/sdm/cod/items/a.tif"
  assert ("self", "https://example.org/sdm/cod/items/a.json") in [(l["rel"], l["href"]) for l in index[0]["links"]]
  # the collection's asset describes the file that was published, not the one in the source folder
  asset = json.loads((www / "cod" / "collection.json").read_text())["assets"]["items"]
  published = www / "cod" / "items.parquet"
  assert asset["href"] == "https://example.org/sdm/cod/items.parquet" and asset["roles"] == ["collection-mirror"]
  assert asset["file:size"] == published.stat().st_size and asset["file:checksum"] == multihash_sha256(published)
  assert published.read_bytes() != before
  # the source folder is not touched, and without base_url the index is copied byte for byte
  assert (tree / "cod" / "items.parquet").read_bytes() == before
  assert json.loads((tree / "cod" / "collection.json").read_text())["assets"]["items"]["href"] == "./items.parquet"
  out = s.publish(tree, tmp_path / "copy")
  assert out["indexes"] == 0 and (tmp_path / "copy" / "cod" / "items.parquet").read_bytes() == before
  # a dry run counts the index it would write and writes nothing
  out = s.publish(tree, tmp_path / "dry", base_url="https://example.org/sdm", dry_run=True)
  assert out["indexes"] == 1 and not (tmp_path / "dry").exists()


def test_an_object_store_gets_the_rewritten_item_index_too(tree, tmp_path):
  obstore = pytest.importorskip("obstore")
  pytest.importorskip("pyarrow")
  from obstore.store import MemoryStore
  s.write_item_index(tree / "cod")
  store = MemoryStore()
  out = s.publish(tree, "s3://bucket/sdm", store=store, base_url="https://example.org/sdm")
  assert out["indexes"] == 1
  (tmp_path / "items.parquet").write_bytes(bytes(obstore.get(store, "sdm/cod/items.parquet").bytes()))
  rows = s.read_item_index(tmp_path / "items.parquet")
  assert rows[0]["assets"]["table"]["href"] == "https://example.org/sdm/cod/items/a.parquet"
  coll = json.loads(bytes(obstore.get(store, "sdm/cod/collection.json").bytes()))
  assert coll["assets"]["items"]["file:size"] == (tmp_path / "items.parquet").stat().st_size


def test_rewrite_hrefs_resolves_dot_segments_and_replaces_an_old_self_link():
  doc = {"type": "Feature", "links": [{"rel": "self", "href": "http://old/x.json"},
                                      {"rel": "root", "href": "../../catalog.json"}],
         "assets": {"d": {"href": "../data/a b.tif"}, "e": {"href": "s3://bucket/x.tif"}}}
  out = rewrite_hrefs(doc, "cod/items/a.json", "https://example.org/sdm")
  assert [l["href"] for l in out["links"]] == ["https://example.org/sdm/catalog.json",
                                               "https://example.org/sdm/cod/items/a.json"]
  assert out["assets"]["d"]["href"] == "https://example.org/sdm/cod/data/a%20b.tif"
  assert out["assets"]["e"]["href"] == "s3://bucket/x.tif" and doc["assets"]["d"]["href"] == "../data/a b.tif"


def test_a_dry_run_writes_nothing_and_the_target_may_not_be_inside_the_source(tree, tmp_path):
  out = s.publish(tree, tmp_path / "www", dry_run=True)
  assert out["files"] == 6 and out["bytes"] > 1500 and not (tmp_path / "www").exists()
  with pytest.raises(ValueError, match="inside it"):
    s.publish(tree, tree / "out")
  with pytest.raises(NotADirectoryError):
    s.publish(tree / "catalog.json", tmp_path / "www")
  with pytest.raises(ValueError, match="unknown target"):
    s.publish(tree, "ftp://example.org/x")


def test_an_invalid_tree_is_not_published_unless_asked(tree, tmp_path):
  p = tree / "cod" / "items" / "b.json"
  doc = json.loads(p.read_text())
  doc["properties"]["sdm:response_type"] = "likelihood"
  p.write_text(json.dumps(doc))
  with pytest.raises(ValueError, match=r"not published.*b\.json.*sdm:response_type"):
    s.publish(tree, tmp_path / "www")
  assert not (tmp_path / "www").exists()
  assert s.publish(tree, tmp_path / "www", validate_first=False)["files"] == 6


# ---- an object store ----

def test_an_object_store_gets_every_file_under_the_prefix_with_rewritten_documents(tree):
  obstore = pytest.importorskip("obstore")
  from obstore.store import MemoryStore
  store = MemoryStore()
  out = s.publish(tree, "s3://bucket/sdm/v1x", store=store, base_url="https://example.org/sdm")
  assert out["kind"] == "store" and out["files"] == 6 and out["rewritten"] == 4
  keys = sorted(o["path"] for batch in obstore.list(store) for o in batch)
  assert keys == ["sdm/v1x/" + f for f in files_of(tree)]
  assert bytes(obstore.get(store, "sdm/v1x/cod/items/a.tif").bytes()) == TIFF
  item = json.loads(bytes(obstore.get(store, "sdm/v1x/cod/items/a.json").bytes()))
  assert item["assets"]["table"]["href"] == "https://example.org/sdm/cod/items/a.parquet"


def test_a_local_obstore_store_and_a_dry_run(tree, tmp_path):
  pytest.importorskip("obstore")
  from obstore.store import LocalStore
  (tmp_path / "bucket").mkdir()
  assert s.publish(tree, "gs://bucket", store=LocalStore(str(tmp_path / "bucket")), dry_run=True)["files"] == 6
  assert files_of(tmp_path / "bucket") == []
  s.publish(tree, "gs://bucket", store=LocalStore(str(tmp_path / "bucket")))
  assert files_of(tmp_path / "bucket") == files_of(tree)
  assert (tmp_path / "bucket" / "cod" / "items" / "a.json").read_bytes() == (tree / "cod" / "items" / "a.json").read_bytes()


def test_store_options_map_r2_to_its_s3_endpoint_from_the_environment():
  assert store_options("s3://bucket/a/b/", {}) == ("s3://bucket", "a/b", {})
  assert store_options("gs://bucket", {}) == ("gs://bucket", "", {})
  url, prefix, opts = store_options("r2://bucket/sdm", {"R2_ACCOUNT_ID": "abc", "R2_ACCESS_KEY_ID": "k",
                                                        "R2_SECRET_ACCESS_KEY": "x"})
  assert (url, prefix) == ("s3://bucket", "sdm")
  assert opts == {"endpoint": "https://abc.r2.cloudflarestorage.com", "region": "auto", "access_key_id": "k",
                  "secret_access_key": "x"}
  assert store_options("r2://b", {"R2_ENDPOINT": "https://example.org"})[2]["endpoint"] == "https://example.org"
  with pytest.raises(ValueError, match="R2_ACCOUNT_ID"):
    store_options("r2://bucket/sdm", {})
  with pytest.raises(ValueError, match="not an object-store target"):
    store_options("https://example.org", {})


# ---- a STAC API ----

class FakeApi:
  """a STAC API with the transaction extension, in memory."""

  def __init__(self, transaction=True):
    self.transaction = transaction
    self.collections, self.items, self.log = {}, {}, []

  def __call__(self, request: httpx.Request) -> httpx.Response:
    path = request.url.path.removeprefix("/stac").strip("/")
    self.log.append((request.method, path, request.headers.get("authorization")))
    body = json.loads(request.content) if request.content else None
    seg = path.split("/") if path else []
    if not seg:
      return httpx.Response(200, json={"conformsTo": ["https://api.stacspec.org/v1.0.0/core"] + (
        ["https://api.stacspec.org/v1.0.0/ogcapi-features/extensions/transaction"] if self.transaction else [])})
    if seg == ["collections"] and request.method == "POST":
      self.collections[body["id"]] = body
      return httpx.Response(201, json=body)
    if len(seg) == 2 and request.method == "GET":
      return httpx.Response(200 if seg[1] in self.collections else 404, json=self.collections.get(seg[1], {}))
    if len(seg) == 2 and request.method == "PUT":
      self.collections[seg[1]] = body
      return httpx.Response(200, json=body)
    if len(seg) == 3 and request.method == "POST":
      if (seg[1], body["id"]) in self.items:
        return httpx.Response(409, json={"code": "ConflictError"})
      if body["id"] == "refused":
        return httpx.Response(400, json={"code": "BadRequest", "description": "no"})
      self.items[(seg[1], body["id"])] = body
      return httpx.Response(201, json=body)
    if len(seg) == 4 and request.method == "PUT":
      self.items[(seg[1], seg[3])] = body
      return httpx.Response(200, json=body)
    return httpx.Response(404, json={})


def test_a_stac_api_gets_collections_and_items_created_then_updated(tree):
  api = FakeApi()
  client = httpx.Client(transport=httpx.MockTransport(api))
  out = s.publish(tree, "https://api.example.org/stac/", base_url="https://example.org/sdm", client=client,
                  token="api-token")
  assert out["kind"] == "api" and out["collections"] == {"created": 1, "updated": 0}
  assert out["items"] == {"created": 2, "updated": 0}
  assert sorted(api.items) == [("cod", "a"), ("cod", "b")] and list(api.collections) == ["cod"]
  a = api.items[("cod", "a")]
  assert a["collection"] == "cod" and a["assets"]["data"]["href"] == "https://example.org/sdm/cod/items/a.tif"
  assert a["links"] == [] and not [l for l in api.collections["cod"]["links"] if l["rel"] in ("item", "root", "self")]
  assert {auth for _, _, auth in api.log} == {"Bearer api-token"}
  again = s.publish(tree, "https://api.example.org/stac", base_url="https://example.org/sdm", client=client)
  assert again["collections"] == {"created": 0, "updated": 1} and again["items"] == {"created": 0, "updated": 2}


def test_a_stac_api_stores_no_files_so_relative_asset_hrefs_need_base_url(tree):
  api = FakeApi()
  with pytest.raises(ValueError, match="item a: assets data, table have relative hrefs.*base_url"):
    s.publish(tree, "https://api.example.org/stac", client=httpx.Client(transport=httpx.MockTransport(api)))
  assert not api.items and not api.collections


def test_an_api_without_the_transaction_extension_is_refused_before_anything_is_sent(tree):
  api = FakeApi(transaction=False)
  client = httpx.Client(transport=httpx.MockTransport(api))
  with pytest.raises(RuntimeError, match="transaction extension"):
    s.publish(tree, "https://api.example.org/stac", base_url="https://example.org/sdm", client=client)
  assert [m for m, _, _ in api.log] == ["GET"]
  out = s.publish(tree, "https://api.example.org/stac", base_url="https://example.org/sdm", client=client,
                  require_transaction=False, dry_run=True)
  assert out["items"] == {"created": 0, "updated": 0} and not api.items


def test_a_refusal_of_the_api_names_the_document_and_the_status(tree):
  p = tree / "cod" / "items" / "b.json"
  doc = json.loads(p.read_text())
  doc["id"] = "refused"
  p.write_text(json.dumps(doc))
  with pytest.raises(RuntimeError, match="refused item refused: HTTP 400"):
    s.publish(tree, "https://api.example.org/stac", base_url="https://example.org/sdm",
              client=httpx.Client(transport=httpx.MockTransport(FakeApi())))


# ---- the hosted API ----

def multipart(request: httpx.Request):
  """[(part name, file name, content type, bytes)] of a multipart/form-data request, in order."""
  head = b"Content-Type: " + request.headers["content-type"].encode() + b"\r\n\r\n"
  msg = email.message_from_bytes(head + request.content, policy=email.policy.HTTP)
  return [(p.get_param("name", header="content-disposition"), p.get_filename(), p.get_content_type(),
           p.get_payload(decode=True)) for p in msg.iter_parts()]


class Hosted:
  """the hosted publish API, in memory: GET /me, PUT/DELETE an item, POST review and harvest, plans, token rotate."""

  def __init__(self, **account):
    self.account = {"user": "ada", "name": "Example User", "tier": "free", "quota_bytes": 10 * 1024 * 1024,
                    "used_bytes": 0, "items": 0, "max_item_bytes": 90 * 1024 * 1024, "unlimited": False,
                    "curator": False, "plan_status": None, "upgrade_url": "https://example.org/plans", **account}
    self.requests, self.puts, self.respond = [], [], None
    self.busy, self.retry_after = 0, "2"   # answer 409 publish_in_progress to the next `busy` PUT/DELETE requests
    self.adds = 0   # bytes the API adds to each stored Item (absolute hrefs, sizes, checksums)

  def __call__(self, request: httpx.Request) -> httpx.Response:
    path = request.url.path.removeprefix("/v1/")
    self.requests.append((request.method, path, request.headers.get("authorization")))
    public = (request.method, path.split("/")[0]) in (("GET", "plans"), ("POST", "harvest"))
    if not public and request.headers.get("authorization") != f"Bearer {TOKEN}":
      code = "missing_token" if "authorization" not in request.headers else "invalid_token"
      return httpx.Response(401, json={"error": code, "message": "no valid token"})
    if (request.method, path) == ("GET", "me"):
      return httpx.Response(200, json=self.account)
    if (request.method, path) == ("GET", "plans"):
      return httpx.Response(200, json={"billing": "off", "upgrade_url": "https://example.org/plans",
                                       "plans": [{"plan": "free", "quota_bytes": 10485760, "unlimited": False}]})
    if (request.method, path) == ("POST", "token/rotate"):
      return httpx.Response(200, json={"ok": True, "user": "ada", "token": "tok_new_abcdef"})
    if request.method in ("PUT", "DELETE") and self.busy > 0:
      self.busy -= 1
      if request.method == "PUT":
        self.puts.append((path, multipart(request)))
      return httpx.Response(409, headers={"retry-after": self.retry_after} if self.retry_after else {},
                            json={"error": "publish_in_progress", "message": "another publish or delete of this "
                                  "account is running", **({"retry_after": 2} if self.retry_after else {})})
    if request.method == "PUT":
      parts = multipart(request)
      self.puts.append((path, parts))
      if self.respond is not None:
        return self.respond
      item = json.loads(parts[0][3])
      size = sum(len(p[3]) for p in parts if p[0] == "item" or p[0].startswith("asset:")) + self.adds
      self.account["used_bytes"] += size
      base = f"https://storage.example.org/atlas/community/{path.removeprefix('collections/')}"
      return httpx.Response(200, json={
        "item_id": item["id"], "review_status": "draft", "bytes": size, "used_bytes": self.account["used_bytes"],
        "quota_bytes": self.account["quota_bytes"], "something_new": {"x": 1},
        "links": {"item": base + ".json", "collection": base.rsplit("/items/", 1)[0] + "/collection.json",
                  "atlas": "https://example.org/atlas?collection=x",
                  "assets": {k: f"{base}/{p[1]}" for p in parts if p[0].startswith("asset:")
                             for k, a in item["assets"].items() if a["href"] == item["assets"][p[0][6:]]["href"]}}})
    if request.method == "DELETE":
      return httpx.Response(200, json={"deleted": True, "released_bytes": 1500, "used_bytes": 0,
                                       "quota_bytes": self.account["quota_bytes"]})
    if request.method == "POST" and path.startswith("review/"):
      return httpx.Response(202, json={"status": "submitted", "item_id": path.split("/")[-1],
                                       "note": json.loads(request.content or b"{}").get("note")})
    if request.method == "POST" and path.startswith("harvest/"):
      if path == "harvest/nowhere":
        return httpx.Response(404, json={"error": "unknown_node", "message": "no such node in the registry"})
      return httpx.Response(202, json={"node": path.split("/")[-1], "status": "queued", "body": len(request.content)})
    return httpx.Response(404, json={"error": "not_found", "message": "no such route"})

  def client(self):
    return httpx.Client(transport=httpx.MockTransport(self))


def hosted(tree, server, **kw):
  kw.setdefault("token", TOKEN)
  return s.publish(tree / "cod", "hosted", api=API, client=server.client(), **kw)


def test_hosted_publish_sends_each_item_with_its_files_and_returns_the_public_links(tree, capsys):
  server = Hosted()
  out = hosted(tree, server)
  assert [r[:2] for r in server.requests] == [("GET", "me"), ("PUT", "collections/ada/cod/items/a"),
                                              ("PUT", "collections/ada/cod/items/b")]
  path, parts = server.puts[0]
  assert [(name, ctype) for name, _, ctype, _ in parts] == [
    ("item", "application/geo+json"), ("collection", "application/json"), ("asset:data", "image/tiff"),
    ("asset:table", "application/vnd.apache.parquet")]
  assert parts[2][3] == TIFF and parts[3][3] == PARQUET and parts[2][1] == "a.tif"
  sent = json.loads(parts[0][3])
  assert sent["id"] == "a" and sent["collection"] == "cod" and sent["assets"]["data"]["href"] == "./a.tif"
  coll = json.loads(parts[1][3])
  assert coll["id"] == "cod" and coll["title"] == "Cod" and "links" not in coll and "assets" not in coll
  # item b names an external https:// asset: nothing is uploaded for it
  assert [name for name, *_ in server.puts[1][1]] == ["item", "collection"]
  assert out["kind"] == "hosted" and out["user"] == "ada" and out["target"] == API
  first = out["items"][0]
  assert first["item_id"] == "a" and first["collection"] == "cod" and first["review_status"] == "draft"
  assert first["links"]["assets"] == {
    "data": "https://storage.example.org/atlas/community/ada/cod/items/a/a.tif",
    "table": "https://storage.example.org/atlas/community/ada/cod/items/a/a.parquet"}
  assert first["bytes"] == 1500 + len(parts[0][3]) and out["used_bytes"] == server.account["used_bytes"]
  # the token goes in the Authorization header and nowhere else
  printed = capsys.readouterr()
  assert TOKEN not in json.dumps(out) and TOKEN not in printed.out + printed.err
  assert TOKEN not in b"".join(p[3] for _, ps in server.puts for p in ps).decode("latin-1")


def test_the_token_and_the_api_come_from_the_environment_and_a_missing_token_stops_before_any_request(tree, monkeypatch):
  server = Hosted()
  monkeypatch.delenv("STACSDM_TOKEN", raising=False)
  with pytest.raises(HostedError) as e:
    s.publish(tree / "cod", "hosted", api=API, client=server.client())
  assert (e.value.status, e.value.error) == (401, "missing_token") and "STACSDM_TOKEN" in str(e.value)
  assert server.requests == []
  monkeypatch.setenv("STACSDM_TOKEN", TOKEN)
  monkeypatch.setenv("STACSDM_API", "https://staging.example.org/v1/")
  seen = []
  transport = httpx.MockTransport(lambda r: (seen.append(str(r.url)), server(r))[1])
  assert s.me(client=httpx.Client(transport=transport))["user"] == "ada"
  assert seen == ["https://staging.example.org/v1/me"]
  assert pub._api_base(None) == "https://staging.example.org/v1"
  monkeypatch.delenv("STACSDM_API")
  assert pub._api_base(None) == "https://publish.oceanmetrics.io/v1"


def test_a_wrong_token_is_a_401_that_does_not_repeat_the_token(tree):
  with pytest.raises(HostedError) as e:
    hosted(tree, Hosted(), token="tok_wrong_999")
  assert (e.value.status, e.value.error) == (401, "invalid_token") and "tok_wrong_999" not in str(e.value)


def test_the_quota_is_checked_before_anything_is_uploaded_and_counts_the_item_json(tree):
  item_a = len(json.dumps({**json.loads((tree / "cod" / "items" / "a.json").read_text()), "collection": "cod"},
                          ensure_ascii=False).encode())
  item_b = len(json.dumps({**json.loads((tree / "cod" / "items" / "b.json").read_text()), "collection": "cod"},
                          ensure_ascii=False).encode())
  # the two asset files of a, the two Item documents (b's external asset costs nothing), and the allowance for what
  # the API adds to each stored Item
  need = 1500 + item_a + item_b + 2 * pub.ITEM_ALLOWANCE
  quota = 10 * 1024 * 1024
  server = Hosted(used_bytes=quota - need + 1)
  with pytest.raises(QuotaExceeded) as e:
    hosted(tree, server)
  err = e.value
  assert (err.status, err.error, err.needed_bytes, err.available_bytes) == (402, "quota_exceeded", need, need - 1)
  assert err.quota_bytes == quota and err.upgrade_url == "https://example.org/plans"
  assert "Nothing was uploaded" in str(err) and "https://example.org/plans" in str(err) and "free" in str(err)
  assert [r[:2] for r in server.requests] == [("GET", "me")]   # no PUT was made
  # the assets alone would have fitted: it is the Item JSON, which the API also stores, that does not
  assert quota - server.account["used_bytes"] > 1500
  fits = Hosted(used_bytes=quota - need)
  assert len(hosted(tree, fits)["items"]) == 2


def test_an_unlimited_account_has_no_quota_whatever_quota_bytes_says(tree):
  for quota in (9007199254740991, 10):
    server = Hosted(unlimited=True, quota_bytes=quota, used_bytes=5 * 10 ** 9, tier="institution")
    out = hosted(tree, server)
    assert len(out["items"]) == 2 and out["unlimited"] is True
  check_quota({"a": 10 ** 12}, {"unlimited": True, "quota_bytes": 10, "used_bytes": 0})
  with pytest.raises(QuotaExceeded):   # only the literal true is unlimited
    check_quota({"a": 11}, {"unlimited": "no", "quota_bytes": 10, "used_bytes": 0})
  with pytest.raises(HostedError, match="limit for one item"):   # the per-item ceiling still holds
    check_quota({"a": 101}, {"unlimited": True, "max_item_bytes": 100})


def test_an_item_over_max_item_bytes_is_refused_before_upload(tree):
  server = Hosted(max_item_bytes=1200)
  with pytest.raises(HostedError) as e:
    hosted(tree, server)
  assert (e.value.status, e.value.error) == (413, "too_large") and not isinstance(e.value, QuotaExceeded)
  assert "item a" in str(e.value) and "Nothing was uploaded" in str(e.value) and server.puts == []


def test_a_402_from_the_api_is_quota_exceeded_with_its_numbers(tree):
  server = Hosted()
  server.respond = httpx.Response(402, json={
    "error": "quota_exceeded", "message": "the account is full", "quota_bytes": 10485760, "used_bytes": 10480000,
    "bytes": 9000, "tier": "free", "upgrade_url": "https://example.org/plans"})
  with pytest.raises(QuotaExceeded) as e:
    hosted(tree, server)
  err = e.value
  assert (err.status, err.quota_bytes, err.used_bytes, err.available_bytes) == (402, 10485760, 10480000, 5760)
  assert err.upgrade_url == "https://example.org/plans" and "the account is full" in str(err)
  assert err.payload["tier"] == "free" and len(server.puts) == 1   # the first refusal stops the run


def test_a_413_from_the_api_is_too_large_with_the_limit(tree):
  server = Hosted()
  server.respond = httpx.Response(413, json={"error": "too_large", "message": "the item is too large",
                                             "max_item_bytes": 94371840})
  with pytest.raises(HostedError) as e:
    hosted(tree, server)
  assert (e.value.status, e.value.error) == (413, "too_large") and "90.0 MB" in str(e.value)
  assert e.value.payload["max_item_bytes"] == 94371840


def test_a_422_lists_the_problems_from_details_or_from_the_error_lines(tree):
  server = Hosted()
  server.respond = httpx.Response(422, json={
    "error": "invalid_item", "message": "the Item is not valid",
    "errors": ["/properties/sdm:method: must be string", ": must have required property 'id'"],
    "details": [{"pointer": "/properties/sdm:method", "message": "must be string", "keyword": "type"},
                {"pointer": "", "message": "must have required property 'id'", "keyword": "required"}]})
  with pytest.raises(HostedError) as e:
    hosted(tree, server)
  assert (e.value.status, e.value.error) == (422, "invalid_item")
  assert e.value.errors == [{"pointer": "/properties/sdm:method", "message": "must be string"},
                            {"pointer": "", "message": "must have required property 'id'"}]
  assert "/properties/sdm:method: must be string" in str(e.value)
  lines = {"errors": ["/assets/data/type: text/html is not hosted", ": must have required property 'id'",
                      "no pointer here: at all"]}
  assert item_errors(lines) == [{"pointer": "/assets/data/type", "message": "text/html is not hosted"},
                                {"pointer": "", "message": "must have required property 'id'"},
                                {"pointer": "", "message": "no pointer here: at all"}]
  assert item_errors({"errors": [{"pointer": "/id", "message": "x"}]}) == [{"pointer": "/id", "message": "x"}]
  assert item_errors({}) == []


@pytest.mark.parametrize("user, collection, item, says", [
  ("ada", "My Cod", "a", "collection name 'My Cod'.*lower-case.*collection='my-cod'"),
  ("ada", "cod--v2", "a", "collection name 'cod--v2'"),
  ("ada", "cod..x", "a", "collection name"),
  ("ada", "-cod", "a", "collection name"),
  ("Ada", "cod", "a", "user name 'Ada'"),
  ("ada", "cod", "a b", "item id 'a b'"),
  ("ada", "cod", "a..b", "item id"),
  ("ada", "cod", "_a", "item id '_a'.*starting with a letter or digit"),
  ("ada", "cod", ".a", "item id"),
  ("ada", "cod", "-a", "item id"),
  ("ada", "cod", "a" * 161, "item id"),
  ("ada", "v1", "a", "collection name 'v1' is 'v' and digits alone"),
  ("ada", "cod", "V20261101", "item name 'V20261101' is 'v' and digits alone"),
  ("v2", "cod", "a", "user name 'v2'"),
])
def test_names_the_api_would_refuse_are_refused_first(user, collection, item, says):
  with pytest.raises(HostedError, match=says) as e:
    check_names(user, collection, item)
  assert (e.value.status, e.value.error) == (400, "bad_path")


def test_names_the_api_takes_pass_and_a_bad_collection_name_stops_the_publish(tree):
  check_names("ada", "cod-v2", "v2-gam")
  check_names("a1", "north_sea.cod", "Gadus_morhua.2019-01")
  server = Hosted()
  with pytest.raises(HostedError, match="collection name 'v1'"):
    hosted(tree, server, collection="v1")
  assert server.puts == []
  out = hosted(tree, server, collection="north-sea-cod")
  assert server.puts[0][0] == "collections/ada/north-sea-cod/items/a"
  assert json.loads(server.puts[0][1][0][3])["collection"] == "north-sea-cod"
  assert json.loads(server.puts[0][1][1][3])["id"] == "north-sea-cod" and out["items"][0]["collection"] == "north-sea-cod"


def add_asset(tree, key, name, content, mtype=None):
  p = tree / "cod" / "items" / "a.json"
  doc = json.loads(p.read_text())
  if content is not None:
    (tree / "cod" / "items" / name).write_bytes(content)
  doc["assets"][key] = {"href": f"./{name}" if "://" not in name else name, "roles": ["metadata"],
                        **({"type": mtype} if mtype else {})}
  p.write_text(json.dumps(doc))


@pytest.mark.parametrize("name, mtype, says", [
  ("model.rds", None, r"asset 'extra' \(model.rds\) is a .rds file"),
  ("model.rds", "application/octet-stream", "type 'application/octet-stream'"),
  ("report.html", "text/html", "type 'text/html'"),
  ("notes.txt", "text/plain", "type 'text/plain'"),
  ("figure.png", "image/tiff", "a .png file declared as image/tiff"),
])
def test_a_file_the_api_does_not_host_is_refused_before_upload(tree, name, mtype, says):
  add_asset(tree, "extra", name, b"x" * 10, mtype)
  server = Hosted()
  with pytest.raises(HostedError, match=says) as e:
    hosted(tree, server)
  assert (e.value.status, e.value.error) == (422, "invalid_item")
  assert "https:// href" in str(e.value) and "Nothing was uploaded" in str(e.value) and server.puts == []


def test_the_hosted_media_types_go_by_declared_type_or_extension_and_external_assets_are_left_out(tree):
  for key, name, mtype in (("fig", "rc.png", None), ("doc", "odmap.csv", "text/csv"), ("svg", "roc.svg", None),
                           ("pdf", "report.pdf", "application/pdf"), ("bundle", "diagnostics.json", None),
                           ("tiles", "zones.pmtiles", "application/vnd.pmtiles")):
    add_asset(tree, key, name, b"x" * 7, mtype)
  add_asset(tree, "model", "https://example.org/models/cod.rds", None, "application/octet-stream")
  item = json.loads((tree / "cod" / "items" / "a.json").read_text())
  got = hosted_assets(item, tree / "cod" / "items" / "a.json")
  assert {k: (p.name, t) for k, (p, t) in got.items()} == {
    "data": ("a.tif", "image/tiff"), "table": ("a.parquet", "application/vnd.apache.parquet"),
    "fig": ("rc.png", "image/png"), "doc": ("odmap.csv", "text/csv"), "svg": ("roc.svg", "image/svg+xml"),
    "pdf": ("report.pdf", "application/pdf"), "bundle": ("diagnostics.json", "application/json"),
    "tiles": ("zones.pmtiles", "application/vnd.pmtiles")}
  server = Hosted()
  out = hosted(tree, server)
  names = [name for name, *_ in server.puts[0][1]]
  assert "asset:model" not in names and len(names) == 2 + 8
  assert out["items"][0]["bytes"] == 1500 + 6 * 7 + len(server.puts[0][1][0][3])


# ---- found by a run against the real API (platform workers/publish docs/local-e2e.md) ----

def test_the_patterns_are_the_apis_own():
  """src/paths.ts of the Worker: ITEM, ASSET_KEY and FILE each start with a letter or digit."""
  assert pub.SLUG_RE.pattern == r"^[a-z0-9](?:[a-z0-9_.-]{0,62}[a-z0-9])?$"
  assert pub.ITEM_RE.pattern == r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,159}$"
  assert pub.ASSET_KEY_RE.pattern == r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}$"
  assert pub.FILE_RE.pattern == r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$"
  check_names("ada", "cod", "a" * 160)
  check_names("ada", "cod", "0.cod_2019-01")


@pytest.mark.parametrize("key, name, says", [
  ("_fig", "rc.png", "asset key '_fig'.*starting with a letter or digit"),
  (".fig", "rc.png", "asset key"), ("-fig", "rc.png", "asset key"), (":fig", "rc.png", "asset key"),
  ("k" * 65, "rc.png", "asset key"),
  ("fig", "_rc.png", "file name '_rc.png'.*starting with a letter or digit"),
  ("fig", "response curve.png", "file name"), ("fig", "r" * 125 + ".png", "file name"),
])
def test_an_asset_key_or_file_name_the_api_refuses_is_refused_first(tree, key, name, says):
  add_asset(tree, key, name, b"x")
  server = Hosted()
  with pytest.raises(HostedError, match=says) as e:
    hosted(tree, server)
  assert (e.value.status, e.value.error) == (422, "invalid_item") and server.puts == []


def test_asset_keys_and_file_names_the_api_takes_pass(tree):
  add_asset(tree, "fig:1.a_b-c", "0rc_1.a-b.png", b"x")
  add_asset(tree, "k" * 64, "r" * 124 + ".png", b"x")
  assert len(hosted(tree, Hosted())["items"]) == 2


def test_sizes_read_in_the_unit_the_api_names_its_plans_in():
  assert pub._mb(10 * 1024 * 1024) == "10.0 MB" and pub._mb(90 * 1024 * 1024) == "90.0 MB"
  assert pub._mb(15_000_000) == "14.3 MB" and pub._mb(1500) == "1500 bytes" and pub._mb(104857) == "104857 bytes"
  assert pub._mb(104858) == "0.1 MB"


def test_an_item_larger_than_the_quota_is_a_quota_matter_not_too_large():
  """regression: `max_item_bytes` of GET /me is the smaller of the per-item ceiling and the quota. A 15 MB item on
  the 10 MB plan was refused as 413 too_large ("the limit for one item is 10.5 MB", no upgrade_url); the API and
  the R client say 402 quota exceeded."""
  mib = 1024 * 1024
  free = {"tier": "free", "quota_bytes": 10 * mib, "used_bytes": 0, "max_item_bytes": 10 * mib, "unlimited": False,
          "upgrade_url": "https://example.org/plans"}
  with pytest.raises(QuotaExceeded) as e:
    check_quota({"cog": 15_000_000}, free)
  assert (e.value.status, e.value.error, e.value.upgrade_url) == (402, "quota_exceeded", "https://example.org/plans")
  assert "14.3 MB" in str(e.value) and "10.0 MB quota" in str(e.value) and "https://example.org/plans" in str(e.value)
  # the ceiling is the limit only when it is below the quota (a paid plan, or an unlimited account)
  paid = {**free, "tier": "pro", "quota_bytes": 1024 * mib, "max_item_bytes": 90 * mib}
  with pytest.raises(HostedError) as e:
    check_quota({"cog": 95 * mib}, paid)
  assert (e.value.status, e.value.error) == (413, "too_large") and "90.0 MB" in str(e.value)
  assert not isinstance(e.value, QuotaExceeded)
  check_quota({"cog": 80 * mib}, paid)
  # over both: the API tests the ceiling before the room, and so does the client
  with pytest.raises(HostedError, match="too_large"):
    check_quota({"cog": 95 * mib}, {**paid, "used_bytes": 1000 * mib})
  with pytest.raises(QuotaExceeded):
    check_quota({"cog": 80 * mib}, {**paid, "used_bytes": 1000 * mib})
  with pytest.raises(HostedError, match="too_large"):
    check_quota({"cog": 95 * mib}, {**paid, "unlimited": True, "quota_bytes": 9007199254740991})
  with pytest.raises(HostedError, match="too_large"):   # no quota in the answer: max_item_bytes is the ceiling
    check_quota({"cog": 95 * mib}, {"max_item_bytes": 90 * mib})


def test_the_check_before_upload_allows_for_what_the_api_adds_to_the_stored_item(tree):
  estimate = hosted(tree, Hosted(), dry_run=True)["bytes"]
  assert pub.ITEM_ALLOWANCE == 2048
  # room for the Items as sent, not for the larger ones the API stores: refused before upload
  with pytest.raises(QuotaExceeded) as e:
    hosted(tree, Hosted(quota_bytes=estimate + 2 * pub.ITEM_ALLOWANCE - 1))
  assert e.value.needed_bytes == estimate + 2 * pub.ITEM_ALLOWANCE and "need about" in str(e.value)
  check_quota({"a": 100}, {"quota_bytes": 100, "used_bytes": 0})   # the allowance is the caller's to give
  with pytest.raises(QuotaExceeded):
    check_quota({"a": 100}, {"quota_bytes": 100, "used_bytes": 0}, allowance=1)


def test_bytes_of_the_result_is_what_the_api_says_it_stored(tree):
  server = Hosted()
  server.adds = 1100   # the stored Item is larger than the one sent
  out = hosted(tree, server)
  assert out["bytes"] == sum(i["bytes"] for i in out["items"]) == out["estimated_bytes"] + 2 * 1100
  assert out["bytes"] == server.account["used_bytes"] == out["used_bytes"]
  dry = hosted(tree, Hosted(), dry_run=True)
  assert dry["bytes"] == dry["estimated_bytes"] == out["estimated_bytes"] and dry["notes"] == []


def test_the_quota_check_can_be_left_to_the_api(tree):
  small = dict(quota_bytes=1000, used_bytes=0, max_item_bytes=1000)
  server = Hosted(**small)
  with pytest.raises(QuotaExceeded, match="Nothing was uploaded"):
    hosted(tree, server)
  assert server.puts == []
  # quota_check=False: the request is made, and the answer is the API's own 402
  server = Hosted(**small)
  server.respond = httpx.Response(402, json={"error": "quota_exceeded", "message": "publishing 4000 bytes would pass "
                                             "the free plan's quota of 1000 bytes (0 in use)", "quota_bytes": 1000,
                                             "used_bytes": 0, "bytes": 4000, "tier": "free",
                                             "upgrade_url": "https://example.org/plans"})
  with pytest.raises(QuotaExceeded) as e:
    hosted(tree, server, quota_check=False)
  assert len(server.puts) == 1 and "would pass the free plan's quota" in str(e.value)
  assert e.value.upgrade_url == "https://example.org/plans" and "Nothing was uploaded" not in str(e.value)
  # and an account the check would wrongly stop (a re-publish that replaces what is stored) goes through
  assert len(hosted(tree, Hosted(**small), quota_check=False)["items"]) == 2


def test_a_collection_part_over_256_kib_is_left_out_and_said(tree):
  path = tree / "cod" / "collection.json"
  coll = json.loads(path.read_text())
  coll["summaries"] = {"note": ["x" * (pub.COLLECTION_MAX_BYTES - 2000)]}
  path.write_text(json.dumps(coll))
  server = Hosted()
  out = hosted(tree, server)   # still under the limit: sent, nothing to say
  assert [name for name, *_ in server.puts[0][1]][:2] == ["item", "collection"] and out["notes"] == []
  assert len(server.puts[0][1][1][3]) <= pub.COLLECTION_MAX_BYTES == 262144
  coll["summaries"]["note"] = ["x" * (pub.COLLECTION_MAX_BYTES + 1)]
  path.write_text(json.dumps(coll))
  server = Hosted()
  with pytest.warns(UserWarning, match=r"collection cod: .*262144 bytes \(256 KiB\) the API reads, so it is not sent"):
    out = hosted(tree, server)
  assert [[name for name, *_ in parts][:2] for _, parts in server.puts] == [["item", "asset:data"], ["item"]]
  assert len(out["items"]) == 2 and len(out["notes"]) == 1 and "collection cod" in out["notes"][0]
  with pytest.warns(UserWarning, match="not sent"):   # a dry run says it too
    assert len(hosted(tree, Hosted(), dry_run=True)["notes"]) == 1


# ---- assets that share one file (a table listed once per value column) ----

def share(tree):
  """item `a` lists its table three times: the value, and the two bounds of its interval, columns of one file."""
  path = tree / "cod" / "items" / "a.json"
  item = json.loads(path.read_text())
  table = item["assets"]["table"]
  table["sdm:value_column"] = "mean"
  for col, kind in (("lo", "ci_lower"), ("hi", "ci_upper")):
    item["assets"][f"table_{col}"] = {"href": table["href"], "type": table["type"], "roles": ["uncertainty"],
                                      "sdm:value_column": col, "sdm:uncertainty_type": kind,
                                      "sdm:uncertainty_level": 0.95, "sdm:of": "table"}
  path.write_text(json.dumps(item, indent=2))
  return item


def test_assets_that_share_a_file_are_one_part_under_the_first_key_and_every_key_gets_its_url(tree):
  item = share(tree)
  got = hosted_assets(item, tree / "cod" / "items" / "a.json")
  assert list(got) == ["data", "table"]   # table_lo and table_hi are the same file as table
  server = Hosted()
  out = hosted(tree, server)
  parts = server.puts[0][1]
  assert [name for name, *_ in parts] == ["item", "collection", "asset:data", "asset:table"]
  assert parts[3][3] == PARQUET
  sent = json.loads(parts[0][3])   # the Item still lists every asset, each with the href they share
  assert [sent["assets"][k]["href"] for k in ("table", "table_lo", "table_hi")] == ["./a.parquet"] * 3
  first = out["items"][0]
  url = "https://storage.example.org/atlas/community/ada/cod/items/a/a.parquet"
  assert first["links"]["assets"] == {"data": url.replace(".parquet", ".tif"), "table": url, "table_lo": url,
                                      "table_hi": url}
  assert first["bytes"] == 1000 + 500 + len(parts[0][3])   # the table counts once


def test_a_shared_file_counts_once_against_the_quota_and_the_item_ceiling(tree):
  item = share(tree)
  ipath = tree / "cod" / "items" / "a.json"
  sent = {**item, "collection": "cod"}
  once = 1000 + 500 + len(json.dumps(sent, ensure_ascii=False).encode())
  b = len(json.dumps({**json.loads((tree / "cod" / "items" / "b.json").read_text()), "collection": "cod"},
                     ensure_ascii=False).encode())
  # room for the table once (and item b), not three times: accepted
  room = once + b + 2 * pub.ITEM_ALLOWANCE
  out = hosted(tree, Hosted(quota_bytes=room), dry_run=True)
  assert out["items"][0] == {"item_id": "a", "collection": "cod", "bytes": once, "assets": ["data", "table"]}
  assert len(hosted(tree, Hosted(quota_bytes=room))["items"]) == 2
  with pytest.raises(QuotaExceeded) as e:
    hosted(tree, Hosted(quota_bytes=room - 1))
  assert e.value.needed_bytes == room
  # the per-item ceiling too
  assert len(hosted(tree, Hosted(max_item_bytes=once + pub.ITEM_ALLOWANCE))["items"]) == 2
  with pytest.raises(HostedError, match="too_large"):
    hosted(tree, Hosted(max_item_bytes=once + pub.ITEM_ALLOWANCE - 1))
  # every sharing asset is still checked: a key or a type the API refuses stops the publish
  item["assets"]["table hi"] = item["assets"].pop("table_hi")
  ipath.write_text(json.dumps(item))
  with pytest.raises(HostedError, match="asset key 'table hi'"):
    hosted_assets(item, ipath)
  # two spellings of one path are two hrefs to the API, which pairs assets by their href: two parts
  item["assets"]["table_hi"] = {**item["assets"].pop("table hi"), "href": "a.parquet"}
  assert list(hosted_assets(item, ipath)) == ["data", "table", "table_hi"]


def test_a_shared_file_is_copied_once_to_a_folder_and_an_object_store_and_sent_to_no_stac_api(tree, tmp_path):
  share(tree)
  size = sum((tree / f).stat().st_size for f in files_of(tree))
  out = s.publish(tree, tmp_path / "www", base_url="https://example.org/sdm")
  assert out["files"] == 6 and files_of(tmp_path / "www") == files_of(tree)   # a.parquet once
  item = json.loads((tmp_path / "www" / "cod" / "items" / "a.json").read_text())
  assert [item["assets"][k]["href"] for k in ("table", "table_lo", "table_hi")] == [
    "https://example.org/sdm/cod/items/a.parquet"] * 3
  assert s.publish(tree, tmp_path / "copy")["bytes"] == size   # counted once
  obstore = pytest.importorskip("obstore")
  from obstore.store import MemoryStore
  store = MemoryStore()
  out = s.publish(tree, "s3://bucket/sdm", store=store)
  keys = sorted(o["path"] for batch in obstore.list(store) for o in batch)
  assert out["files"] == 6 and out["bytes"] == size and keys.count("sdm/cod/items/a.parquet") == 1
  # a STAC API stores documents only: the Item goes with its three assets naming the one public href
  api = FakeApi()
  s.publish(tree, "https://stac.example.org/stac", base_url="https://example.org/sdm",
            client=httpx.Client(transport=httpx.MockTransport(api)))
  posted = api.items[("cod", "a")]
  assert [posted["assets"][k]["href"] for k in ("table", "table_lo", "table_hi")] == [
    "https://example.org/sdm/cod/items/a.parquet"] * 3
  assert all(m in ("GET", "POST", "PUT") for m, *_ in api.log)


def test_a_relative_href_with_no_file_behind_it_is_an_error_not_a_silent_skip(tree):
  add_asset(tree, "gone", "missing.tif", None, "image/tiff")
  server = Hosted()
  with pytest.raises(HostedError, match="asset 'gone' names ./missing.tif, and there is no such file"):
    hosted(tree, server)
  assert server.puts == []


def test_a_hosted_dry_run_checks_everything_and_uploads_nothing(tree):
  server = Hosted()
  out = hosted(tree, server, dry_run=True)
  assert [r[:2] for r in server.requests] == [("GET", "me")]
  assert [(i["item_id"], i["assets"]) for i in out["items"]] == [("a", ["data", "table"]), ("b", [])]
  assert out["bytes"] == sum(i["bytes"] for i in out["items"]) > 1500
  with pytest.raises(QuotaExceeded):
    hosted(tree, Hosted(used_bytes=10 * 1024 * 1024 - 100), dry_run=True)


def test_invalid_items_are_not_sent_to_the_hosted_api(tree):
  p = tree / "cod" / "items" / "b.json"
  doc = json.loads(p.read_text())
  del doc["properties"]["sdm:method"]
  p.write_text(json.dumps(doc))
  server = Hosted()
  with pytest.raises(ValueError, match=r"not published, the Items are not valid: b\.json"):
    hosted(tree, server)
  assert server.requests == []


@pytest.fixture
def naps(monkeypatch):
  """the waits `publish` would sleep, recorded instead of slept."""
  waits = []
  monkeypatch.setattr(pub, "_sleep", waits.append)
  return waits


def test_a_busy_account_is_tried_again_after_retry_after_and_the_files_are_sent_whole_each_time(tree, naps):
  server = Hosted()
  server.busy = 2
  out = hosted(tree, server)
  assert [r[:2] for r in server.requests] == [("GET", "me")] + [("PUT", "collections/ada/cod/items/a")] * 3 + [
    ("PUT", "collections/ada/cod/items/b")]
  assert naps == [2.0, 4.0]   # Retry-After: 2, doubled for the next try
  # every try carried the whole files, not what was left of them after the first
  for _, parts in server.puts[:3]:
    assert [(name, len(body)) for name, _, _, body in parts][2:] == [("asset:data", 1000), ("asset:table", 500)]
    assert parts[2][3] == TIFF and parts[3][3] == PARQUET
  assert [i["item_id"] for i in out["items"]] == ["a", "b"]


def test_after_the_last_try_a_busy_account_is_a_clear_409(tree, naps):
  server = Hosted()
  server.busy = 99
  with pytest.raises(HostedError) as e:
    hosted(tree, server)
  assert (e.value.status, e.value.error, e.value.retry_after) == (409, "publish_in_progress", 2.0)
  assert "item 'a' was refused 3 times over 6 s" in str(e.value) and "one at a time" in str(e.value)
  assert TOKEN not in str(e.value)
  assert [r[0] for r in server.requests] == ["GET", "PUT", "PUT", "PUT"] and naps == [2.0, 4.0]   # 3 tries by default


def test_the_number_of_tries_is_an_argument_and_the_wait_has_a_default_and_a_ceiling(tree, naps, monkeypatch):
  server = Hosted()
  server.busy = 99
  with pytest.raises(HostedError, match="refused 1 time over 0 s"):
    hosted(tree, server, tries=1)
  assert naps == [] and [r[0] for r in server.requests] == ["GET", "PUT"]
  # no Retry-After: the client's own backoff, doubled each time, never above the ceiling
  server = Hosted()
  server.busy, server.retry_after = 5, None
  monkeypatch.setattr(pub, "RETRY_WAIT_MAX", 10.0)
  out = hosted(tree, server, tries=6)
  assert naps == [2.0, 4.0, 8.0, 10.0, 10.0] and len(out["items"]) == 2
  for bad in (0, -1, 1.5, True):
    with pytest.raises(ValueError, match="tries must be a whole number of at least 1"):
      hosted(tree, Hosted(), tries=bad)


def test_another_409_and_other_refusals_are_not_tried_again(tree, naps):
  server = Hosted()
  server.respond = httpx.Response(409, json={"error": "conflict", "message": "the item is under review"})
  with pytest.raises(HostedError, match=r"conflict \(409\)"):
    hosted(tree, server)
  assert naps == [] and [r[0] for r in server.requests] == ["GET", "PUT"]


def test_unpublish_waits_for_a_busy_account_too(naps):
  server = Hosted()
  server.busy = 1
  kw = dict(token=TOKEN, api=API, client=server.client(), user="ada")
  assert s.unpublish("cod", "a", **kw)["deleted"] is True
  assert [r[0] for r in server.requests] == ["DELETE", "DELETE"] and naps == [2.0]
  server.busy = 9
  with pytest.raises(HostedError, match="the delete was refused 2 times"):
    s.unpublish("cod", "a", tries=2, **kw)


def test_unpublish_review_and_plans_and_token_rotation():
  server = Hosted()
  kw = dict(token=TOKEN, api=API, client=server.client())
  assert s.unpublish("cod", "a", **kw)["released_bytes"] == 1500
  assert s.request_review("cod", "a", "ready for review", **kw) == {"status": "submitted", "item_id": "a",
                                                                   "note": "ready for review"}
  assert s.request_review("cod", "a", user="ada", **kw)["note"] is None
  assert [r[:2] for r in server.requests] == [
    ("GET", "me"), ("DELETE", "collections/ada/cod/items/a"), ("GET", "me"), ("POST", "review/ada/cod/a"),
    ("POST", "review/ada/cod/a")]
  assert s.plans(api=API, client=server.client())["plans"][0]["plan"] == "free"
  assert server.requests[-1] == ("GET", "plans", None)   # no token is sent where none is needed
  assert s.rotate_token(**kw) == "tok_new_abcdef"
  assert server.requests[-1][:2] == ("POST", "token/rotate")


def test_ping_harvester_posts_no_body_and_needs_no_token(monkeypatch):
  monkeypatch.delenv("STACSDM_TOKEN", raising=False)
  server = Hosted()
  assert s.ping_harvester("atlas", api=API, client=server.client()) == {"node": "atlas", "status": "queued", "body": 0}
  assert server.requests == [("POST", "harvest/atlas", None)]
  with pytest.raises(HostedError) as e:
    s.ping_harvester("nowhere", api=API, client=server.client())
  assert (e.value.status, e.value.error) == (404, "unknown_node")
