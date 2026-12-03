"""harvest a federation of SDM catalogs into a ledger: "index, do not move".

Nodes keep their own files and a root `catalog.json`. A registry file lists them:

    [{"id": "atlas", "title": "...", "url": "https://.../catalog.json", "kind": "static", "contact": "...",
      "added": "2026-12-02"}]

`harvest` polls each node with conditional requests (`ETag` / `Last-Modified`, remembered in a state file with the
bodies, so an unchanged document costs one 304), reads each Collection's one-file item index when it has one (a
Collection asset of media type `application/vnd.apache.parquet` with role `collection-mirror`), otherwise follows the
`child` / `item` links of a static catalog or pages `/collections/{id}/items` of an API, validates every record, and
writes:

    ledger/items.parquet       one row per valid Item: node, collection, id, canonical (its URL at the origin),
                               harvested, level (valid | conformant), checksum (sha256 of the canonical JSON of
                               the Item as it is at its origin), the four core sdm: fields, n_reviews (the number
                               of sdm:reviews, 0 when none), rating_mean (the mean of their ratings, null when no
                               review holds one), bbox, datetime, start_datetime, end_datetime, deprecated,
                               deprecated_since, and the Item itself as JSON text (item)
    ledger/collections.json    the Collections that hold them
    ledger/nodes-status.json   per node: last_seen, etag, counts by level, errors
    ledger/catalog.json        a STAC Catalog with a child link to each node's root

A record that is gone at its origin is kept for 30 days with `deprecated: true` and the date it was first missed in
`deprecated_since`, then dropped. A node that cannot be reached is flagged in the status file and its rows are kept.

The ledger does not republish contact details. Unless `redact_contacts=False`, the copies it holds (the `item` column
and the Collections of `collections.json`) leave out `emails` and `phones` of every entry of `contacts` (contacts
extension), any `email` or `phone` key of an entry of `providers`, and a `mailto:` or `tel:` link of either; names,
organisations, roles and web links stay. `checksum` is always that of the Item at its origin, so it verifies the
document at `canonical`, not the copy in `item` when that copy was redacted.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import io
import json
import os
from collections import Counter
from pathlib import Path
from typing import Any, Mapping, Sequence
from urllib.parse import urljoin

from ._util import PARQUET_T, STAC_VERSION, USER_AGENT, has_scheme, is_url, need, read_json, write_json
from .validate import REQUIRED_SDM, validate

RETENTION_DAYS = 30
INDEX_ROLE = "collection-mirror"
MAX_DEPTH = 6
ERROR_SAMPLES = 3


def canonical_item(item: Mapping[str, Any]) -> bytes:
  """the canonical JSON of an Item, the bytes its `checksum` is the sha256 of: keys sorted, no insignificant
  whitespace, UTF-8, null-valued object keys dropped (except `properties.datetime` and `geometry`), a float with an
  integral value written as an integer. An Item read as JSON and the same Item read from an item index then agree."""
  from .assemble import denull

  def norm(v: Any) -> Any:
    if isinstance(v, dict):
      return {k: norm(x) for k, x in v.items()}
    if isinstance(v, list):
      return [norm(x) for x in v]
    if isinstance(v, float) and v.is_integer() and abs(v) < 2 ** 53:
      return int(v)
    return v

  return json.dumps(norm(denull(dict(item))), sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()


# ---- what the ledger keeps of a record ----

CONTACT_HOLDERS = ("contacts", "providers")
CONTACT_KEYS = ("email", "emails", "phone", "phones")
CONTACT_SCHEMES = ("mailto:", "tel:")


def without_contacts(doc: Any) -> Any:
  """a copy of a STAC document without the contact details of its people and organisations: in every entry of a
  `contacts` or `providers` array, wherever it sits (a Collection's top level, an Item's `properties`, an asset),
  the keys `emails`, `phones`, `email` and `phone` are removed, and so is a link or `url` that is a `mailto:` or
  `tel:` address. Names, organisations, positions, roles, postal addresses and web links stay, and so does free text.
  The document given is not changed."""
  contact_url = lambda v: isinstance(v, str) and v.strip().lower().startswith(CONTACT_SCHEMES)

  def entry(e: Any) -> Any:
    if not isinstance(e, dict):
      return walk(e)
    out = {k: walk(v) for k, v in e.items() if k not in CONTACT_KEYS and not (k == "url" and contact_url(v))}
    if isinstance(out.get("links"), list):
      out["links"] = [l for l in out["links"] if not (isinstance(l, dict) and contact_url(l.get("href")))]
      if not out["links"]:
        del out["links"]
    return out

  def walk(v: Any) -> Any:
    if isinstance(v, dict):
      return {k: x if k == "geometry" else [entry(e) for e in x] if k in CONTACT_HOLDERS and isinstance(x, list)
              else walk(x) for k, x in v.items()}
    return [walk(x) for x in v] if isinstance(v, list) else v

  return walk(doc)


def review_stats(item: Mapping[str, Any]) -> tuple[int, float | None]:
  """(`n_reviews`, `rating_mean`) of an Item: the number of entries of `sdm:reviews` (0 when there is none) and the
  mean of the ratings they hold (None when no review holds a rating)."""
  props = item.get("properties") if isinstance(item.get("properties"), Mapping) else {}
  reviews = props.get("sdm:reviews") if isinstance(props.get("sdm:reviews"), list) else []
  stars = [r["rating"] for r in reviews if isinstance(r, Mapping) and isinstance(r.get("rating"), int)
           and not isinstance(r["rating"], bool)]
  return len(reviews), (sum(stars) / len(stars) if stars else None)


# ---- conditional HTTP with a body cache ----

class Fetcher:
  """GET with `If-None-Match` / `If-Modified-Since` from a state file; a 304 is answered from the cached body."""

  def __init__(self, state_path: Path, client, user_agent: str):
    self.path = Path(state_path)
    self.cache = self.path.parent / (self.path.stem + "-cache")
    self.client = client
    self.ua = user_agent
    self.state = read_json(self.path) if self.path.is_file() else {"version": 1, "docs": {}}
    self.stats = Counter()

  def _file(self, url: str) -> Path:
    return self.cache / hashlib.sha256(url.encode()).hexdigest()

  def get(self, url: str) -> bytes:
    known = self.state["docs"].get(url) or {}
    headers = {"User-Agent": self.ua}
    cached = self._file(url)
    if cached.is_file():
      if known.get("etag"):
        headers["If-None-Match"] = known["etag"]
      if known.get("last_modified"):
        headers["If-Modified-Since"] = known["last_modified"]
    r = self.client.get(url, headers=headers)
    if r.status_code == 304 and cached.is_file():
      self.stats["not_modified"] += 1
      return cached.read_bytes()
    if r.status_code != 200:
      raise OSError(f"HTTP {r.status_code} for {url}")
    self.stats["fetched"] += 1
    body = r.content
    if r.headers.get("etag") or r.headers.get("last-modified"):
      self.cache.mkdir(parents=True, exist_ok=True)
      cached.write_bytes(body)
      self.state["docs"][url] = {"etag": r.headers.get("etag"), "last_modified": r.headers.get("last-modified")}
    return body

  def json(self, url: str) -> Any:
    return json.loads(self.get(url))

  def etag(self, url: str) -> str | None:
    return (self.state["docs"].get(url) or {}).get("etag")

  def save(self) -> None:
    write_json(self.path, self.state)


# ---- walking one node ----

def _links(doc: Mapping, rel: str) -> list[Mapping]:
  return [l for l in doc.get("links") or [] if isinstance(l, Mapping) and l.get("rel") == rel
          and isinstance(l.get("href"), str)]


def _index_asset(coll: Mapping) -> Mapping | None:
  for a in (coll.get("assets") or {}).values():
    if isinstance(a, Mapping) and a.get("type") == PARQUET_T and INDEX_ROLE in (a.get("roles") or []):
      return a
  return None


class _Node:
  """what one run finds at one node."""

  def __init__(self, node: Mapping[str, Any], redact: bool = True):
    self.node = dict(node)
    self.keep = without_contacts if redact else (lambda doc: doc)   # what the ledger holds of a document
    self.collections: list[dict] = []
    self.records: list[dict] = []           # valid Items, as ledger rows
    self.seen: set[tuple[str, str]] = set()  # (collection, id) present at the origin, valid or not
    self.partial: set[str] = set()           # collections not read whole (capped, or unreachable)
    self.counts = Counter()
    self.errors = Counter()
    self.samples: dict[str, list[str]] = {}
    self.problems: list[str] = []
    self.reachable = True

  def error(self, message: str, where: str) -> None:
    self.errors[message] += 1
    s = self.samples.setdefault(message, [])
    if len(s) < ERROR_SAMPLES:
      s.append(where)


def _record(n: _Node, coll_id: str, item: dict, canonical: str, now: str, level: str, network: bool, client) -> None:
  item_id = str(item.get("id"))
  n.seen.add((coll_id, item_id))
  n.counts["items"] += 1
  try:
    res = validate(item, level, network=network, advice=False, base_href=canonical, client=client)
  except Exception as e:   # a record that cannot even be judged is an invalid record, not a failed harvest
    n.counts["invalid"] += 1
    n.error(f"validation failed ({type(e).__name__}: {str(e)[:120]})", canonical)
    return
  if not res.sdm:
    n.counts["not_sdm"] += 1
    return
  if res.achieved == "invalid":
    n.counts["invalid"] += 1
    for e in res.errors:
      if e.stage != "conformance":
        n.error(f"[{e.schema or e.stage}] {e.pointer or '(document)'}: {e.message}", canonical)
    return
  n.counts[res.achieved] += 1
  if level == "conformant" and res.achieved == "valid":
    for e in res.errors:
      n.error(f"[conformance] {e.rule}: {e.message[:160]}", canonical)
  p = item.get("properties") or {}
  bbox = item.get("bbox")
  n_reviews, rating_mean = review_stats(item)
  n.records.append({
    "node": n.node["id"], "collection": coll_id, "id": item_id, "canonical": canonical, "harvested": now,
    "level": res.achieved, "checksum": hashlib.sha256(canonical_item(item)).hexdigest(),
    **{k: p.get(k) for k in REQUIRED_SDM}, "n_reviews": n_reviews, "rating_mean": rating_mean,
    "bbox": [float(v) for v in bbox] if isinstance(bbox, list) and all(isinstance(v, (int, float)) for v in bbox)
    else None,
    "datetime": p.get("datetime"), "start_datetime": p.get("start_datetime"), "end_datetime": p.get("end_datetime"),
    "deprecated": bool(item.get("properties", {}).get("deprecated", False)), "deprecated_since": None,
    "item": json.dumps(n.keep(item), ensure_ascii=False, sort_keys=True),
  })


def _collection(n: _Node, f: Fetcher, url: str, coll: dict, now: str, level: str, cap: int | None, network: bool,
                client) -> None:
  cid = str(coll.get("id"))
  entry = {"node": n.node["id"], "id": cid, "canonical": url, "harvested": now, "items": 0, "source": None,
           "title": coll.get("title"), "collection": n.keep(coll)}
  n.collections.append(entry)
  before = n.counts["items"]
  item_links = _links(coll, "item")
  index = _index_asset(coll)
  items: list[tuple[dict, str]] = []
  if index is not None:
    try:
      from .assemble import read_item_index
      raw = f.get(urljoin(url, index["href"]))
      by_id = {}
      for l in item_links:
        by_id.setdefault(l["href"].rsplit("/", 1)[-1].removesuffix(".json"), urljoin(url, l["href"]))
      for it in read_item_index(io.BytesIO(raw)):
        selfs = [l["href"] for l in _links(it, "self") if has_scheme(l["href"])]
        where = selfs[0] if selfs else by_id.get(str(it.get("id"))) or urljoin(url, f"items/{it.get('id')}.json")
        items.append((it, where))
      entry["source"] = "index"
    except Exception as e:
      n.problems.append(f"{cid}: item index not read ({type(e).__name__}: {str(e)[:160]}); following item links")
      items, index = [], None
  if index is None:
    entry["source"] = "links"
    todo = item_links if cap is None else item_links[:cap]
    if len(todo) < len(item_links):
      n.partial.add(cid)
      entry["truncated"] = len(item_links) - len(todo)
    for l in todo:
      iu = urljoin(url, l["href"])
      try:
        items.append((f.json(iu), iu))
      except Exception as e:
        n.partial.add(cid)
        n.problems.append(f"{cid}: item not read at {iu} ({type(e).__name__}: {str(e)[:120]})")
  elif cap is not None and len(items) > cap:
    n.partial.add(cid)
    entry["truncated"] = len(items) - cap
    items = items[:cap]
  for it, where in items:
    if isinstance(it, dict) and it.get("type") == "Feature":
      _record(n, cid, it, where, now, level, network, client)
    else:
      n.partial.add(cid)
      n.problems.append(f"{cid}: {where} is not a STAC Item")
  entry["items"] = n.counts["items"] - before


def _walk_static(n: _Node, f: Fetcher, url: str, now: str, level: str, cap: int | None, network: bool, client,
                 depth: int = 0, seen: set[str] | None = None) -> None:
  seen = set() if seen is None else seen
  if url in seen or depth > MAX_DEPTH:
    return
  seen.add(url)
  try:
    doc = f.json(url)
  except Exception as e:
    if depth == 0:
      raise
    n.problems.append(f"not read: {url} ({type(e).__name__}: {str(e)[:120]})")
    n.partial.add("*")
    return
  if not isinstance(doc, dict):
    n.problems.append(f"{url}: not a JSON object")
    return
  if doc.get("type") == "Collection" and (_links(doc, "item") or _index_asset(doc)):
    _collection(n, f, url, doc, now, level, cap, network, client)
  for l in _links(doc, "child"):
    _walk_static(n, f, urljoin(url, l["href"]), now, level, cap, network, client, depth + 1, seen)


def _walk_api(n: _Node, f: Fetcher, url: str, now: str, level: str, cap: int | None, network: bool, client) -> None:
  base = url.rstrip("/")
  f.json(base + "/")   # the landing page: the node is reachable (raises otherwise)
  page, colls = base + "/collections", []
  while page:
    doc = f.json(page)
    colls += [c for c in doc.get("collections") or [] if isinstance(c, dict)]
    nxt = _links(doc, "next")
    page = urljoin(page, nxt[0]["href"]) if nxt else None
  for coll in colls:
    cid = str(coll.get("id"))
    curl = f"{base}/collections/{cid}"
    entry = {"node": n.node["id"], "id": cid, "canonical": curl, "harvested": now, "items": 0, "source": "api",
             "title": coll.get("title"), "collection": n.keep(coll)}
    n.collections.append(entry)
    page, got = f"{curl}/items", 0
    try:
      while page and (cap is None or got < cap):
        fc = f.json(page)
        for it in fc.get("features") or []:
          if cap is not None and got >= cap:
            n.partial.add(cid)
            break
          selfs = [l["href"] for l in _links(it, "self")]
          _record(n, cid, it, selfs[0] if selfs else f"{curl}/items/{it.get('id')}", now, level, network, client)
          got += 1
        nxt = _links(fc, "next")
        page = urljoin(page, nxt[0]["href"]) if nxt else None
      if page:
        n.partial.add(cid)
    except Exception as e:
      n.partial.add(cid)
      n.problems.append(f"{cid}: items not read ({type(e).__name__}: {str(e)[:120]})")
    entry["items"] = got


# ---- the ledger ----

LEDGER_COLUMNS = ["node", "collection", "id", "canonical", "harvested", "level", "checksum", *REQUIRED_SDM,
                  "n_reviews", "rating_mean", "bbox", "datetime", "start_datetime", "end_datetime", "deprecated",
                  "deprecated_since", "item"]


def _schema():
  pa = need("pyarrow", "harvest", "harvest")
  s = {c: pa.string() for c in LEDGER_COLUMNS}
  s["bbox"], s["deprecated"] = pa.list_(pa.float64()), pa.bool_()
  s["n_reviews"], s["rating_mean"] = pa.int32(), pa.float64()
  return pa.schema([(c, s[c]) for c in LEDGER_COLUMNS])


def read_ledger(out_dir: str | Path) -> list[dict[str, Any]]:
  """the rows of `ledger/items.parquet` under `out_dir` (empty when there is none yet)."""
  path = Path(out_dir) / "ledger" / "items.parquet"
  if not path.is_file():
    return []
  return need("pyarrow.parquet", "harvest", "read_ledger").read_table(path).to_pylist()


def _days_between(a: str, b: str) -> float:
  parse = lambda s: dt.datetime.fromisoformat(s.replace("Z", "+00:00"))
  return (parse(b) - parse(a)).total_seconds() / 86400.0


def merge_ledger(previous: Sequence[Mapping[str, Any]], nodes: Sequence[_Node], now: str,
                 retention_days: int = RETENTION_DAYS) -> list[dict[str, Any]]:
  """the new ledger rows from the previous rows and this run.

  A row found again is replaced by its new reading. A previous row not found again is: kept as it was when its node
  could not be reached, or its collection was not read whole (capped or failing), or its node is no longer in the
  registry run; otherwise marked `deprecated` with `deprecated_since` = this run (kept from the first run that
  missed it), and dropped once that is more than `retention_days` ago. A row whose Item is still at the origin but
  no longer valid is dropped: the ledger lists valid Items.
  """
  by_node = {n.node["id"]: n for n in nodes}
  rows = [r for n in nodes for r in n.records]
  fresh = {(r["node"], r["collection"], r["id"]) for r in rows}
  for old in previous:
    key = (old["node"], old["collection"], old["id"])
    if key in fresh:
      continue
    n = by_node.get(old["node"])
    old = dict(old)
    if n is None or not n.reachable or old["collection"] in n.partial or "*" in n.partial:
      rows.append(old)
      continue
    if (old["collection"], old["id"]) in n.seen:   # still there, no longer valid
      continue
    since = old.get("deprecated_since") or now
    if _days_between(since, now) > retention_days:
      continue
    old.update(deprecated=True, deprecated_since=since)
    rows.append(old)
  return sorted(rows, key=lambda r: (r["node"], r["collection"], r["id"]))


def _kept_row(row: dict[str, Any], redact: bool) -> dict[str, Any]:
  """a row kept from an earlier ledger, brought to what this version writes: the review columns filled from its Item
  when the ledger that held it had none, and the contact details left out of its Item when `redact`."""
  text = row.get("item")
  if not isinstance(text, str):
    return row
  if row.get("n_reviews") is None:
    row["n_reviews"], row["rating_mean"] = review_stats(json.loads(text)) if '"sdm:reviews"' in text else (0, None)
  if redact and any(f'"{k}"' in text for k in CONTACT_HOLDERS):
    row["item"] = json.dumps(without_contacts(json.loads(text)), ensure_ascii=False, sort_keys=True)
  return row


def _read_nodes(nodes: Any, client) -> list[dict[str, Any]]:
  if isinstance(nodes, (list, tuple)):
    out = [dict(n) for n in nodes]
  elif is_url(nodes):
    r = client.get(str(nodes))
    r.raise_for_status()
    out = r.json()
  else:
    out = read_json(nodes)
  if not isinstance(out, list):
    raise ValueError("the registry is a JSON array of nodes: [{id, title, url, kind, contact, added}]")
  ids = [n.get("id") for n in out]
  for n in out:
    if not n.get("id") or not is_url(n.get("url")):
      raise ValueError(f"registry entry {n!r}: id and an http(s) url are required")
    if n.get("kind", "static") not in ("static", "api"):
      raise ValueError(f"node {n['id']}: kind is {n.get('kind')!r}, not static or api")
  if len(set(ids)) != len(ids):
    raise ValueError("the registry lists a node id twice")
  return out


def harvest(nodes_json: Any, out_dir: str | Path, state: str | Path | None = None, *,
            max_items_per_collection: int | None = None, level: str = "valid", network: bool = False,
            client=None, now: str | None = None, retention_days: int = RETENTION_DAYS,
            user_agent: str | None = None, redact_contacts: bool = True) -> dict[str, Any]:
  """read every node of a registry and write the ledger under `out_dir/ledger/`.

  Args:
    nodes_json: the registry: a path or URL of `nodes.json`, or the list itself.
    out_dir: where the ledger goes.
    state: the state file of the conditional requests (default `out_dir/state.json`; the cached bodies sit beside
      it in `state-cache/`). Delete it to read everything afresh.
    max_items_per_collection: stop after this many Items of a Collection (to stay polite on a first look). A
      Collection read in part never has its unseen records deprecated.
    level: `valid`, or `conformant` to also probe every asset (many more requests).
    network: let validation fetch STAC core and extension schemas that are not bundled (for nodes on STAC 1.0.0).
    client: an `httpx.Client` to use.
    now: the time of the run as RFC 3339 (default: the clock), for reproducible runs.
    redact_contacts: leave the contact details out of the copies the ledger holds (`without_contacts`): `emails`
      and `phones` of `contacts`, `email` and `phone` of `providers`, in the `item` column and in
      `collections.json`, also for rows and Collections kept from an earlier run. `checksum` stays that of the Item
      at its origin. False keeps the documents as the nodes serve them.

  Returns:
    `{"ledger": Path, "nodes": {id: status}, "items": rows written, "deprecated": n, "requests": {fetched,
    not_modified}}`; the per-node status is what `ledger/nodes-status.json` holds.
  """
  need("pyarrow", "harvest", "harvest")
  pq = need("pyarrow.parquet", "harvest", "harvest")
  pa = need("pyarrow", "harvest", "harvest")
  from . import __version__
  out_dir = Path(out_dir)
  ledger = out_dir / "ledger"
  now = now or dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
  ua = user_agent or f"{USER_AGENT}/{__version__} (harvester)"
  own = None
  if client is None:
    import httpx
    client = own = httpx.Client(follow_redirects=True, timeout=60)
  try:
    registry = _read_nodes(nodes_json, client)
    fetcher = Fetcher(Path(state) if state else out_dir / "state.json", client, ua)
    prev_status = read_json(ledger / "nodes-status.json") if (ledger / "nodes-status.json").is_file() else {}
    results = []
    for node in registry:
      n = _Node(node, redact_contacts)
      try:
        (_walk_api if node.get("kind") == "api" else _walk_static)(
          n, fetcher, node["url"], now, level, max_items_per_collection, network, client)
      except Exception as e:
        n.reachable = False
        n.problems.append(f"node not reachable at {node['url']} ({type(e).__name__}: {str(e)[:160]})")
      results.append(n)
  finally:
    if own is not None:
      own.close()
  previous = read_ledger(out_dir)
  fresh = {id(r) for n in results for r in n.records}
  rows = [r if id(r) in fresh else _kept_row(r, redact_contacts)
          for r in merge_ledger(previous, results, now, retention_days)]
  ledger.mkdir(parents=True, exist_ok=True)
  tmp = ledger / "items.parquet.part"
  pq.write_table(pa.Table.from_pylist(rows, schema=_schema()), tmp, compression="zstd")
  os.replace(tmp, ledger / "items.parquet")

  old_colls = read_json(ledger / "collections.json") if (ledger / "collections.json").is_file() else []
  reached = {n.node["id"] for n in results if n.reachable}
  kept = [c for c in old_colls if c.get("node") not in reached]
  colls = [c for n in results for c in n.collections] + (without_contacts(kept) if redact_contacts else kept)
  write_json(ledger / "collections.json", sorted(colls, key=lambda c: (c["node"], c["id"])))

  status: dict[str, Any] = {}
  for n in results:
    nid = n.node["id"]
    mine = [r for r in rows if r["node"] == nid]
    before = prev_status.get(nid) or {}
    status[nid] = {
      "url": n.node["url"], "kind": n.node.get("kind", "static"), "reachable": n.reachable,
      "last_seen": now if n.reachable else before.get("last_seen"),
      "last_tried": now, "etag": fetcher.etag(n.node["url"]) if n.reachable else before.get("etag"),
      "collections": len(n.collections) if n.reachable else before.get("collections"),
      "items": n.counts["items"],
      "counts": {k: n.counts[k] for k in ("valid", "conformant", "invalid", "not_sdm")},
      "ledger_rows": len(mine), "deprecated": sum(1 for r in mine if r["deprecated_since"]),
      "partial": sorted(n.partial),
      "errors": [{"message": m, "count": c, "examples": n.samples.get(m, [])} for m, c in n.errors.most_common()]
      + [{"message": p, "count": 1, "examples": []} for p in n.problems],
    }
  write_json(ledger / "nodes-status.json", status)
  write_json(ledger / "catalog.json", {
    "type": "Catalog", "stac_version": STAC_VERSION, "id": "sdm-federation", "title": "SDM federation ledger",
    "description": "Catalogs of species distribution models indexed by a stacsdm4py harvest. The records stay at "
                   "their origins; ledger/items.parquet lists the valid ones."
                   + (" The copies held here leave out the email addresses and telephone numbers of contacts and "
                      "providers." if redact_contacts else ""),
    "updated": now,
    "links": [{"rel": "root", "href": "./catalog.json", "type": "application/json"}]
    + [{"rel": "child", "href": node["url"], "type": "application/json", "title": node.get("title") or node["id"]}
       for node in registry]
    + [{"rel": "items", "href": "./items.parquet", "type": PARQUET_T, "title": "Ledger of valid Items"}],
  })
  fetcher.save()
  return {"ledger": ledger, "nodes": status, "items": len(rows),
          "deprecated": sum(1 for r in rows if r["deprecated_since"]),
          "requests": {"fetched": fetcher.stats["fetched"], "not_modified": fetcher.stats["not_modified"]}}
