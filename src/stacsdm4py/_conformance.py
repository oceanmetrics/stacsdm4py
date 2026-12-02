"""level `conformant`: are the assets of a document reachable, cloud-optimized, and what their metadata says.

Two engines. `run_rashid` hands a catalog on disk (or at a URL) to Portolan's validator and maps its findings into
this package's `Issue` (rule id, JSON Pointer, fix hint, expected and actual kept). `check_assets` is the smaller
native set for one document: an HTTP range probe or a file on disk, `rio_cogeo.cog_validate` for a COG, the Parquet
footer through pyarrow, the PMTiles header, and `file:size` / `file:checksum`.
"""

from __future__ import annotations

import hashlib
import io
import os
import re
from pathlib import Path
from typing import Any

from ._util import COG_T, PARQUET_T, PMTILES_T, USER_AGENT, have, is_url, pointer, resolve_href

RANGE_TYPES = (COG_T, PARQUET_T, PMTILES_T)
PROBE = 16   # bytes asked for by the range probe


# ---- reading bytes: a file on disk or an HTTP resource read by range requests ----

class _Source:
  """the few reads the checks need from one asset, on disk or over HTTP."""

  def __init__(self, href: str, client=None):
    self.href, self.client, self.remote = href, client, is_url(href)
    self.size: int | None = None
    self.ranged: bool | None = None
    self.status: int | None = None

  def probe(self) -> None:
    """learn whether the asset exists, its size and (remote) whether the host answers a range request with 206."""
    if not self.remote:
      p = Path(self.href)
      if not p.is_file():
        raise FileNotFoundError(self.href)
      self.size, self.ranged = p.stat().st_size, True
      return
    r = self.client.get(self.href, headers={"Range": f"bytes=0-{PROBE - 1}"})
    self.status = r.status_code
    if r.status_code == 206:
      self.ranged = True
      cr = r.headers.get("content-range", "")
      total = cr.rpartition("/")[2]
      self.size = int(total) if total.isdigit() else None
    elif r.status_code == 200:
      self.ranged = False
      cl = r.headers.get("content-length")
      self.size = int(cl) if cl and cl.isdigit() else len(r.content)
    else:
      raise OSError(f"HTTP {r.status_code}")

  def read(self, start: int, length: int) -> bytes:
    if not self.remote:
      with open(self.href, "rb") as f:
        f.seek(start)
        return f.read(length)
    r = self.client.get(self.href, headers={"Range": f"bytes={start}-{start + length - 1}"})
    if r.status_code == 206:
      return r.content
    if r.status_code == 200:
      return r.content[start:start + length]
    raise OSError(f"HTTP {r.status_code}")

  def sha256(self) -> str:
    h = hashlib.sha256()
    if not self.remote:
      with open(self.href, "rb") as f:
        while block := f.read(1 << 20):
          h.update(block)
    else:
      with self.client.stream("GET", self.href) as r:
        if r.status_code != 200:
          raise OSError(f"HTTP {r.status_code}")
        for block in r.iter_bytes():
          h.update(block)
    return h.hexdigest()


def parquet_metadata(src: _Source):
  """the footer of a Parquet file as `pyarrow.parquet.FileMetaData`, read from the last bytes only."""
  import pyarrow.parquet as pq
  if src.size is None or src.size < 12:
    raise ValueError("too small to be a Parquet file")
  tail = src.read(src.size - 8, 8)
  if tail[4:] != b"PAR1":
    raise ValueError("no PAR1 magic at the end of the file")
  n = int.from_bytes(tail[:4], "little")
  if n + 12 > src.size:
    raise ValueError("footer length exceeds the file size")
  footer = src.read(src.size - 8 - n, n)
  # a file made of the magic, no row group bytes, and the real footer: enough for pyarrow to parse the metadata
  return pq.read_metadata(io.BytesIO(b"PAR1" + footer + tail))


# ---- the native set ----

def check_assets(doc: dict, base: str | None, res, client=None, max_checksum_bytes: int = 100 * 1024 * 1024) -> None:
  """append to `res` the conformance errors and advice of every asset of `doc` (an Item or Collection)."""
  from .validate import Issue
  assets = doc.get("assets") if isinstance(doc.get("assets"), dict) else {}
  if not assets:
    res.checks.append("assets: none to check")
    return
  own = None
  if any(is_url(resolve_href(str(a.get("href", "")), base)) for a in assets.values() if isinstance(a, dict)):
    if client is None:
      import httpx
      client = own = httpx.Client(follow_redirects=True, timeout=60, headers={"User-Agent": USER_AGENT})
  err = lambda key, msg, rule, sub="", **kw: res.errors.append(
    Issue(pointer("assets", key) + sub, msg, rule=rule, stage="conformance", **kw))
  note = lambda key, msg, rule, sub="": res.advice.append(
    Issue(pointer("assets", key) + sub, msg, rule=rule, stage="advice"))
  try:
    for key, a in assets.items():
      if not isinstance(a, dict) or not isinstance(a.get("href"), str):
        continue
      href = resolve_href(a["href"], base)
      mtype = a.get("type")
      if not is_url(href) and not os.path.isabs(href):
        err(key, f"href {a['href']!r} is relative and the document has no href to resolve it against (pass "
            "base_href)", "asset-reachable", "/href")
        continue
      src = _Source(href, client)
      try:
        src.probe()
      except Exception as e:
        err(key, f"not reachable at {href} ({type(e).__name__}: {str(e)[:120]})", "asset-reachable", "/href")
        continue
      if src.remote and mtype in RANGE_TYPES and not src.ranged:
        err(key, f"the host answered a range request with {src.status}, not 206 Partial Content: {mtype} is read in "
            "parts", "asset-range", "/href", fix_hint="serve the file from a host that honours the Range header")
      if isinstance(a.get("file:size"), int) and src.size is not None and a["file:size"] != src.size:
        err(key, f"file:size is {a['file:size']}, the file has {src.size} bytes", "asset-size", "/file:size",
            expected=src.size, actual=a["file:size"])
      _layout(key, a, mtype, href, src, res, err, note)
      _checksum(key, a, src, err, note, max_checksum_bytes, res)
  finally:
    if own is not None:
      own.close()
  res.checks.append("assets: native (range probe, layout, size, checksum)")


def _layout(key: str, a: dict, mtype: Any, href: str, src: _Source, res, err, note) -> None:
  if mtype == COG_T:
    if not have("rio_cogeo"):
      res.skipped.append(f"assets/{key}: COG layout not checked (rio-cogeo is not installed: "
                         "pip install 'stacsdm4py[convert]')")
      return
    from rio_cogeo.cogeo import cog_validate
    try:
      from .convert import REMOTE_CONFIG
      ok, errors, warnings = cog_validate(href, quiet=True, config=REMOTE_CONFIG if src.remote else None)
    except Exception as e:
      err(key, f"not readable as a GeoTIFF ({type(e).__name__}: {str(e)[:120]})", "asset-cog")
      return
    for m in errors:
      err(key, f"not a valid cloud-optimized GeoTIFF: {m}", "asset-cog")
    for m in warnings:
      note(key, f"COG: {m}", "asset-cog")
  elif mtype == PARQUET_T:
    if not have("pyarrow"):
      res.skipped.append(f"assets/{key}: Parquet footer not checked (pyarrow is not installed: "
                         "pip install 'stacsdm4py[convert]')")
      return
    try:
      md = parquet_metadata(src)
    except Exception as e:
      err(key, f"not readable as Parquet ({type(e).__name__}: {str(e)[:120]})", "asset-parquet")
      return
    names = set(md.schema.to_arrow_schema().names)
    geo = (md.metadata or {}).get(b"geo")
    sk = a.get("sdm:spatial_key")
    if isinstance(sk, dict) and isinstance(sk.get("column"), str):
      if sk["column"] not in names:
        err(key, f"sdm:spatial_key.column {sk['column']!r} is not a column of the file ({', '.join(sorted(names))})",
            "asset-spatial-key", "/sdm:spatial_key/column")
      if geo is not None:
        err(key, "a keyed table has no geometry column, and the file carries GeoParquet metadata",
            "asset-spatial-key", "/sdm:spatial_key")
    pg = a.get("table:primary_geometry")
    if isinstance(pg, str):
      if geo is None:
        err(key, "table:primary_geometry is given, and the file has no GeoParquet metadata", "asset-geoparquet",
            "/table:primary_geometry")
      elif pg not in names:
        err(key, f"table:primary_geometry {pg!r} is not a column of the file", "asset-geoparquet",
            "/table:primary_geometry")
    for i, c in enumerate(a.get("table:columns") if isinstance(a.get("table:columns"), list) else []):
      if isinstance(c, dict) and isinstance(c.get("name"), str) and c["name"] not in names:
        err(key, f"table:columns names {c['name']!r}, which is not a column of the file", "asset-columns",
            f"/table:columns/{i}/name")
    if md.num_row_groups == 0:
      note(key, "the Parquet file has no row group", "asset-parquet")
  elif mtype == PMTILES_T:
    head = src.read(0, 8)
    if head[:7] != b"PMTiles" or head[7:8] != b"\x03":
      err(key, "no PMTiles v3 header", "asset-pmtiles")


def _checksum(key: str, a: dict, src: _Source, err, note, max_bytes: int, res) -> None:
  declared = a.get("file:checksum")
  if declared is None:
    if set(a.get("roles") or []) & {"data", "uncertainty"}:
      note(key, "no file:checksum: the bytes cannot be verified", "asset-checksum")
    return
  if not isinstance(declared, str) or not declared.lower().startswith("1220") or len(declared) != 68:
    note(key, "file:checksum is not a sha2-256 multihash (prefix 1220): not verified", "asset-checksum")
    return
  if src.remote and (src.size is None or src.size > max_bytes):
    res.skipped.append(f"assets/{key}: checksum not verified ({src.size} bytes is over the {max_bytes} byte limit "
                       "for a download)")
    return
  try:
    actual = "1220" + src.sha256()
  except Exception as e:
    err(key, f"could not be read for its checksum ({type(e).__name__}: {str(e)[:120]})", "asset-reachable", "/href")
    return
  if actual != declared.lower():
    err(key, "file:checksum does not match the bytes", "asset-checksum", "/file:checksum", expected=actual,
        actual=declared)


# ---- rashid ----

RASHID_MIN = (0, 5, 1)


def rashid_version() -> str | None:
  """the installed version of rashid-core, None when it is not installed."""
  import importlib.metadata
  try:
    return importlib.metadata.version("rashid-core")
  except importlib.metadata.PackageNotFoundError:
    return None


def rashid_too_old(version: str | None = None) -> str | None:
  """a sentence saying the installed rashid-core is older than this package supports, None when it is recent enough
  (or not installed)."""
  version = rashid_version() if version is None else version
  if version is None:
    return None
  nums = tuple(int(x) for x in re.findall(r"\d+", version)[:3])
  if nums >= RASHID_MIN:
    return None
  need_ = ".".join(map(str, RASHID_MIN))
  return (f"rashid-core {version} is installed, and stacsdm4py works with {need_} or later (its options and rule ids "
          f"changed): pip install -U 'stacsdm4py[rashid]' (Python >= 3.11)")


def run_rashid(root: str | Path, res, live: bool | None = None, disabled: frozenset[str] | None = None) -> None:
  """validate the catalog at `root` (a folder, or the https URL it is published under) with Portolan's `rashid`
  (rashid-core >= 0.5.1), data and hosting passes only, and append its findings to `res` by the tool's own
  severity: `error` as conformance errors, `warning` and `info` as advice, each with its rule id, document, JSON
  Pointer and fix hint. The metadata rules of the Portolan profile, its structural and extension passes and its
  documentation-style data rules (`validate.RASHID_DISABLED`) are off: this package judges STAC and stac-sdm itself.

  Raises:
    MissingExtra: rashid-core is not installed.
    RuntimeError: the installed rashid-core is older than 0.5.1.
  """
  from ._util import need
  from .validate import RASHID_DISABLED, Issue
  rc = need("rashid_core", "rashid", "level 'conformant' with engine 'rashid'")
  version = rashid_version() or "?"
  old = rashid_too_old(version if version != "?" else None)
  if old:
    raise RuntimeError(old)
  # rules=(): rashid documents an empty sequence as "skip the metadata rules" (None would select them)
  opts = rc.ValidationOptions(config=rc.RulesConfig(disabled=frozenset(disabled or RASHID_DISABLED)), rules=(),
                              structural=False, extensions=False, schema=False, data=True, live=live)
  report = rc.validate(str(root), options=opts)
  for f in report.findings:
    severity = str(getattr(f.severity, "value", f.severity)).lower()
    issue = Issue(f.json_pointer or "", f.message, rule=f.rule_id,
                  stage="conformance" if severity == "error" else "advice", path=f.path or None,
                  fix_hint=f.fix_hint or None, expected=f.expected, actual=f.actual)
    (res.errors if severity == "error" else res.advice).append(issue)
  res.checks.append(f"assets: rashid-core {version} (data{' and live' if live or is_url(str(root)) else ''} passes)")
