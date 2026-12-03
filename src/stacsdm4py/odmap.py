"""ODMAP protocols (Zurell et al. 2020, https://doi.org/10.1111/ecog.04960) next to STAC metadata: read a protocol
file, say how complete it is, and draft one from the `sdm:` fields of an Item.

Everything here is driven by the specification's own crosswalk, `docs/odmap-crosswalk.csv` (vendored), which maps the
84 ODMAP elements to `sdm:` fields, to STAC core and other extensions, and to RMMS. The ODMAP dictionary itself is
not part of this package: a protocol is read at run time from the user's file.
"""

from __future__ import annotations

import csv
import json
import re
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any, Mapping

from . import _spec
from .validate import Issue

OBJECTIVES = {
  "inference": "Inference and explanation",
  "mapping": "Mapping and interpolation",
  "transfer": "Forecast and transfer",
}


@lru_cache(maxsize=1)
def crosswalk() -> tuple[dict[str, Any], ...]:
  """the crosswalk rows: `section`, `subsection`, `element`, `element_id`, `optional` (bool), `match` (direct,
  partial, none), `sdm`, `stac`, `rmms`, `note`."""
  with open(_spec.crosswalk_path(), newline="", encoding="utf-8") as f:
    rows = [dict(r) for r in csv.DictReader(f)]
  for r in rows:
    r["optional"] = str(r["optional"]).strip().lower() == "true"
  return tuple(rows)


def _norm(s: Any) -> str:
  return re.sub(r"\s+", " ", str(s or "")).strip().lower()


def objective_key(objective: str | None) -> str | None:
  """`inference`, `mapping` or `transfer` for an ODMAP objective given by key or by its full name; None for None."""
  if objective is None or not str(objective).strip():
    return None
  k = _norm(objective)
  for key, name in OBJECTIVES.items():
    if k == key or k == _norm(name) or k.startswith(key):
      return key
  if k.startswith("forecast"):
    return "transfer"
  raise ValueError(f"objective {objective!r}: use one of {', '.join(OBJECTIVES)} ({'; '.join(OBJECTIVES.values())})")


def applies(row: Mapping[str, Any], objective: str | None) -> bool:
  """whether an element is asked for under an objective. Two rules of the protocol are applied: the Prediction
  section is not part of an inference study, and transfer data are described only for a forecast or transfer. The
  crosswalk carries no finer per-objective applicability, so every other element counts under every objective."""
  key = objective_key(objective)
  if key == "inference" and row["section"] == "Prediction":
    return False
  if key in ("inference", "mapping") and row["subsection"] == "Transfer data":
    return False
  return True


# ---- read ----

def odmap_read(path: str | Path) -> list[dict[str, Any]]:
  """an ODMAP protocol CSV as rows joined to the crosswalk.

  The file is what the ODMAP application exports: columns `section`, `subsection`, `element`, `Value` (a file with
  an `element_id` column is read by it). Each returned row has `section`, `subsection`, `element`, `element_id`,
  `optional`, `match`, `sdm`, `stac` and `value` (None when empty). A row of the file that is not an ODMAP element of
  the crosswalk is kept with `element_id` None.
  """
  with open(path, newline="", encoding="utf-8-sig") as f:
    reader = csv.DictReader(f)
    cols = {_norm(c): c for c in reader.fieldnames or []}
    if "value" not in cols or not ({"element_id"} <= set(cols) or {"section", "subsection", "element"} <= set(cols)):
      raise ValueError(f"{path}: not an ODMAP protocol CSV (columns section, subsection, element, Value; found "
                       f"{', '.join(reader.fieldnames or [])})")
    raw = list(reader)
  by_id = {r["element_id"]: r for r in crosswalk()}
  by_name = {(_norm(r["section"]), _norm(r["subsection"]), _norm(r["element"])): r for r in crosswalk()}
  out = []
  for r in raw:
    get = lambda k: r.get(cols[k]) if k in cols else None
    cw = by_id.get((get("element_id") or "").strip()) or by_name.get(
      (_norm(get("section")), _norm(get("subsection")), _norm(get("element"))))
    value = (get("value") or "").strip()
    value = None if value in ("", "NA", "NULL") else value
    base = cw or {"section": get("section"), "subsection": get("subsection"), "element": get("element"),
                  "element_id": None, "optional": None, "match": None, "sdm": "", "stac": ""}
    out.append({k: base.get(k) for k in ("section", "subsection", "element", "element_id", "optional", "match",
                                         "sdm", "stac")} | {"value": value})
  return out


def odmap_write(rows: list[Mapping[str, Any]], path: str | Path) -> Path:
  """write rows as a CSV the ODMAP application imports: `section`, `subsection`, `element`, `Value`."""
  path = Path(path)
  path.parent.mkdir(parents=True, exist_ok=True)
  with open(path, "w", newline="", encoding="utf-8") as f:
    w = csv.writer(f)
    w.writerow(["section", "subsection", "element", "Value"])
    for r in rows:
      w.writerow([r["section"], r["subsection"], r["element"], r.get("value") or ""])
  return path


# ---- check ----

@dataclass
class OdmapCheck:
  """completeness of a protocol: of the `required` elements (not optional, and asked for under the objective),
  `filled` have a value; `missing` lists the others and `advice` says so, one issue per missing element."""
  objective: str | None
  required: int
  filled: int
  missing: list[dict[str, Any]] = field(default_factory=list)
  optional_filled: int = 0
  unknown: list[dict[str, Any]] = field(default_factory=list)
  advice: list[Issue] = field(default_factory=list)

  @property
  def complete(self) -> bool:
    return not self.missing

  @property
  def completeness(self) -> float:
    return self.filled / self.required if self.required else 1.0

  def summary(self) -> str:
    head = (f"ODMAP{' (' + OBJECTIVES[self.objective] + ')' if self.objective else ''}: {self.filled} of "
            f"{self.required} required elements filled ({100 * self.completeness:.0f}%), {self.optional_filled} "
            "optional")
    return "\n".join([head] + [f"  advice  {a}" for a in self.advice])


def odmap_check(odmap: Any, objective: str | None = None) -> OdmapCheck:
  """how complete an ODMAP protocol is, as advice (never an error).

  Args:
    odmap: a protocol CSV path, or the rows of `odmap_read`.
    objective: `inference`, `mapping` or `transfer` (or the full ODMAP name). By default the protocol's own "Model
      objective" answer is used when it names one.
  """
  rows = odmap if isinstance(odmap, list) else odmap_read(odmap)
  values = {r["element_id"]: r["value"] for r in rows if r.get("element_id")}
  if objective is None:
    try:
      objective = objective_key(values.get("o_objective_1"))
    except ValueError:
      objective = None
  key = objective_key(objective)
  res = OdmapCheck(objective=key, required=0, filled=0, unknown=[r for r in rows if not r.get("element_id")])
  for cw in crosswalk():
    has = bool(values.get(cw["element_id"]))
    if cw["optional"] or not applies(cw, key):
      res.optional_filled += int(has and cw["optional"])
      continue
    res.required += 1
    if has:
      res.filled += 1
      continue
    res.missing.append(dict(cw))
    where = f"{cw['section']} / {cw['subsection']}" + ("" if cw["element"] == cw["subsection"] else f" / {cw['element']}")
    fields = "; ".join(x for x in (cw["sdm"], cw["stac"]) if x)
    hint = f"the STAC metadata can supply it ({fields})" if cw["match"] == "direct" and fields else None
    res.advice.append(Issue(cw["element_id"], f"{where} is empty", rule="odmap-completeness", stage="advice",
                            fix_hint=hint))
  for r in res.unknown:
    res.advice.append(Issue("", f"'{r['section']} / {r['subsection']} / {r['element']}' is not an ODMAP element of "
                            "the crosswalk", rule="odmap-unknown-element", stage="advice"))
  return res


# ---- draft ----

def _text(v: Any) -> str:
  if isinstance(v, bool):
    return "true" if v else "false"
  if isinstance(v, (int, float, str)):
    return str(v)
  if isinstance(v, Mapping) and "scientific_name" in v:
    return v["scientific_name"] + (f" ({v['common_name']})" if v.get("common_name") else "")
  if isinstance(v, Mapping) and isinstance(v.get("reviewer"), Mapping):   # a review
    who = v["reviewer"]
    by = ", ".join(str(who[k]) for k in ("name", "affiliation") if who.get(k))
    by = f"{by} ({who['id']})" if by and who.get("id") else by or str(who.get("id") or "a reviewer")
    head = ", ".join(x for x in ((f"{v['rating']}/5" if "rating" in v else "reviewed") + f" by {by}",
                                 str(v["date"]) if v.get("date") else None,
                                 f"version {v['version']}" if v.get("version") else None) if x)
    return head + (f": {v['comment']}" if v.get("comment") else "")
  if isinstance(v, Mapping) and isinstance(v.get("roles"), list):         # an area
    where = [f"{v['gazetteer']}: {_text(v['ids'])}" if v.get("gazetteer") and v.get("ids") else None,
             f"asset {v['asset']}" if v.get("asset") else None, v.get("href")]
    detail = "; ".join(str(x) for x in [f"scheme {v['scheme']}" if v.get("scheme") and v.get("title") else None,
                                        *where, v.get("description"), v.get("citation")] if x)
    return (v.get("title") or v.get("scheme") or "area") + f" [{', '.join(map(str, v['roles']))}]" \
      + (f" ({detail})" if detail else "")
  if isinstance(v, Mapping) and "name" in v and "value" in v:   # an evaluation metric
    extra = ", ".join(f"{k} {v[k]}" for k in ("partition", "threshold") if k in v)
    return f"{v['name']} = {v['value']}" + (f" ({extra})" if extra else "")
  if isinstance(v, Mapping) and "value" in v:                   # an importance
    return f"{v['value']}" + (f" ({v['metric']})" if v.get("metric") else "")
  if isinstance(v, (list, tuple)):
    own_line = any(isinstance(x, Mapping) and ("reviewer" in x or "roles" in x) for x in v)   # they hold commas
    return (" | " if own_line else ", ").join(_text(x) for x in v if x is not None)
  return json.dumps(v, ensure_ascii=False)


def _walk(value: Any, path: str) -> list[Any]:
  """the values at a dotted path, where `[]` steps into each element of a list (`metrics[].partition`)."""
  nodes = [value]
  for step in [s for s in path.split(".") if s]:
    each = step.endswith("[]")
    key = step[:-2] if each else step
    nxt = []
    for n in nodes:
      if isinstance(n, str) and key == "name":          # a predictor given as a plain name
        nxt.append(n)
        continue
      if not isinstance(n, Mapping) or key not in n:
        continue
      v = n[key]
      nxt.extend(v if each and isinstance(v, list) else [v])
    nodes = nxt
  return [n for n in nodes if n not in (None, "", [], {})]


def _sdm_term(term: str, props: Mapping[str, Any], assets: Mapping[str, Any]) -> list[str]:
  """the text an `sdm` cell of the crosswalk yields for a document: `sdm:taxon.authorities`, `sdm:predictors[].name,
  .title`, `sdm:evaluation.metrics[] with partition train`, `sdm:areas with role background`, `sdm:reviews`,
  `sdm:diagnostic response_curve with sdm:predictor`."""
  m = re.match(r"^(sdm:[a-z_0-9]+)((?:\[\])?(?:\.[a-z_]+(?:\[\])?)*)(.*)$", term.strip())
  if not m:
    return []
  key, path, rest = m.group(1), m.group(2), m.group(3).strip()
  out = []
  if key in props:
    paths = [path] + ["[]" * path.startswith("[]") + s.strip() for s in re.findall(r",\s*(\.[a-z_]+)", rest)]
    part = re.search(r"with partition ([a-z_ ]+?)(?: or ([a-z_]+))?$", rest)
    wanted = {p for p in (part.groups() if part else ()) if p}
    role = re.search(r"with role ([a-z_]+)$", rest)
    for p in paths:
      vals = _walk({key: props[key]}, key + p)
      if wanted:
        vals = [v for v in vals if isinstance(v, Mapping) and v.get("partition") in wanted]
      if role:   # the entries of the array (sdm:areas) that have the role
        vals = [v for l in vals for v in (l if isinstance(l, list) else [l])
                if isinstance(v, Mapping) and role.group(1) in (v.get("roles") or [])]
      if vals:
        out.append(f"{key}{p}: {_text(vals)}")
  # asset-level fields: the assets that carry the field (with the value the cell names, when it names one)
  kind = re.match(r"^`?([a-z_]+)`?(?:, ([a-z_]+))?", rest)
  kinds = {k for k in (kind.groups() if kind and not rest.startswith(("with", "or")) else ()) if k}
  for akey, a in assets.items():
    if isinstance(a, Mapping) and key in a and (not kinds or a[key] in kinds) and key not in props:
      label = _text(a[key]) + (f" [{a['sdm:predictor']}]" if "sdm:predictor" in a and key == "sdm:diagnostic" else "")
      out.append(f"{key} {label}: {a.get('href', akey)}")
  return out


def _stac_term(term: str, doc: Mapping[str, Any], props: Mapping[str, Any], assets: Mapping[str, Any]) -> list[str]:
  """the text a `stac` cell term yields: a core field, a field of another extension, the assets of a role, a link."""
  t = term.strip()
  m = re.match(r"^assets? with roles? (.+)$", t)
  if m:
    roles = [r.strip(" `") for r in re.split(r",|\bor\b", m.group(1)) if r.strip(" `")]
    return [f"{r}: {a.get('href', k)}" for r in roles for k, a in assets.items()
            if isinstance(a, Mapping) and r in (a.get("roles") or [])]
  m = re.match(r"^link rel=([a-z\-]+)$", t)
  if m:
    return [f"{m.group(1)}: {l['href']}" for l in doc.get("links") or []
            if isinstance(l, Mapping) and l.get("rel") == m.group(1) and l.get("href")]
  m = re.match(r"^([a-z0-9]+):\* fields$", t)
  if m:
    return [f"{k}: {_text(v)}" for k, v in props.items() if k.startswith(m.group(1) + ":")]
  if t.startswith("Collection "):
    return [f"{p}: {_text(v)}" for p in [t[len("Collection "):]] for v in _walk(doc, p)] \
      if doc.get("type") == "Collection" else []
  m = re.match(r"^([A-Za-z_:0-9\[\]\.]+)", t)
  if not m:
    return []
  path = m.group(1)
  for src in (props, doc):
    vals = _walk(src, path)
    if vals:
      return [f"{path}: {_text(vals)}"]
  for akey, a in assets.items():   # a field carried by an asset (raster:bands[].unit, table:row_count)
    vals = _walk(a, path) if isinstance(a, Mapping) else []
    if vals:
      return [f"{path} ({akey}): {_text(vals)}"]
  return []


def odmap_draft(item: Any, objective: str | None = None) -> list[dict[str, Any]]:
  """a draft ODMAP protocol prefilled from a STAC Item or Collection through the crosswalk.

  Returns one row per ODMAP element asked for under `objective` (all of them by default), in protocol order, with
  `value` holding what the document's `sdm:` fields, core fields, other extensions, assets and links say about the
  element (None where they say nothing), and `source` the crosswalk's `match` (`direct`, `partial`). Where one
  field answers a `direct` element the value is the field's value (`gam`); otherwise each part is labelled with the
  field it comes from (`sdm:source_authority: ...; sci:citation: ...`). A prefilled
  value is a starting point for the author, not the finished answer: `partial` elements carry only part of what
  ODMAP asks. Write the result with `odmap_write`.
  """
  doc = item.to_dict(transform_hrefs=False) if hasattr(item, "to_dict") else dict(item)
  props = doc.get("properties") if doc.get("type") == "Feature" else doc
  props = props if isinstance(props, Mapping) else {}
  assets = doc.get("assets") if isinstance(doc.get("assets"), Mapping) else {}
  key = objective_key(objective)
  out = []
  for cw in crosswalk():
    if not applies(cw, key):
      continue
    parts: list[str] = []
    if cw["match"] != "none" or cw["stac"]:
      for term in [t for t in cw["sdm"].split(";") if t.strip()]:
        parts += _sdm_term(term, props, assets)
      for term in [t for t in cw["stac"].split(";") if t.strip()]:
        parts += _stac_term(term, doc, props, assets)
    if cw["element_id"] == "o_objective_1" and key:
      parts = [OBJECTIVES[key]]
    seen: list[str] = []
    for p in parts:
      if p not in seen:
        seen.append(p)
    if len(seen) == 1 and cw["match"] == "direct" and ": " in seen[0]:
      seen = [seen[0].split(": ", 1)[1]]   # one field answers the element: its value, without the field name
    out.append({**cw, "value": "; ".join(seen) or None, "source": cw["match"] if seen else None})
  return out
