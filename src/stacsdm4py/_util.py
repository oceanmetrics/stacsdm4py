"""small helpers shared by the modules: optional imports, JSON files, hrefs, hashes, JSON Pointers."""

from __future__ import annotations

import datetime
import hashlib
import importlib
import json
import os
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urljoin, urlparse

STAC_VERSION = "1.1.0"
USER_AGENT = "stacsdm4py"

COG_T      = "image/tiff; application=geotiff; profile=cloud-optimized"
PARQUET_T  = "application/vnd.apache.parquet"
PMTILES_T  = "application/vnd.pmtiles"
JSON_T     = "application/json"
GEOJSON_T  = "application/geo+json"

# structural extensions the assemblers declare (the versions pystac ships schemas for, where it ships any)
EXT = {
  "projection": "https://stac-extensions.github.io/projection/v2.0.0/schema.json",
  "raster":     "https://stac-extensions.github.io/raster/v1.1.0/schema.json",
  "table":      "https://stac-extensions.github.io/table/v1.2.0/schema.json",
  "file":       "https://stac-extensions.github.io/file/v2.1.0/schema.json",
  "version":    "https://stac-extensions.github.io/version/v1.2.0/schema.json",
  "scientific": "https://stac-extensions.github.io/scientific/v1.0.0/schema.json",
  "web_map":    "https://stac-extensions.github.io/web-map-links/v1.3.0/schema.json",
}


class MissingExtra(ImportError):
  """an optional dependency is not installed; the message names the extra that brings it."""


def need(module: str, extra: str, what: str | None = None) -> Any:
  """import `module`, or raise `MissingExtra` naming the pip extra that provides it."""
  try:
    return importlib.import_module(module)
  except ImportError as e:
    raise MissingExtra(
      f"{what or 'this function'} needs the optional dependency {module.split('.')[0]!r}, which is not installed: "
      f"pip install 'stacsdm4py[{extra}]'") from e


def have(module: str) -> bool:
  """true when `module` imports."""
  try:
    importlib.import_module(module)
    return True
  except ImportError:
    return False


# ---- JSON ----

def read_json(path: str | Path) -> Any:
  return json.loads(Path(path).read_text(encoding="utf-8"))


def write_json(path: str | Path, obj: Any) -> Path:
  """write `obj` as indented UTF-8 JSON with a final newline, creating the folder."""
  path = Path(path)
  path.parent.mkdir(parents=True, exist_ok=True)
  path.write_text(json.dumps(obj, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
  return path


def canonical_json(obj: Any) -> bytes:
  """the bytes a document is hashed by: sorted keys, no insignificant whitespace, UTF-8."""
  return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def sha256_hex(data: bytes) -> str:
  return hashlib.sha256(data).hexdigest()


def multihash_sha256(path: str | Path, cache: dict | None = None) -> str:
  """sha256 of a file as a multihash hex string (prefix `1220`), as the file extension asks."""
  key = str(path)
  if cache is not None and key in cache:
    return cache[key]
  h = hashlib.sha256()
  with open(path, "rb") as f:
    while block := f.read(1 << 20):
      h.update(block)
  out = "1220" + h.hexdigest()
  if cache is not None:
    cache[key] = out
  return out


def now_rfc3339() -> str:
  return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def sig(v: float, digits: int = 6) -> float:
  """a float to `digits` significant figures (a float32 pixel prints as 0.0020000000949949026 otherwise)."""
  return float(f"{float(v):.{digits}g}")


# ---- hrefs ----

def is_url(href: Any) -> bool:
  return isinstance(href, str) and urlparse(href).scheme in ("http", "https")


def has_scheme(href: str) -> bool:
  """true for `scheme://...` hrefs (and `file:`), false for plain relative or absolute paths."""
  s = urlparse(href).scheme
  return bool(s) and not (len(s) == 1 and os.sep == "\\")


def resolve_href(href: str, base: str | None) -> str:
  """`href` against the href of the document that holds it: a URL stays a URL, a relative path becomes a URL under a
  URL base or a filesystem path under a path base. With no base the href is returned as is."""
  if has_scheme(href):
    return file_url_to_path(href) if href.startswith("file:") else href
  if base is None:
    return href
  if has_scheme(base) and not base.startswith("file:"):
    return urljoin(base, href)
  base_path = Path(file_url_to_path(base))
  return os.path.normpath(str(base_path.parent / href)) if not os.path.isabs(href) else href


def file_url_to_path(href: str) -> str:
  return unquote(urlparse(href).path) if href.startswith("file:") else href


# ---- JSON Pointer (RFC 6901) ----

def pointer(*tokens: Any, prefix: str = "") -> str:
  return prefix + "".join("/" + str(t).replace("~", "~0").replace("/", "~1") for t in tokens)


def pointer_parent(p: str) -> str:
  return p[: p.rfind("/")] if "/" in p else ""


def bbox_polygon(bbox: list[float]) -> dict:
  """the GeoJSON Polygon of a `[west, south, east, north]` box."""
  w, s, e, n = bbox[:4] if len(bbox) == 4 else (bbox[0], bbox[1], bbox[3], bbox[4])
  return {"type": "Polygon", "coordinates": [[[w, s], [e, s], [e, n], [w, n], [w, s]]]}
