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
import re
import shutil
import tempfile
import time
import warnings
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
  (`missing_token`, `invalid_token`, `not_owner`, `quota_exceeded`, `too_large`, `invalid_item`, `bad_path`,
  `rate_limited`, ...), `payload` its JSON body, and for `invalid_item` `errors` lists `{pointer, message}`. The same
  error is raised, before anything is sent, by the checks the client makes itself (names, media types, sizes)."""

  def __init__(self, status: int, error: str, message: str, payload: Mapping[str, Any] | None = None):
    self.status, self.error, self.payload = status, error, dict(payload or {})
    self.errors: list[dict[str, str]] = []   # 422 invalid_item: [{pointer, message}]
    self.retry_after: float | None = None    # 409 publish_in_progress: the seconds the API asked to wait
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
  """a size for a message, in the unit the API names its plans in: 1 MB is 1024 * 1024 bytes (the 10 MB plan is
  10485760 bytes and reads "10.0 MB")."""
  return f"{n / 1024 ** 2:.1f} MB" if n >= 0.1 * 1024 ** 2 else f"{int(n)} bytes"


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


def _is_index(path: Path) -> bool:
  return path.suffix.lower() == ".parquet"


def _item_indexes(src_dir: Path, base_url: str) -> tuple[dict[str, bytes], dict[str, dict[str, dict]]]:
  """the item indexes of the tree (a Collection's Parquet asset with role `collection-mirror`), written again from
  the Items as they are published under `base_url`: an index holds whole Items, so the hrefs inside it must be the
  rewritten ones too. Returns the new bytes by path in the tree, and by collection document the `file:` fields of
  its index asset (the size and checksum of the new file)."""
  from . import assemble
  root = src_dir.resolve()
  files: dict[str, bytes] = {}
  fields: dict[str, dict[str, dict]] = {}
  for p in _tree(src_dir):
    coll = _stac_doc(p)
    if coll is None or coll.get("type") != "Collection":
      continue
    rel = p.relative_to(src_dir).as_posix()
    for key, a in (coll.get("assets") or {}).items():
      href = a.get("href")
      if assemble.INDEX_ROLE not in (a.get("roles") or []) or not isinstance(href, str) or has_scheme(href):
        continue
      index = (p.parent / href).resolve()
      if not index.is_file() or index.suffix.lower() != ".parquet" or root not in index.parents:
        continue
      items = [rewrite_hrefs(item, ipath.resolve().relative_to(root).as_posix(), base_url)
               for ipath, item in assemble._collection_items(p.parent, coll) if root in ipath.resolve().parents]
      if not items:
        continue
      with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp) / index.name
        assemble.write_index_file(items, rewrite_hrefs(coll, rel, base_url), out)
        files[index.relative_to(root).as_posix()] = out.read_bytes()
        fields.setdefault(rel, {})[key] = {k: v for k, v in (("file:size", out.stat().st_size),
                                                              ("file:checksum", assemble.multihash_sha256(out)))
                                            if k in a}
  return files, fields


def _payloads(src_dir: Path, base_url: str | None) -> Iterator[tuple[str, Path, bytes | None]]:
  """(path in the tree, file, the bytes to write instead of the file's own or None) for every file of the tree: with
  `base_url` a STAC document and an item index get new bytes, every other file is copied."""
  indexes, index_fields = _item_indexes(src_dir, base_url) if base_url else ({}, {})
  for p in _tree(src_dir):
    rel = p.relative_to(src_dir).as_posix()
    if rel in indexes:
      yield rel, p, indexes[rel]
      continue
    doc = _stac_doc(p) if base_url else None
    data = None
    if doc is not None:
      doc = rewrite_hrefs(doc, rel, base_url)
      for key, f in index_fields.get(rel, {}).items():
        doc["assets"][key].update(f)
      data = (json.dumps(doc, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
    yield rel, p, data


# ---- static targets ----

def _publish_folder(src_dir: Path, dst: Path, base_url: str | None, dry_run: bool) -> dict[str, Any]:
  if dst.resolve() == src_dir.resolve() or src_dir.resolve() in dst.resolve().parents:
    raise ValueError(f"the target {dst} is the source folder or inside it")
  n = size = docs = indexes = 0
  for rel, p, data in _payloads(src_dir, base_url):
    n, size = n + 1, size + (len(data) if data is not None else p.stat().st_size)
    docs, indexes = docs + (data is not None and not _is_index(p)), indexes + (data is not None and _is_index(p))
    if dry_run:
      continue
    out = dst / rel
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(data) if data is not None else shutil.copyfile(p, out)
  return {"kind": "folder", "target": str(dst), "files": n, "bytes": size, "rewritten": docs, "indexes": indexes,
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
  n = size = docs = indexes = 0
  for rel, p, data in _payloads(src_dir, base_url):
    key = f"{prefix}/{rel}" if prefix else rel
    n, size = n + 1, size + (len(data) if data is not None else p.stat().st_size)
    docs, indexes = docs + (data is not None and not _is_index(p)), indexes + (data is not None and _is_index(p))
    if dry_run:
      continue
    ctype = GEOJSON_T if (data is not None and b'"type": "Feature"' in data[:400]) else \
      (JSON_T if p.suffix == ".json" else mimetypes.guess_type(p.name)[0] or "application/octet-stream")
    body = data if data is not None else p
    try:
      obstore.put(store, key, body, attributes={"Content-Type": ctype})
    except NotImplementedError:   # a store without object attributes (a local folder)
      obstore.put(store, key, body)
  return {"kind": "store", "target": target, "files": n, "bytes": size, "rewritten": docs, "indexes": indexes,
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

SLUG_RE = re.compile(r"^[a-z0-9](?:[a-z0-9_.-]{0,62}[a-z0-9])?$")
# the patterns of the API (platform workers/publish src/paths.ts): each starts with a letter or digit
ITEM_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,159}$")
ASSET_KEY_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}$")
FILE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")
COLLECTION_MAX_BYTES = 256 * 1024   # the largest `collection` part the API reads
# the API stores a larger Item than the one sent (absolute hrefs, sizes, checksums, links: about 0.7 to 1.3 kB more
# in a run against the real server), so the size check before upload adds this much to every Item
ITEM_ALLOWANCE = 2048
VERSION_FOLDER_RE = re.compile(r"^v\d+$", re.IGNORECASE)
MAX_ASSETS = 50
# what the hosted API stores: media type -> the file extensions it goes with
HOSTED_TYPES = {
  "image/tiff": (".tif", ".tiff"), "application/vnd.apache.parquet": (".parquet",),
  "application/vnd.pmtiles": (".pmtiles",), "image/png": (".png",), "application/pdf": (".pdf",),
  "image/svg+xml": (".svg",), "application/json": (".json", ".geojson"), "application/geo+json": (".json", ".geojson"),
  "text/csv": (".csv",),
}
HOSTED_BY_EXT = {".tif": "image/tiff", ".tiff": "image/tiff", ".parquet": "application/vnd.apache.parquet",
                 ".pmtiles": "application/vnd.pmtiles", ".png": "image/png", ".pdf": "application/pdf",
                 ".svg": "image/svg+xml", ".json": "application/json", ".geojson": "application/geo+json",
                 ".csv": "text/csv"}


def _api_base(api: str | None) -> str:
  return (api or os.environ.get(API_ENV) or DEFAULT_API).rstrip("/")


def _token(token: str | None) -> str:
  token = token or os.environ.get(TOKEN_ENV)
  if not token:
    raise HostedError(401, "missing_token", f"no token: pass token=..., or set the environment variable {TOKEN_ENV}")
  return token


def item_errors(body: Mapping[str, Any]) -> list[dict[str, str]]:
  """the problems of a 422 `invalid_item` answer as `[{pointer, message}]`: from `details[]` when the API sent it,
  else from the `errors[]` lines, each `"<JSON Pointer>: <message>"`."""
  out = []
  details = body.get("details")
  if isinstance(details, list) and details:
    for d in details:
      if isinstance(d, Mapping):
        out.append({"pointer": str(d.get("pointer") or ""), "message": str(d.get("message") or "")})
    return out
  for e in body.get("errors") or []:
    if isinstance(e, Mapping):
      out.append({"pointer": str(e.get("pointer") or ""), "message": str(e.get("message") or "")})
    elif isinstance(e, str):
      head, sep, tail = e.partition(": ")
      is_pointer = sep and (head == "" or head.startswith("/"))
      out.append({"pointer": head if is_pointer else "", "message": tail if is_pointer else e})
  return out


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
  err = HostedError(r.status_code, error, message, body)
  for wait in (r.headers.get("retry-after"), body.get("retry_after")):
    try:
      err.retry_after = max(0.0, float(wait))
      break
    except (TypeError, ValueError):   # absent, or an HTTP date: the client's own backoff is used
      continue
  if error == "invalid_item":
    err.errors = item_errors(body)
    if err.errors:
      err.args = (err.args[0] + ": " + "; ".join(f"{e['pointer'] or '(item)'}: {e['message']}"
                                                 for e in err.errors[:10]),)
  return err


def _hosted(method: str, path: str, *, token: str | None, api: str | None, client=None, ok=(200,), auth: bool = True,
            **kw):
  base = _api_base(api)
  headers = {"Authorization": f"Bearer {_token(token)}"} if auth else {}
  c, own = _client(client, base)
  try:
    r = c.request(method, f"{base}/{path.lstrip('/')}", headers=headers, **kw)
  finally:
    if own:
      c.close()
  if r.status_code not in ok:
    raise _hosted_error(r)
  try:
    out = r.json() if r.content else {}
  except ValueError:
    out = {}
  return out if isinstance(out, dict) else {"result": out}


BUSY = "publish_in_progress"
TRIES = 3            # how often a publish or delete is sent while the account is busy
RETRY_WAIT = 2.0     # seconds before the second try when the API names none; doubled for each later one
RETRY_WAIT_MAX = 30.0
_sleep = time.sleep  # tests replace it


def _when_free(send, tries: int = TRIES, what: str = "publish"):
  """call `send()`; while the API answers 409 `publish_in_progress` (it takes one publish or delete per account at a
  time), wait and call it again, `tries` times in all. The wait is the API's `Retry-After` (else `RETRY_WAIT`),
  doubled for each further try and never above `RETRY_WAIT_MAX`. After the last try a `HostedError` says so."""
  if not isinstance(tries, int) or isinstance(tries, bool) or tries < 1:
    raise ValueError(f"tries must be a whole number of at least 1, not {tries!r}")
  waited = 0.0
  for n in range(1, tries + 1):
    try:
      return send()
    except HostedError as e:
      if e.status != 409 or e.error != BUSY:
        raise
      if n == tries:
        err = HostedError(409, BUSY, f"not done, the {what} was refused {tries} time{'s' if tries > 1 else ''} "
                          f"over {waited:g} s because another publish or delete of this account is still running: "
                          "send them one at a time, or try again later (tries= sets how often)", e.payload)
        err.retry_after = e.retry_after
        raise err from None
      wait = min(RETRY_WAIT_MAX, (RETRY_WAIT if e.retry_after is None else e.retry_after) * 2 ** (n - 1))
      _sleep(wait)
      waited += wait


def me(token: str | None = None, api: str | None = None, client=None) -> dict[str, Any]:
  """the signed-in account of the hosted API: `{user, name, tier, quota_bytes, used_bytes, items, max_item_bytes,
  unlimited, ...}` (the API may add fields). An unlimited plan has `unlimited: true`; its `quota_bytes` is then a
  placeholder (2^53 - 1), not a number to compute with."""
  return _hosted("GET", "me", token=token, api=api, client=client)


def plans(api: str | None = None, client=None) -> dict[str, Any]:
  """the plans of the hosted API (`GET /plans`, no token): `{billing, upgrade_url, plans: [{plan, quota_bytes,
  unlimited, for_sale}]}`."""
  return _hosted("GET", "plans", token=None, api=api, client=client, auth=False)


def rotate_token(token: str | None = None, api: str | None = None, client=None) -> str:
  """replace the account's token (`POST /token/rotate`): returns the new token, once; the old one stops working at
  once. The new token is returned to the caller and nowhere else: keep it (e.g. in `$STACSDM_TOKEN`)."""
  out = _hosted("POST", "token/rotate", token=token, api=api, client=client)
  if not out.get("token"):
    raise HostedError(502, "bad_answer", "the API answered without a new token; the old one may still work")
  return str(out["token"])


def check_names(user: str, collection: str, item: str) -> None:
  """the naming rules of the hosted API, checked before anything is sent: `user` and `collection` are lower-case
  slugs (`a-z 0-9 _ . -`, at most 64, starting and ending with a letter or digit, no `..`, no `--`); `item` is
  `A-Z a-z 0-9 _ . -`, at most 160, starting with a letter or digit, no `..`; none of the three is `v<digits>` alone (`v1`, `v20261101`), a name the
  storage keeps for immutable versioned folders. Raises `HostedError` (`bad_path`) naming the offender."""
  for kind, name in (("user", user), ("collection", collection)):
    if not isinstance(name, str) or not SLUG_RE.match(name) or ".." in name or "--" in name:
      raise HostedError(400, "bad_path", f"{kind} name {name!r} cannot be published under: use lower-case letters, "
                        "digits, '_', '.', '-' (at most 64, starting and ending with a letter or digit, no '..' and "
                        f"no '--'){', e.g. collection=' + repr(_slug(name)) if kind == 'collection' else ''}. "
                        "Nothing was uploaded.")
  if not isinstance(item, str) or not ITEM_RE.match(item) or ".." in item:
    raise HostedError(400, "bad_path", f"item id {item!r} cannot be published: use letters, digits, '_', '.', '-' "
                      "(at most 160, starting with a letter or digit, no '..'). Nothing was uploaded.")
  for kind, name in (("user", user), ("collection", collection), ("item", item)):
    if VERSION_FOLDER_RE.match(name):
      raise HostedError(400, "bad_path", f"{kind} name {name!r} is 'v' and digits alone, which the storage keeps for "
                        f"versioned folders: add to it (e.g. {name}-gam, cod-{name}). Nothing was uploaded.")


def _slug(name: Any) -> str:
  s = re.sub(r"[^a-z0-9_.-]+", "-", str(name).lower())
  s = re.sub(r"-{2,}", "-", re.sub(r"\.{2,}", ".", s)).strip("-._")
  return s[:64].rstrip("-._") or "collection"


def _item_path(user: str, collection: str, item: str) -> str:
  return "/".join(quote(s, safe="") for s in (user, collection)) + "/items/" + quote(item, safe="")


def unpublish(collection: str, item: str, *, user: str | None = None, token: str | None = None,
              api: str | None = None, client=None, tries: int = TRIES) -> dict[str, Any]:
  """delete one Item, and its stored assets, from the hosted API: `{deleted, released_bytes, used_bytes,
  quota_bytes}`. Always allowed, also over quota. While another publish or delete of the account runs (409
  `publish_in_progress`) it waits and tries again, `tries` times in all."""
  user = user or me(token, api, client)["user"]
  return _when_free(lambda: _hosted("DELETE", f"collections/{_item_path(user, collection, item)}", token=token,
                                    api=api, client=client, ok=(200, 202, 204)), tries, "delete")


def request_review(collection: str, item: str, note: str | None = None, *, user: str | None = None,
                   token: str | None = None, api: str | None = None, client=None) -> dict[str, Any]:
  """ask for a review of a published Item (`POST /review/<user>/<collection>/<item>`; the API answers 202)."""
  user = user or me(token, api, client)["user"]
  path = "review/" + "/".join(quote(s, safe="") for s in (user, collection, item))
  return _hosted("POST", path, token=token, api=api, client=client, ok=(200, 202),
                 json={"note": note} if note else {})


def ping_harvester(node: str, *, token: str | None = None, api: str | None = None, client=None) -> dict[str, Any]:
  """ask the community harvester to read a registered node now (`POST /harvest/<node>`, no body; the API answers
  202). The node must be in the registry (`nodes.json`). No token is needed: one is sent only when given."""
  has_token = bool(token or os.environ.get(TOKEN_ENV))
  return _hosted("POST", f"harvest/{quote(node, safe='')}", token=token, api=api, client=client, ok=(200, 202),
                 auth=has_token)


def hosted_assets(item: Mapping, item_path: Path) -> dict[str, tuple[Path, str]]:
  """asset key -> (file, media type) for the files of an Item that the hosted API will store: those of the assets
  whose href is a relative path. An asset with an `http(s)://` (or other absolute) href stays where it is: it is
  not uploaded and costs nothing. Assets that share one href (a table listed once per value column) are one file:
  it is here once, under the first of their keys in document order; the API stores and counts it once and gives
  every sharing asset its URL.

  Raises `HostedError` (`invalid_item`, before anything is sent) for a relative href with no file behind it, and for
  a file the API does not host: it takes COG/TIFF, Parquet, PMTiles, PNG, SVG, PDF, JSON and CSV, each under its own
  extension; an `.rds`, an HTML page, `text/plain` or `application/octet-stream` belongs elsewhere, named by an
  `https://` href."""
  assets = item.get("assets") or {}
  if len(assets) > MAX_ASSETS:
    raise HostedError(422, "invalid_item", f"item {item.get('id')}: {len(assets)} assets, the API takes at most "
                      f"{MAX_ASSETS} an item. Nothing was uploaded.")
  out: dict[str, tuple[Path, str]] = {}
  sent: set[str] = set()   # the hrefs already listed: every asset is checked, a shared file is listed once
  for k, a in assets.items():
    href = a.get("href") if isinstance(a, Mapping) else None
    if not isinstance(href, str) or has_scheme(href):
      continue
    if not ASSET_KEY_RE.match(str(k)):
      raise HostedError(422, "invalid_item", f"item {item.get('id')}: asset key {k!r} is not one the API takes "
                        "(letters, digits, '_', '.', ':', '-', at most 64, starting with a letter or digit). "
                        "Nothing was uploaded.")
    p = (item_path.parent / href).resolve()
    if not p.is_file():
      raise HostedError(422, "invalid_item", f"item {item.get('id')}: asset {k!r} names {href}, and there is no such "
                        f"file beside the Item ({p}). Nothing was uploaded.")
    if not FILE_RE.match(p.name) or ".." in p.name:
      raise HostedError(422, "invalid_item", f"item {item.get('id')}: asset {k!r}: the file name {p.name!r} is not "
                        "one the API takes (letters, digits, '_', '.', '-', at most 128, starting with a letter or "
                        "digit, no '..'). Nothing was uploaded.")
    ext = p.suffix.lower()
    declared = str(a.get("type") or "").split(";")[0].strip().lower()
    mtype = declared or HOSTED_BY_EXT.get(ext, "")
    if mtype not in HOSTED_TYPES or ext not in HOSTED_TYPES[mtype]:
      what = f"type {declared!r}" if declared and declared not in HOSTED_TYPES else f"a {ext or 'no-extension'} file" \
        + (f" declared as {declared}" if declared else "")
      raise HostedError(422, "invalid_item", f"item {item.get('id')}: asset {k!r} ({p.name}) is {what}, which the "
                        "hosted API does not store. It takes COG/TIFF (.tif), Parquet (.parquet), PMTiles "
                        "(.pmtiles), PNG, SVG, PDF, JSON and CSV. Keep the file elsewhere and give the asset an "
                        "https:// href. Nothing was uploaded.")
    if href not in sent:
      sent.add(href)
      out[k] = (p, mtype)
  return out


def check_quota(needs: Mapping[str, int], account: Mapping[str, Any], allowance: int = 0) -> None:
  """the client-side size check, before any byte is sent: `needs` maps item id -> the bytes it will store (its
  asset files plus the Item JSON itself, which the API counts), `allowance` is added to each for what the API adds
  to the stored Item. It answers as the API would:

  - `HostedError` 413 `too_large` for an item over the per-item ceiling. `max_item_bytes` of `GET /me` is the
    smaller of that ceiling and the quota, so it is the ceiling only when it is below `quota_bytes` (or the account
    is unlimited): an item larger than a quota that is itself the limit is a quota matter;
  - `QuotaExceeded` (402) when the total does not fit `quota_bytes - used_bytes`. An account with `unlimited: true`
    has no quota (its `quota_bytes` is a placeholder).

  The figures are an estimate: a re-publish is counted in full although the API first releases the bytes it
  replaces, and the API's own count is the one that holds (`publish(quota_check=False)` leaves the check to it)."""
  is_int = lambda v: isinstance(v, int) and not isinstance(v, bool)
  needs = {k: n + allowance for k, n in needs.items()}
  limit, quota, used = account.get("max_item_bytes"), account.get("quota_bytes"), account.get("used_bytes")
  unlimited = account.get("unlimited") is True
  if is_int(limit) and (unlimited or not is_int(quota) or limit < quota):
    for item_id, n in needs.items():
      if n > limit:
        raise HostedError(413, "too_large", f"item {item_id} is about {_mb(n)} with its assets; the limit for one "
                          f"item is {_mb(limit)} (tier {account.get('tier', '?')}). Nothing was uploaded.",
                          {"max_item_bytes": limit, "bytes": n})
  if unlimited:
    return
  if is_int(quota) and is_int(used):
    total, free = sum(needs.values()), max(0, quota - used)
    if total > free:
      more = f" More space: {account['upgrade_url']}." if account.get("upgrade_url") else ""
      raise QuotaExceeded(f"{len(needs)} item(s) need about {_mb(total)}, and {_mb(free)} of the {_mb(quota)} quota "
                          f"is free (tier {account.get('tier', '?')}, {_mb(used)} used). Nothing was uploaded.{more}",
                          needed_bytes=total, quota_bytes=quota, used_bytes=used,
                          upgrade_url=account.get("upgrade_url"), status=402, payload=dict(account))


def _collection_part(coll: Mapping[str, Any], cid: str) -> bytes:
  """the optional `collection` part: the Collection's descriptive fields (the API keeps id, extent, structural links
  and the item index to itself)."""
  part = {k: v for k, v in coll.items() if k not in ("links", "assets", "id")}
  part["id"] = cid
  return json.dumps(part, ensure_ascii=False).encode("utf-8")


def _publish_hosted(src_dir: Path, collection: str | None, token: str | None, api: str | None, client,
                    dry_run: bool, validate_first: bool, tries: int = TRIES,
                    quota_check: bool = True) -> dict[str, Any]:
  found = _collections(src_dir)
  if not found or not any(items for _, _, items in found):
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
  user = account["user"]
  plan = []
  for _, coll, items in found:
    cid = collection or coll["id"]
    for ipath, item in items:
      check_names(user, cid, str(item.get("id")))
      files = hosted_assets(item, ipath)
      sent = copy.deepcopy(item)
      sent["collection"] = cid   # the API wants the Item's collection to be the collection of the path
      body = json.dumps(sent, ensure_ascii=False).encode("utf-8")
      # what the API will count: the stored Item JSON and each uploaded file, a file several assets share once
      # (external https:// assets cost nothing)
      plan.append((cid, coll, item["id"], body, files, len(body) + sum(p.stat().st_size for p, _ in files.values())))
  if quota_check:
    check_quota({item_id: n for _, _, item_id, _, _, n in plan}, account, ITEM_ALLOWANCE)
  # `bytes` is the client's estimate (the files and the Items as sent) until the API has answered: it stores a
  # larger Item, and its own figure replaces the estimate below
  estimate = sum(p[-1] for p in plan)
  out: dict[str, Any] = {"kind": "hosted", "target": _api_base(api), "user": user, "items": [],
                         "bytes": estimate, "estimated_bytes": estimate, "used_bytes": account.get("used_bytes"),
                         "quota_bytes": account.get("quota_bytes"), "unlimited": account.get("unlimited") is True,
                         "notes": []}
  collection_parts: dict[str, bytes | None] = {}
  for cid, coll, *_ in plan:
    if cid not in collection_parts:
      part = _collection_part(coll, cid)
      if len(part) > COLLECTION_MAX_BYTES:   # the API refuses the whole request for a larger part
        note = (f"collection {cid}: its description is {len(part)} bytes of JSON, more than the {COLLECTION_MAX_BYTES} "
                "bytes (256 KiB) the API reads, so it is not sent: the Items are published and the hosted "
                "collection keeps the fields it has (shorten summaries or providers to send them)")
        out["notes"].append(note)
        warnings.warn(note, stacklevel=3)
        part = None
      collection_parts[cid] = part
  if dry_run:
    out["items"] = [{"item_id": item_id, "collection": cid, "bytes": n, "assets": sorted(files)}
                    for cid, _, item_id, _, files, n in plan]
    return out
  answered = 0
  for cid, coll, item_id, body, files, n in plan:
    handles = []
    try:
      parts: list[tuple[str, tuple]] = [("item", ("item.json", body, GEOJSON_T))]
      if collection_parts[cid] is not None:
        parts.append(("collection", ("collection.json", collection_parts[cid], JSON_T)))
      for key, (p, mtype) in files.items():
        fh = open(p, "rb")
        handles.append(fh)
        parts.append((f"asset:{key}", (p.name, fh, mtype)))

      def send():
        for fh in handles:   # a second try sends the files from their start again
          fh.seek(0)
        return _hosted("PUT", f"collections/{_item_path(user, cid, item_id)}", token=token, api=api, client=client,
                       ok=(200, 201), files=parts)

      res = _when_free(send, tries, f"publish of item {item_id!r}")
    finally:
      for fh in handles:
        fh.close()
    out["items"].append({"collection": cid, **res})
    stored = res.get("bytes")
    answered += stored if isinstance(stored, int) and not isinstance(stored, bool) else n
    for k in ("used_bytes", "quota_bytes"):
      if k in res:
        out[k] = res[k]
  out["bytes"] = answered   # what the API says it stored (the estimate only for an answer without `bytes`)
  return out


# ---- the one function ----

def publish(src_dir: str | Path, target: str | Path, *, base_url: str | None = None, collection: str | None = None,
            token: str | None = None, api: str | None = None, client=None, store=None, dry_run: bool = False,
            validate_first: bool = True, require_transaction: bool = True, tries: int = TRIES,
            quota_check: bool = True) -> dict[str, Any]:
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
      STAC documents is rewritten to it and each document gets a `self` link; a Collection's item index
      (`items.parquet`) is written again from the rewritten Items, and its `file:size` and `file:checksum` follow.
      Without it the tree is copied as is.
    collection: hosted only: the collection name to publish under (default: the Collection's id).
    token: bearer token for the hosted API (default: `$STACSDM_TOKEN`) or for a STAC API.
    api: base URL of the hosted API (default: `$STACSDM_API`, else https://publish.oceanmetrics.io/v1).
    client: an `httpx.Client` to use (tests pass one with a mock transport).
    store: an obstore store to write to in place of the one `target` names (tests pass a `MemoryStore`).
    dry_run: do everything except write, upload or change the API; for `hosted` the quota check still runs.
    quota_check: hosted only: check the sizes against the account before uploading (`check_quota`). The check is an
      estimate: it adds a small allowance for what the API adds to each stored Item, and it counts a re-publish in
      full although the API first releases what it replaces. `False` leaves the answer to the API, whose figures
      are the ones that hold.
    validate_first: refuse to publish Items that fail `validate()`.
    tries: hosted only: how often an Item is sent while the API answers 409 `publish_in_progress` (it takes one
      publish or delete per account at a time); the wait between tries is its `Retry-After`, doubled each time.

  Returns:
    a dict with `kind` (`folder`, `store`, `api`, `hosted`), `target`, and what was done (`files` and `bytes`, the
    `rewritten` documents and item `indexes`;
    `collections` and `items` created and updated; or the hosted API's answer per item, with its links). Hosted:
    `bytes` is the sum the API says it stored (`estimated_bytes` is what the client counted before uploading; a dry
    run has only the estimate), and `notes` says what was left out (a `collection` part over 256 KiB).

  Raises:
    QuotaExceeded: hosted: the assets do not fit the free space of the account (checked before uploading), or the
      API answered 402.
    HostedError: any other refusal of the hosted API (401 `missing_token`/`invalid_token`, 413 `too_large`, 422
      `invalid_item`, 409 `publish_in_progress` after the last of `tries`).
  """
  src_dir = Path(src_dir)
  if not src_dir.is_dir():
    raise NotADirectoryError(f"{src_dir}: publish takes the folder of a catalog or of one collection")
  t = str(target)
  if t == "hosted":
    return _publish_hosted(src_dir, collection, token, api, client, dry_run, validate_first, tries, quota_check)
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
