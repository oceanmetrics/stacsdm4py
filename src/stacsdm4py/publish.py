"""publish a catalog: one function, three kinds of target.

- a folder (`/path`, `file:///path`) or an object store (`s3://`, `r2://`, `gs://`, `az://`): the static catalog tree
  is copied as it is, or with every href rewritten to the URL it will be served under (`base_url`);
- a STAC API (`https://.../`): Collections and Items are created or updated through the transaction extension;
- `hosted`: the Ocean Metrics publish API, which stores the Item and its asset files for a signed-in user.

The hosted API needs a bearer token, given as an argument or in the environment variable `STACSDM_TOKEN`. The token is
sent in the `Authorization` header and nowhere else: it is not written to disk, logged, or put in an error message.
"""

from __future__ import annotations

import copy
import json
import mimetypes
import os
import shutil
from pathlib import Path
from typing import Any, Iterator, Mapping
from urllib.parse import quote, urlparse

from ._util import GEOJSON_T, JSON_T, USER_AGENT, file_url_to_path, has_scheme, need, read_json

DEFAULT_API = "https://publish.oceanmetrics.io/v1"
API_ENV = "STACSDM_API"
TOKEN_ENV = "STACSDM_TOKEN"
STORE_SCHEMES = ("s3", "r2", "gs", "az", "abfs", "memory")
TRANSACTION = "ogcapi-features/extensions/transaction"
SKIP_NAMES = {".DS_Store"}


# ---- errors ----

class HostedError(RuntimeError):
  """the hosted publish API refused a request. `status` is the HTTP status, `error` the API's error code
  (`missing_token`, `invalid_token`, `quota_exceeded`, `too_large`, `invalid_item`, ...), `payload` its JSON body."""

  def __init__(self, status: int, error: str, message: str, payload: Mapping[str, Any] | None = None):
    self.status, self.error, self.payload = status, error, dict(payload or {})
    super().__init__(f"{error} ({status}): {message}")


class QuotaExceeded(HostedError):
  """the upload does not fit the account's quota: found before uploading (the client-side check) or returned by the
  API (402). `needed_bytes`, `available_bytes`, `quota_bytes`, `used_bytes` and `upgrade_url` say by how much."""

  def __init__(self, message: str, *, needed_bytes: int | None = None, quota_bytes: int | None = None,
               used_bytes: int | None = None, upgrade_url: str | None = None, status: int = 402,
               payload: Mapping[str, Any] | None = None):
    super().__init__(status, "quota_exceeded", message, payload)
    self.needed_bytes, self.quota_bytes, self.used_bytes, self.upgrade_url = (needed_bytes, quota_bytes, used_bytes,
                                                                              upgrade_url)

  @property
  def available_bytes(self) -> int | None:
    if self.quota_bytes is None or self.used_bytes is None:
      return None
    return max(0, self.quota_bytes - self.used_bytes)


def _mb(n: int | float) -> str:
  return f"{n / 1e6:.1f} MB" if n >= 1e5 else f"{int(n)} bytes"


# ---- the tree to publish ----

def _stac_doc(path: Path) -> dict | None:
  if path.suffix.lower() not in (".json", ".geojson"):
    return None
  try:
    doc = read_json(path)
  except (ValueError, OSError):
    return None
  return doc if isinstance(doc, dict) and doc.get("type") in ("Feature", "Collection", "Catalog") \
    and "stac_version" in doc else None


def _tree(src_dir: Path) -> Iterator[Path]:
  for p in sorted(src_dir.rglob("*")):
    if p.is_file() and p.name not in SKIP_NAMES and not p.name.endswith(".part"):
      yield p


def rewrite_hrefs(doc: dict, rel_path: str, base_url: str) -> dict:
  """a copy of a STAC document that sits at `rel_path` inside a catalog tree, with every relative link and asset
  href made absolute under `base_url`, and an absolute `self` link."""
  base_url = base_url.rstrip("/") + "/"
  here = base_url + quote(rel_path)
  out = copy.deepcopy(doc)

  def absolute(href: str) -> str:
    if has_scheme(href) or href.startswith("/"):
      return href
    folder = rel_path.rsplit("/", 1)[0] + "/" if "/" in rel_path else ""
    parts: list[str] = []
    for seg in (folder + href).split("/"):
      if seg == "..":
        if parts:
          parts.pop()
      elif seg not in (".", ""):
        parts.append(seg)
    return base_url + quote("/".join(parts))

  for l in out.get("links") or []:
    if isinstance(l.get("href"), str):
      l["href"] = absolute(l["href"])
  out["links"] = [l for l in out.get("links") or [] if l.get("rel") != "self"]
  out["links"].append({"rel": "self", "href": here,
                       "type": GEOJSON_T if out.get("type") == "Feature" else JSON_T})
  for a in (out.get("assets") or {}).values():
    if isinstance(a.get("href"), str):
      a["href"] = absolute(a["href"])
  return out


def _payloads(src_dir: Path, base_url: str | None) -> Iterator[tuple[str, Path, bytes | None]]:
  """(path in the tree, file, the bytes to write instead of the file's own or None) for every file of the tree."""
  for p in _tree(src_dir):
    rel = p.relative_to(src_dir).as_posix()
    doc = _stac_doc(p) if base_url else None
    data = None if doc is None else \
      (json.dumps(rewrite_hrefs(doc, rel, base_url), indent=2, ensure_ascii=False) + "\n").encode("utf-8")
    yield rel, p, data


# ---- static targets ----

def _publish_folder(src_dir: Path, dst: Path, base_url: str | None, dry_run: bool) -> dict[str, Any]:
  if dst.resolve() == src_dir.resolve() or src_dir.resolve() in dst.resolve().parents:
    raise ValueError(f"the target {dst} is the source folder or inside it")
  n = size = docs = 0
  for rel, p, data in _payloads(src_dir, base_url):
    n, size, docs = n + 1, size + (len(data) if data is not None else p.stat().st_size), docs + (data is not None)
    if dry_run:
      continue
    out = dst / rel
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(data) if data is not None else shutil.copyfile(p, out)
  return {"kind": "folder", "target": str(dst), "files": n, "bytes": size, "rewritten": docs,
          "root": (base_url.rstrip("/") + "/catalog.json") if base_url else str(dst / "catalog.json")}


def store_options(target: str, env: Mapping[str, str] | None = None) -> tuple[str, str, dict[str, Any]]:
  """(the URL to open with obstore, the key prefix, the options) of an object-store target. `r2://bucket/prefix` is
  Cloudflare R2: an S3 bucket at `https://<account>.r2.cloudflarestorage.com`, the account id read from
  `R2_ACCOUNT_ID` (or `CLOUDFLARE_ACCOUNT_ID`) or the endpoint from `R2_ENDPOINT` (or `AWS_ENDPOINT_URL`), and the
  keys from `R2_ACCESS_KEY_ID` / `R2_SECRET_ACCESS_KEY` when set (else the usual AWS variables)."""
  env = os.environ if env is None else env
  u = urlparse(target)
  if u.scheme not in STORE_SCHEMES:
    raise ValueError(f"{target}: not an object-store target ({', '.join(s + '://' for s in STORE_SCHEMES)})")
  prefix = u.path.strip("/")
  if u.scheme != "r2":
    return f"{u.scheme}://{u.netloc}", prefix, {}
  endpoint = env.get("R2_ENDPOINT") or env.get("AWS_ENDPOINT_URL")
  account = env.get("R2_ACCOUNT_ID") or env.get("CLOUDFLARE_ACCOUNT_ID")
  if not endpoint and not account:
    raise ValueError("an r2:// target needs the account: set R2_ACCOUNT_ID (or R2_ENDPOINT)")
  opts: dict[str, Any] = {"endpoint": endpoint or f"https://{account}.r2.cloudflarestorage.com", "region": "auto"}
  if env.get("R2_ACCESS_KEY_ID") and env.get("R2_SECRET_ACCESS_KEY"):
    opts.update(access_key_id=env["R2_ACCESS_KEY_ID"], secret_access_key=env["R2_SECRET_ACCESS_KEY"])
  return f"s3://{u.netloc}", prefix, opts


def _publish_store(src_dir: Path, target: str, base_url: str | None, dry_run: bool, store=None) -> dict[str, Any]:
  obstore = need("obstore", "publish", "publishing to an object store")
  url, prefix, opts = store_options(target) if store is None else (target, urlparse(target).path.strip("/"), {})
  if store is None and not dry_run:
    stores = need("obstore.store", "publish", "publishing to an object store")
    store = stores.MemoryStore() if url.startswith("memory://") else stores.from_url(url, **opts)
  n = size = docs = 0
  for rel, p, data in _payloads(src_dir, base_url):
    key = f"{prefix}/{rel}" if prefix else rel
    n, size, docs = n + 1, size + (len(data) if data is not None else p.stat().st_size), docs + (data is not None)
    if dry_run:
      continue
    ctype = GEOJSON_T if (data is not None and b'"type": "Feature"' in data[:400]) else \
      (JSON_T if p.suffix == ".json" else mimetypes.guess_type(p.name)[0] or "application/octet-stream")
    obstore.put(store, key, data if data is not None else p, attributes={"Content-Type": ctype})
  return {"kind": "store", "target": target, "files": n, "bytes": size, "rewritten": docs,
          "root": (base_url.rstrip("/") + "/catalog.json") if base_url else f"{target.rstrip('/')}/catalog.json"}


# ---- collections and items of a tree ----

def _collections(src_dir: Path) -> list[tuple[Path, dict, list[tuple[Path, dict]]]]:
  """(collection.json path, Collection, [(item path, Item), ...]) for every Collection found under `src_dir` (which
  may itself be one Collection's folder)."""
  from .assemble import _collection_items
  out = []
  for p in sorted(src_dir.rglob("collection.json")):
    coll = _stac_doc(p)
    if coll is not None and coll.get("type") == "Collection":
      out.append((p, coll, _collection_items(p.parent, coll)))
  return out


def _client(client, api: str, token: str | None = None, timeout: float = 120.0):
  if client is not None:
    return client, False
  import httpx
  headers = {"User-Agent": USER_AGENT}
  if token:
    headers["Authorization"] = f"Bearer {token}"
  return httpx.Client(base_url=api.rstrip("/") + "/", headers=headers, timeout=timeout, follow_redirects=True), True


# ---- a STAC API ----

def _publish_api(src_dir: Path, api: str, base_url: str | None, token: str | None, client, dry_run: bool,
                 require_transaction: bool = True) -> dict[str, Any]:
  import httpx
  api = api.rstrip("/")
  c, own = _client(client, api, None)
  auth = {"Authorization": f"Bearer {token}"} if token else {}
  url = lambda path: f"{api}/{path}"
  out: dict[str, Any] = {"kind": "api", "target": api, "collections": {"created": 0, "updated": 0},
                         "items": {"created": 0, "updated": 0}, "root": api}
  try:
    r = c.get(url(""), headers=auth)
    r.raise_for_status()
    conforms = r.json().get("conformsTo") or []
    if require_transaction and not any(TRANSACTION in str(x) for x in conforms):
      raise RuntimeError(f"{api} does not list the STAC API transaction extension in conformsTo: it cannot be "
                         "published to (require_transaction=False to try anyway)")
    for cpath, coll, items in _collections(src_dir):
      rel = cpath.relative_to(src_dir).as_posix()
      coll_out = rewrite_hrefs(coll, rel, base_url) if base_url else copy.deepcopy(coll)
      coll_out["links"] = [l for l in coll_out.get("links", []) if l.get("rel") not in
                           ("self", "root", "parent", "item", "items")]
      prepared = []
      for ipath, item in items:
        it = rewrite_hrefs(item, ipath.relative_to(src_dir).as_posix(), base_url) if base_url else copy.deepcopy(item)
        loose = [k for k, a in (it.get("assets") or {}).items() if not has_scheme(str(a.get("href", "")))]
        if loose:
          raise ValueError(f"item {item.get('id')}: assets {', '.join(loose)} have relative hrefs, and an API stores "
                           "no files: publish the files first and give base_url, the URL they are served under")
        it["collection"] = coll["id"]
        it["links"] = [l for l in it.get("links", []) if l.get("rel") not in ("self", "root", "parent", "collection")]
        prepared.append(it)
      if dry_run:
        continue
      exists = c.get(url(f"collections/{quote(coll['id'], safe='')}"), headers=auth).status_code == 200
      r = c.put(url(f"collections/{quote(coll['id'], safe='')}"), json=coll_out, headers=auth) if exists \
        else c.post(url("collections"), json=coll_out, headers=auth)
      _raise_api(r, f"collection {coll['id']}")
      out["collections"]["updated" if exists else "created"] += 1
      for it in prepared:
        base = f"collections/{quote(coll['id'], safe='')}/items"
        r = c.post(url(base), json=it, headers={**auth, "Content-Type": GEOJSON_T})
        if r.status_code == 409:
          r = c.put(url(f"{base}/{quote(it['id'], safe='')}"), json=it, headers={**auth, "Content-Type": GEOJSON_T})
          _raise_api(r, f"item {it['id']}")
          out["items"]["updated"] += 1
        else:
          _raise_api(r, f"item {it['id']}")
          out["items"]["created"] += 1
  finally:
    if own:
      c.close()
  return out


def _raise_api(r, what: str) -> None:
  if r.status_code >= 400:
    try:
      detail = json.dumps(r.json())[:500]
    except ValueError:
      detail = r.text[:500]
    raise RuntimeError(f"the API refused {what}: HTTP {r.status_code} {detail}")


# ---- the hosted Ocean Metrics API ----

def _api_base(api: str | None) -> str:
  return (api or os.environ.get(API_ENV) or DEFAULT_API).rstrip("/")


def _token(token: str | None) -> str:
  token = token or os.environ.get(TOKEN_ENV)
  if not token:
    raise HostedError(401, "missing_token", f"no token: pass token=..., or set the environment variable {TOKEN_ENV}")
  return token


def _hosted_error(r) -> HostedError:
  try:
    body = r.json()
  except ValueError:
    body = {}
  body = body if isinstance(body, dict) else {}
  error = str(body.get("error") or f"http_{r.status_code}")
  message = str(body.get("message") or r.reason_phrase or "request failed")
  if r.status_code == 402 or error == "quota_exceeded":
    quota, used = body.get("quota_bytes"), body.get("used_bytes")
    if isinstance(quota, int) and isinstance(used, int):
      message += f" (quota {_mb(quota)}, used {_mb(used)})"
    if body.get("upgrade_url"):
      message += f"; more space: {body['upgrade_url']}"
    return QuotaExceeded(message, quota_bytes=quota, used_bytes=used, upgrade_url=body.get("upgrade_url"),
                         status=r.status_code, payload=body)
  if error == "too_large" and isinstance(body.get("max_item_bytes"), int):
    message += f" (the limit for one item is {_mb(body['max_item_bytes'])})"
  if error == "invalid_item" and body.get("errors"):
    message += ": " + "; ".join(str(e if not isinstance(e, dict) else
                                    f"{e.get('pointer', '')}: {e.get('message', e)}") for e in body["errors"][:10])
  return HostedError(r.status_code, error, message, body)


def _hosted(method: str, path: str, *, token: str | None, api: str | None, client=None, ok=(200,), **kw):
  base = _api_base(api)
  tok = _token(token)
  c, own = _client(client, base)
  try:
    r = c.request(method, f"{base}/{path.lstrip('/')}", headers={"Authorization": f"Bearer {tok}"}, **kw)
  finally:
    if own:
      c.close()
  if r.status_code not in ok:
    raise _hosted_error(r)
  try:
    return r.json() if r.content else {}
  except ValueError:
    return {}


def me(token: str | None = None, api: str | None = None, client=None) -> dict[str, Any]:
  """the signed-in account of the hosted API: `{user, name, tier, quota_bytes, used_bytes, items, max_item_bytes}`."""
  return _hosted("GET", "me", token=token, api=api, client=client)


def _item_path(user: str, collection: str, item: str) -> str:
  return "/".join(quote(s, safe="") for s in (user, collection)) + "/items/" + quote(item, safe="")


def unpublish(collection: str, item: str, *, user: str | None = None, token: str | None = None,
              api: str | None = None, client=None) -> dict[str, Any]:
  """delete one Item, and its stored assets, from the hosted API."""
  user = user or me(token, api, client)["user"]
  return _hosted("DELETE", f"collections/{_item_path(user, collection, item)}", token=token, api=api, client=client,
                 ok=(200, 202, 204))


def request_review(collection: str, item: str, note: str | None = None, *, user: str | None = None,
                   token: str | None = None, api: str | None = None, client=None) -> dict[str, Any]:
  """ask for a review of a published Item (`POST /review/<user>/<collection>/<item>`; the API answers 202)."""
  user = user or me(token, api, client)["user"]
  path = "review/" + "/".join(quote(s, safe="") for s in (user, collection, item))
  return _hosted("POST", path, token=token, api=api, client=client, ok=(200, 202),
                 json={"note": note} if note else {})


def ping_harvester(node: str, *, token: str | None = None, api: str | None = None, client=None) -> dict[str, Any]:
  """ask the community harvester to read a registered node now (`POST /harvest/<node>`, no body; the API answers
  202). The node must be in the registry (`nodes.json`)."""
  return _hosted("POST", f"harvest/{quote(node, safe='')}", token=token, api=api, client=client, ok=(200, 202))


def _local_assets(item: Mapping, item_path: Path) -> dict[str, Path]:
  """asset key -> file, for the assets of an Item whose href is a relative path to a file that exists."""
  out = {}
  for k, a in (item.get("assets") or {}).items():
    href = a.get("href")
    if isinstance(href, str) and not has_scheme(href):
      p = (item_path.parent / href).resolve()
      if p.is_file():
        out[k] = p
  return out


def check_quota(needs: Mapping[str, int], account: Mapping[str, Any]) -> None:
  """the client-side quota check, before any byte is sent: `needs` maps item id -> the bytes of its asset files.
  Raises `HostedError` (`too_large`) for an item over `max_item_bytes` and `QuotaExceeded` when the total does not
  fit `quota_bytes - used_bytes`."""
  limit = account.get("max_item_bytes")
  if isinstance(limit, int):
    for item_id, n in needs.items():
      if n > limit:
        raise HostedError(413, "too_large", f"item {item_id} has {_mb(n)} of assets; the limit for one item is "
                          f"{_mb(limit)} (tier {account.get('tier', '?')}). Nothing was uploaded.",
                          {"max_item_bytes": limit, "bytes": n})
  quota, used = account.get("quota_bytes"), account.get("used_bytes")
  if isinstance(quota, int) and isinstance(used, int):
    total, free = sum(needs.values()), max(0, quota - used)
    if total > free:
      raise QuotaExceeded(f"{len(needs)} item(s) need {_mb(total)}, and {_mb(free)} of the {_mb(quota)} quota is free "
                          f"(tier {account.get('tier', '?')}, {_mb(used)} used). Nothing was uploaded.",
                          needed_bytes=total, quota_bytes=quota, used_bytes=used, status=402,
                          payload=dict(account))


def _publish_hosted(src_dir: Path, collection: str | None, token: str | None, api: str | None, client,
                    dry_run: bool, validate_first: bool) -> dict[str, Any]:
  found = _collections(src_dir)
  if not found:
    raise ValueError(f"{src_dir}: no collection.json with Items to publish")
  if collection is not None and len(found) > 1:
    raise ValueError(f"{src_dir} holds {len(found)} collections: publish one folder at a time to name it "
                     f"{collection!r}, or leave collection unset to use their ids")
  if validate_first:
    from .validate import validate
    bad = []
    for _, coll, items in found:
      for ipath, item in items:
        res = validate(item, core=False, advice=False)
        bad += [f"{ipath.name}: {e}" for e in res.errors]
    if bad:
      raise ValueError("not published, the Items are not valid: " + "; ".join(bad[:10]))
  account = me(token, api, client)
  plan = []
  for _, coll, items in found:
    for ipath, item in items:
      files = _local_assets(item, ipath)
      plan.append((collection or coll["id"], item, files, sum(p.stat().st_size for p in files.values())))
  check_quota({item["id"]: n for _, item, _, n in plan}, account)
  out: dict[str, Any] = {"kind": "hosted", "target": _api_base(api), "user": account["user"], "items": [],
                         "bytes": sum(n for *_, n in plan), "used_bytes": account.get("used_bytes"),
                         "quota_bytes": account.get("quota_bytes")}
  if dry_run:
    out["items"] = [{"item_id": item["id"], "collection": cid, "bytes": n} for cid, item, _, n in plan]
    return out
  for cid, item, files, _ in plan:
    handles = []
    try:
      parts: list[tuple[str, tuple]] = [("item", ("item.json", json.dumps(item).encode("utf-8"), GEOJSON_T))]
      for key, p in files.items():
        fh = open(p, "rb")
        handles.append(fh)
        mtype = (item["assets"][key].get("type") or mimetypes.guess_type(p.name)[0] or "application/octet-stream")
        parts.append((f"asset:{key}", (p.name, fh, mtype.split(";")[0].strip())))
      res = _hosted("PUT", f"collections/{_item_path(account['user'], cid, item['id'])}", token=token, api=api,
                    client=client, ok=(200, 201), files=parts)
    finally:
      for fh in handles:
        fh.close()
    out["items"].append({"collection": cid, **res})
    for k in ("used_bytes", "quota_bytes"):
      if k in res:
        out[k] = res[k]
  return out


# ---- the one function ----

def publish(src_dir: str | Path, target: str | Path, *, base_url: str | None = None, collection: str | None = None,
            token: str | None = None, api: str | None = None, client=None, store=None, dry_run: bool = False,
            validate_first: bool = True, require_transaction: bool = True) -> dict[str, Any]:
  """publish the catalog tree under `src_dir` (as `write_catalog` or `write_collection` lays it out).

  Args:
    target: where to publish:
      a folder path or `file:///...`: the tree is copied there;
      `s3://bucket/prefix`, `r2://bucket/prefix`, `gs://bucket/prefix`, `az://container/prefix`: the tree is put in
      the object store (credentials from the environment, as obstore reads them; see `store_options` for R2);
      an `http(s)://` URL of a STAC API with the transaction extension: its Collections and Items are created or
      updated (the asset files are not sent: give `base_url`, where they are served);
      `"hosted"`: the Ocean Metrics publish API stores each Item with its asset files.
    base_url: the public URL the tree is (or will be) served under. Static targets: every relative href in the
      STAC documents is rewritten to it and each document gets a `self` link; without it the tree is copied as is.
    collection: hosted only: the collection name to publish under (default: the Collection's id).
    token: bearer token for the hosted API (default: `$STACSDM_TOKEN`) or for a STAC API.
    api: base URL of the hosted API (default: `$STACSDM_API`, else https://publish.oceanmetrics.io/v1).
    client: an `httpx.Client` to use (tests pass one with a mock transport).
    store: an obstore store to write to in place of the one `target` names (tests pass a `MemoryStore`).
    dry_run: do everything except write, upload or change the API; for `hosted` the quota check still runs.
    validate_first: refuse to publish Items that fail `validate()`.

  Returns:
    a dict with `kind` (`folder`, `store`, `api`, `hosted`), `target`, and what was done (`files` and `bytes`;
    `collections` and `items` created and updated; or the hosted API's answer per item, with its links).

  Raises:
    QuotaExceeded: hosted: the assets do not fit the free space of the account (checked before uploading), or the
      API answered 402.
    HostedError: any other refusal of the hosted API (401 `missing_token`/`invalid_token`, 413 `too_large`, 422
      `invalid_item`).
  """
  src_dir = Path(src_dir)
  if not src_dir.is_dir():
    raise NotADirectoryError(f"{src_dir}: publish takes the folder of a catalog or of one collection")
  t = str(target)
  if t == "hosted":
    return _publish_hosted(src_dir, collection, token, api, client, dry_run, validate_first)
  if validate_first:
    from .validate import validate
    bad = []
    for p in _tree(src_dir):
      doc = _stac_doc(p)
      if doc is not None and doc.get("type") != "Catalog":
        bad += [f"{p.relative_to(src_dir)}: {e}" for e in validate(doc, core=False, advice=False).errors]
    if bad:
      raise ValueError("not published, the tree has invalid documents: " + "; ".join(bad[:10]))
  scheme = urlparse(t).scheme
  if scheme in ("http", "https"):
    return _publish_api(src_dir, t, base_url, token, client, dry_run, require_transaction)
  if scheme in STORE_SCHEMES:
    return _publish_store(src_dir, t, base_url, dry_run, store)
  if scheme not in ("", "file") and len(scheme) > 1:
    raise ValueError(f"{t}: unknown target; use a folder, {', '.join(s + '://' for s in STORE_SCHEMES[:4])}, the "
                     "URL of a STAC API, or 'hosted'")
  return _publish_folder(src_dir, Path(file_url_to_path(t)), base_url, dry_run)
