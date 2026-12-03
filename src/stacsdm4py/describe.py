"""build the `sdm:` block of an Item or Collection from plain arguments, or from the record a modeling tool leaves
behind: an RMMS metadata object, an ENMeval results table, an ODMAP protocol file.

Every builder returns a plain dict of `sdm:` keys and checks it against the bundled schema, so a wrong value fails
here, with the field named, and not later in a catalog.
"""

from __future__ import annotations

import csv
import datetime as dt
import operator
import re
from pathlib import Path
from typing import Any, Mapping, Sequence

from . import _spec
from ._util import pointer, read_json
from .validate import NO_CONTACT

REQUIRED = ("response_type", "method", "source_authority", "temporal_interval")

# sdm:method seed values (README "Methods") and the spellings tools use for them
METHODS = {
  "maxent": "maxent", "maxnet": "maxent", "maximum entropy": "maxent",
  "gam": "gam", "generalized additive model": "gam", "generalised additive model": "gam", "mgcv": "gam",
  "glm": "glm", "generalized linear model": "glm", "brt": "brt", "gbm": "brt", "boosted regression trees": "brt",
  "random forest": "random_forest", "rf": "random_forest", "randomforest": "random_forest",
  "bioclim": "env_envelope", "envelope": "env_envelope", "occupancy": "occupancy_model",
  "density surface model": "density_surface_model", "dsm": "density_surface_model", "ensemble": "ensemble",
}


class DescribeError(ValueError):
  """the arguments do not make a valid `sdm:` block; `issues` lists (JSON Pointer, message)."""

  def __init__(self, issues: list[tuple[str, str]]):
    self.issues = issues
    super().__init__("; ".join(f"{p}: {m}" for p, m in issues))


def _fields_validator(version: str, required: bool):
  import jsonschema
  key = f"sdm-{version}"
  if key not in _spec.SCHEMAS:
    raise ValueError(f"version {version!r}: this package bundles stac-sdm 1.0.0 and 1.1.0")
  root = _spec.schema(key)
  sub: dict[str, Any] = {"$ref": "#/definitions/fields"}
  if required:
    sub = {"allOf": [{"required": [f"sdm:{k}" for k in REQUIRED]}, sub]}
  return jsonschema.Draft7Validator(root).evolve(schema=sub), key


def check_block(block: Mapping[str, Any], version: str = "1.1.0", required: bool = True) -> dict[str, Any]:
  """check a dict of `sdm:` fields against the `fields` definition of the bundled schema (with the four required
  fields when `required`); returns it, or raises `DescribeError` with a JSON Pointer per problem."""
  from .validate import _issues_of, _leaves
  v, key = _fields_validator(version, required)
  issues = []
  for e in v.iter_errors(dict(block)):
    for leaf in _leaves(e):
      for i in _issues_of(leaf, v, key, "schema"):
        hint = ""
        if i.pointer == "/sdm:temporal_interval" and i.rule == "enum":
          hint = " (the specification has no finer interval than monthly: weekly and daily surfaces cannot be declared)"
        issues.append((i.pointer, i.message + hint))
  if issues:
    raise DescribeError(sorted(set(issues)))
  return dict(block)


def _clean(d: Mapping[str, Any]) -> dict[str, Any]:
  return {k: v for k, v in d.items() if v is not None}


# ---- the objects ----

def taxon(scientific_name: str, common_name: str | None = None, *, worms: int | str | None = None,
          gbif: int | str | None = None, itis: int | str | None = None, iucn: int | str | None = None,
          botw: int | str | None = None, group: str | None = None, redlist_code: str | None = None) -> dict[str, Any]:
  """a Taxon Object. The authority arguments are the native identifiers (e.g. `worms=137116`)."""
  auth = _clean({"worms": worms, "gbif": gbif, "itis": itis, "iucn": iucn, "botw": botw})
  return _clean({"scientific_name": scientific_name, "common_name": common_name, "authorities": auth or None,
                 "group": group, "redlist_code": redlist_code})


def predictor(name: str, *, title: str | None = None, description: str | None = None, unit: str | None = None,
              temporal: str | None = None, depth: float | str | None = None, importance: float | None = None,
              importance_metric: str | None = None, asset: str | None = None, href: str | None = None,
              variable: str | None = None) -> dict[str, Any]:
  """a Predictor Object. `importance` is the value; `importance_metric` what it measures (permutation, ...)."""
  if importance is None and importance_metric is not None:
    raise ValueError("importance_metric without importance")
  imp = _clean({"value": importance, "metric": importance_metric}) if importance is not None else None
  return _clean({"name": name, "title": title, "description": description, "unit": unit, "temporal": temporal,
                 "depth": depth, "importance": imp, "asset": asset, "href": href, "variable": variable})


def metric(name: str, value: float, partition: str | None = None, threshold: float | None = None) -> dict[str, Any]:
  """a Metric Object of `sdm:evaluation.metrics`. Names are lower-case by recommendation (auc, tss, boyce, ...)."""
  return _clean({"name": name, "value": value, "partition": partition, "threshold": threshold})


def evaluation(metrics: Sequence[Mapping[str, Any]] | None = None, notes: str | None = None) -> dict[str, Any]:
  """an Evaluation Object: `metrics`, `notes`, or both."""
  out = _clean({"metrics": [dict(m) for m in metrics] if metrics else None, "notes": notes})
  if not out:
    raise ValueError("an Evaluation Object holds metrics, notes, or both")
  return out


def aggregation(method: str, of: str | None = None, level: str | None = None, group: str | None = None,
                n_taxa: int | None = None) -> dict[str, Any]:
  """an Aggregation Object: how a multi-taxon value was formed from per-taxon surfaces."""
  return _clean({"method": method, "of": of, "level": level, "group": group, "n_taxa": n_taxa})


def spatial_key(column: str, scheme: str | None = None, resolution: int | None = None,
                href: str | None = None) -> dict[str, Any]:
  """a Spatial Key Object: the identifier column of a table with no geometry column."""
  return _clean({"column": column, "scheme": scheme, "resolution": resolution, "href": href})


# ---- areas and expert reviews ----

AREA_ROLES = ("background", "mask")   # the recommended values of an area's `roles` (an open vocabulary)
AREA_KEYS = ("roles", "title", "description", "scheme", "gazetteer", "ids", "asset", "href", "citation")
REVIEWER_KEYS = ("name", "id", "affiliation")
REVIEW_KEYS = ("reviewer", "date", "rating", "comment", "version")
REVIEWER_ID_RE = re.compile(r"^https?://[^@\s]+$")
ORCID_RE = re.compile(r"^\d{4}-\d{4}-\d{4}-\d{3}[\dX]$")
REVIEW_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}(T.+)?$")


def _text_arg(what: str, value: Any, empty: bool = False) -> None:
  if value is not None and (not isinstance(value, str) or not (value.strip() or empty)):
    raise ValueError(f"{what}: {'text' if empty else 'non-empty text'}, not {value!r}")


def area(roles: str | Sequence[str], *, title: str | None = None, description: str | None = None,
         scheme: str | None = None, gazetteer: str | None = None, ids: Sequence[str | int] | str | int | None = None,
         asset: str | None = None, href: str | None = None, citation: str | None = None) -> dict[str, Any]:
  """an Area Object of `sdm:areas`: an area that limited the model.

  Args:
    roles: what the area was used for, one role or several: `background` (background or pseudo-absence points were
      drawn inside it) and `mask` (the predicted surface is kept only inside it) are the recommended values of an
      open vocabulary.
    title: name of the area or of the set of areas.
    description: how the area was chosen or made (a buffer distance, the regions that hold a record).
    scheme: the set of areas it comes from (`marine_realms`, `fao_areas`, `iucn_range`, `eez`, `buffer`, ...).
    gazetteer: URL of the gazetteer in which `ids` resolve to geometries.
    ids: identifiers of the areas within the gazetteer: text or whole numbers, one or several.
    asset: key of an asset of the same Item or Collection, with role `area`, that holds the geometry.
    href: URL of the geometry, or of the dataset it was taken from.
    citation: reference for the set of areas, with its DOI where there is one.

  Give the geometry in a form a client can fetch: `gazetteer` with `ids` (preferred), else `asset` or `href`;
  `validate()` advises when an area has none of them.

  Raises:
    ValueError: no role, a role or an identifier of another type, an empty text.
  """
  roles = [roles] if isinstance(roles, str) else list(roles) if isinstance(roles, (list, tuple)) else None
  if not roles or not all(isinstance(r, str) and r.strip() for r in roles):
    raise ValueError(f"area: roles is one or several non-empty names of what the area was used for (recommended: "
                     f"{', '.join(AREA_ROLES)})")
  if len(set(roles)) != len(roles):
    raise ValueError(f"area: a role is listed twice ({', '.join(roles)})")
  if ids is not None:
    ids = [i if isinstance(i, str) else _whole(i) for i in (ids if isinstance(ids, (list, tuple)) else [ids])]
    if not ids or any(i is None for i in ids):
      raise ValueError("area: ids is one or several identifiers of the gazetteer, each text or a whole number")
  for k, v in (("title", title), ("scheme", scheme), ("gazetteer", gazetteer), ("asset", asset), ("href", href),
               ("citation", citation)):
    _text_arg(f"area {k}", v)
  _text_arg("area description", description, empty=True)
  return _clean({"roles": roles, "title": title, "description": description, "scheme": scheme, "gazetteer": gazetteer,
                 "ids": ids, "asset": asset, "href": href, "citation": citation})


def reviewer(name: str | None = None, *, id: str | None = None, affiliation: str | None = None) -> dict[str, Any]:
  """a Reviewer Object of a review: `name`, `id`, `affiliation`, at least one of them.

  Args:
    name: the name as the reviewer wants it shown.
    id: a persistent identifier of the reviewer as an http(s) URL: an ORCID iD, an OceanExpert profile, or a URL the
      publisher issues (which alone records a reviewer who does not want to be named).
    affiliation: the organisation of the reviewer.

  Raises:
    ValueError: none of the three; an `@` in any of them or an `id` that is not an http(s) URL (the record is public:
      no contact details).
  """
  if name is None and id is None and affiliation is None:
    raise ValueError("reviewer: give name, id or affiliation")
  for k, v in (("name", name), ("affiliation", affiliation)):
    _text_arg(f"reviewer {k}", v)
    if v is not None and "@" in v:
      raise ValueError(f"reviewer {k} holds an @: {NO_CONTACT}")
  if id is not None:
    if isinstance(id, str) and ORCID_RE.match(id.strip()):
      raise ValueError(f"reviewer id: write the ORCID iD as a URL, https://orcid.org/{id.strip()}")
    if not isinstance(id, str) or "@" in id:
      raise ValueError(f"reviewer id {'holds an @' if isinstance(id, str) else 'is not text'}: {NO_CONTACT}")
    if not REVIEWER_ID_RE.match(id):
      raise ValueError(f"reviewer id is not an http(s) URL: {NO_CONTACT}")
  return _clean({"name": name, "id": id, "affiliation": affiliation})


def _whole(v: Any) -> int | None:
  """a whole number as an int (4, 4.0, a numpy integer), None for anything else (4.5, True, "4")."""
  if isinstance(v, bool):
    return None
  try:
    return operator.index(v)
  except TypeError:
    return int(v) if isinstance(v, float) and v.is_integer() else None


def _reviewer_of(value: Any) -> dict[str, Any]:
  """the Reviewer Object of a `reviewer` argument: an object, or text read as the `id` when it is an http(s) URL and
  as the `name` otherwise."""
  if isinstance(value, str):
    return reviewer(id=value) if re.match(r"^https?://", value) else reviewer(value)
  if not isinstance(value, Mapping):
    raise ValueError("review: reviewer is a Reviewer Object (reviewer(name, id=, affiliation=)), a name or an id URL")
  unknown = [k for k in value if k not in REVIEWER_KEYS]
  if unknown:
    raise ValueError(f"reviewer: unknown key {', '.join(map(str, unknown))} (a Reviewer Object holds "
                     f"{', '.join(REVIEWER_KEYS)}); {NO_CONTACT}")
  return reviewer(value.get("name"), id=value.get("id"), affiliation=value.get("affiliation"))


def _review_day(value: Any) -> str:
  """the day of a review as `YYYY-MM-DD`, from a date, a datetime (its own calendar day) or text that starts with
  one (the time of an RFC 3339 date-time is left out); today when None."""
  if value is None:
    return dt.date.today().isoformat()
  if isinstance(value, dt.datetime):
    return value.date().isoformat()
  if isinstance(value, dt.date):
    return value.isoformat()
  if isinstance(value, str) and REVIEW_DATE_RE.match(value.strip()):
    try:
      return dt.date.fromisoformat(value.strip()[:10]).isoformat()
    except ValueError:
      pass
  raise ValueError(f"review date {value!r}: a datetime.date, a datetime.datetime, or text as YYYY-MM-DD (or an RFC "
                   "3339 date-time, of which the day is kept)")


def review(reviewer: Mapping[str, Any] | str, date: dt.date | dt.datetime | str | None = None, *,
           rating: int | None = None, comment: str | None = None, version: str | int | None = None) -> dict[str, Any]:
  """a Review Object of `sdm:reviews`: that someone who knows the taxon or the region looked at the surface.

  Args:
    reviewer: who reviewed: a Reviewer Object (`reviewer(name, id=, affiliation=)`), or text, read as the `id` when
      it is an http(s) URL and as the `name` otherwise. No contact details: the record is public.
    date: the day of the review: a `datetime.date`, a `datetime.datetime` or text; written as `YYYY-MM-DD`. Default
      today.
    rating: stars, a whole number from 1 (the surface does not match what the reviewer knows of the distribution) to
      5 (it matches it).
    comment: what the reviewer found: where the surface is right, where it is wrong.
    version: the `version` of the Item that was reviewed (version extension): a review does not carry over to a new
      run of the model.

  A review with neither `rating` nor `comment` only states that the surface was looked at.

  Raises:
    ValueError: a reviewer with an `@` in name, id or affiliation, or an id that is not an http(s) URL; a rating
      that is not a whole number from 1 to 5; a date that is not one.
  """
  who = _reviewer_of(reviewer)
  if rating is not None:
    stars = _whole(rating)
    if stars is None or not 1 <= stars <= 5:
      raise ValueError(f"review rating {rating!r}: a whole number of stars from 1 to 5")
    rating = stars
  _text_arg("review comment", comment, empty=True)
  if version is not None:
    if isinstance(version, bool) or not isinstance(version, (str, int)) or not str(version).strip():
      raise ValueError(f"review version {version!r}: the version of the Item that was reviewed, as text")
    version = str(version)
  return _clean({"reviewer": who, "date": _review_day(date), "rating": rating, "comment": comment,
                 "version": version})


def _holder(doc: Any) -> tuple[Any, list[str]]:
  """(the dict that holds the `sdm:` fields, the identifiers in `stac_extensions`) of an Item or Collection given as
  a dict or a pystac object."""
  if isinstance(doc, dict):
    if doc.get("type") == "Feature":
      return doc.setdefault("properties", {}), list(doc.get("stac_extensions") or [])
    if doc.get("type") == "Collection":
      return doc, list(doc.get("stac_extensions") or [])
  elif hasattr(doc, "STAC_OBJECT_TYPE") and hasattr(doc, "properties"):
    return doc.properties, list(doc.stac_extensions or [])
  elif hasattr(doc, "STAC_OBJECT_TYPE") and hasattr(doc, "extra_fields") and hasattr(doc, "extent"):
    return doc.extra_fields, list(doc.stac_extensions or [])
  raise ValueError("give a STAC Item or Collection: a dict or a pystac object")


def _append(doc: Any, field: str, obj: Mapping[str, Any]) -> Any:
  holder, ext = _holder(doc)
  if _spec.SDM_1_1_0 not in ext and _spec.SDM_1_0_0 in ext:
    raise ValueError(f"the document names stac-sdm 1.0.0, which has no {field}: name {_spec.SDM_1_1_0} in "
                     "stac_extensions first (1.1.0 is additive)")
  if not isinstance(obj, Mapping):
    raise ValueError(f"{field}: give one object, as area() or review() builds it")
  held = holder.get(field)
  if held is not None and not isinstance(held, list):
    raise ValueError(f"{field} of the document is not an array")
  new = [*(held or []), dict(obj)]
  check_block({field: new}, required=False)
  holder[field] = new
  return doc


def add_area(item: Any, area: Mapping[str, Any]) -> Any:
  """append an Area Object to the `sdm:areas` of an Item or Collection (a dict or a pystac object), which is changed
  in place and returned.

  Raises:
    DescribeError: the object fails the schema, with the field named.
    ValueError: the document names stac-sdm 1.0.0, which has no `sdm:areas`.
  """
  return _append(item, "sdm:areas", area)


def add_review(item: Any, review: Mapping[str, Any]) -> Any:
  """append a Review Object to the `sdm:reviews` of an Item or Collection (a dict or a pystac object), which is
  changed in place and returned. Earlier reviews are kept: a review of an earlier version stays, marked by its
  `version`.

  Raises:
    DescribeError: the object fails the schema, with the field named (an `@` in a reviewer field, a rating outside
      1 to 5).
    ValueError: the document names stac-sdm 1.0.0, which has no `sdm:reviews`.
  """
  return _append(item, "sdm:reviews", review)


VALUE_COLUMN_KEYS = ("column", "uncertainty_type", "uncertainty_level", "of", "key", "title")


def value_columns(value_column: Any, columns: Sequence[str] | None = None,
                  reserved: Sequence[str] = ()) -> list[dict[str, Any]]:
  """the `value_column` argument of the table functions as a list, one entry per asset the table is listed as.

  Args:
    value_column: the name of the column that holds the modelled value, or several entries when one table holds
      several value columns: a name (a further data column) or a dict `{"column": "ci_lower", "uncertainty_type":
      "ci_lower", "uncertainty_level": 0.95, "of": "mean"}` for the uncertainty of a data column (`of`: that
      column's name, default the first entry; `key` and `title` name the asset). The first entry is a data column.
    columns: the columns of the table, when known: every entry must be one of them.
    reserved: columns that hold no value (the key column, the geometry).

  Raises:
    ValueError: an empty or repeated name, a column the table does not have, an unknown key, an uncertainty entry
      first or one whose `of` is not a data column listed.
  """
  entries = [value_column] if isinstance(value_column, (str, Mapping)) else list(value_column or [])
  if not entries:
    raise ValueError("value_column: name the column that holds the value")
  out: list[dict[str, Any]] = []
  for e in entries:
    e = {"column": e} if isinstance(e, str) else dict(e) if isinstance(e, Mapping) else None
    if e is None or not isinstance(e.get("column"), str) or not e["column"]:
      raise ValueError("value_column: each entry is a column name or a dict with a `column` name")
    unknown = [k for k in e if k not in VALUE_COLUMN_KEYS]
    if unknown:
      raise ValueError(f"value_column {e['column']!r}: unknown key {', '.join(unknown)} (use "
                       f"{', '.join(VALUE_COLUMN_KEYS)})")
    out.append(_clean(e))
  names = [e["column"] for e in out]
  if len(set(names)) != len(names):
    raise ValueError(f"value_column: a column is listed twice ({', '.join(names)})")
  if columns is not None:
    missing = [n for n in names if n not in columns]
    if missing:
      raise ValueError(f"value_column: {', '.join(missing)} is not a column of the table ({', '.join(columns)})")
  held = [n for n in names if n in reserved]
  if held:
    raise ValueError(f"value_column: {', '.join(held)} holds the key or the geometry, not a value")
  if "uncertainty_type" in out[0] or "uncertainty_level" in out[0]:
    raise ValueError("value_column: the first entry is the data column; list its uncertainty columns after it")
  data = [e["column"] for e in out if "uncertainty_type" not in e]
  for e in out:
    if "uncertainty_type" not in e and ("uncertainty_level" in e or "of" in e):
      raise ValueError(f"value_column {e['column']!r}: uncertainty_level and of belong to an uncertainty column: "
                       "give its uncertainty_type")
    if "of" in e and e["of"] not in data:
      raise ValueError(f"value_column {e['column']!r}: of {e['of']!r} is not a data column listed "
                       f"({', '.join(data)})")
  return out


# ---- the block ----

def describe(response_type: str, method: str, source_authority: str, temporal_interval: str = "static", *,
             value_unit: str | None = None, value_range: Sequence[float] | None = None,
             method_detail: str | None = None, derived_from: Sequence[str] | None = None,
             predictors: Sequence[str | Mapping[str, Any]] | None = None,
             env_datetime: Sequence[str | None] | None = None, climatological: bool | None = None,
             month: int | None = None, season: str | None = None, taxon: Mapping[str, Any] | str | None = None,
             taxa: Sequence[Mapping[str, Any] | str] | None = None, aggregation: Mapping[str, Any] | None = None,
             evaluation: Mapping[str, Any] | None = None,
             areas: Mapping[str, Any] | Sequence[Mapping[str, Any]] | None = None,
             reviews: Mapping[str, Any] | Sequence[Mapping[str, Any]] | None = None,
             sql_template: str | None = None, version: str = "1.1.0") -> dict[str, Any]:
  """the `sdm:` block of an Item's properties or a Collection's top level.

  The four required fields are positional; the rest are keywords named as in the specification without the prefix.
  `taxon` and each entry of `taxa` may be a scientific name instead of a Taxon Object. `areas` and `reviews` take one
  object (`area()`, `review()`) or a list of them. With `version="1.0.0"` the block is checked against the 1.0.0
  schema, which has no `taxa`, `aggregation`, `evaluation`, `areas`, `reviews` or Predictor Objects.

  Raises:
    DescribeError: a value the schema rejects, with the field named.
  """
  as_taxon = lambda t: {"scientific_name": t} if isinstance(t, str) else dict(t)
  as_list = lambda v: [dict(v)] if isinstance(v, Mapping) else [dict(x) if isinstance(x, Mapping) else x for x in v]
  block = _clean({
    "sdm:response_type": response_type,
    "sdm:value_unit": value_unit,
    "sdm:value_range": list(value_range) if value_range is not None else None,
    "sdm:method": method,
    "sdm:method_detail": method_detail,
    "sdm:source_authority": source_authority,
    "sdm:derived_from": list(derived_from) if derived_from is not None else None,
    "sdm:predictors": [p if isinstance(p, str) else dict(p) for p in predictors] if predictors is not None else None,
    "sdm:env_datetime": list(env_datetime) if env_datetime is not None else None,
    "sdm:temporal_interval": temporal_interval,
    "sdm:climatological": climatological,
    "sdm:month": month,
    "sdm:season": season,
    "sdm:taxon": as_taxon(taxon) if taxon is not None else None,
    "sdm:taxa": [as_taxon(t) for t in taxa] if taxa is not None else None,
    "sdm:aggregation": dict(aggregation) if aggregation is not None else None,
    "sdm:evaluation": dict(evaluation) if evaluation is not None else None,
    "sdm:areas": as_list(areas) if areas is not None else None,
    "sdm:reviews": as_list(reviews) if reviews is not None else None,
    "sdm:sql_template": sql_template,
  })
  return check_block(block, version)


def describe_asset(*, uncertainty_type: str | None = None, of: str | None = None, diagnostic: str | None = None,
                   predictor: str | None = None, report_standard: str | None = None,
                   spatial_key: Mapping[str, Any] | None = None, month: int | None = None, season: str | None = None,
                   temporal_interval: str | None = None, climatological: bool | None = None,
                   value_unit: str | None = None, value_range: Sequence[float] | None = None,
                   value_column: str | None = None, uncertainty_level: float | None = None,
                   version: str = "1.1.0") -> dict[str, Any]:
  """the `sdm:` fields of one asset: any single field is allowed there, none is required.

  Args:
    value_column: a table asset: the one column that holds its value (the modelled value of a data asset, the
      statistic of an uncertainty asset).
    uncertainty_level: with `uncertainty_type` `ci_lower` or `ci_upper` the level of the interval (0.95), with
      `quantile` its probability (0.05); a proportion above 0 and below 1. It does not apply to se, sd, cv or range.
  """
  block = _clean({
    "sdm:uncertainty_type": uncertainty_type, "sdm:uncertainty_level": uncertainty_level, "sdm:of": of,
    "sdm:value_column": value_column, "sdm:diagnostic": diagnostic, "sdm:predictor": predictor,
    "sdm:report_standard": report_standard, "sdm:spatial_key": dict(spatial_key) if spatial_key else None,
    "sdm:month": month, "sdm:season": season, "sdm:temporal_interval": temporal_interval,
    "sdm:climatological": climatological, "sdm:value_unit": value_unit,
    "sdm:value_range": list(value_range) if value_range is not None else None,
  })
  return check_block(block, version, required=False)


# ---- from the records of modeling tools ----

def normalize_method(name: str) -> str:
  """an algorithm name as an `sdm:method` value: a seed value when the name is a known spelling of one, else the
  name lower-cased with spaces and hyphens as underscores (`sdm:method` is an open vocabulary)."""
  k = re.sub(r"\s+", " ", str(name).strip().lower())
  return METHODS.get(k) or re.sub(r"[\s\-]+", "_", k)


def _dig(d: Any, *path: str) -> Any:
  """a value of a nested RMMS record by its field path; also reads the flattened `a$b$c` keys of an RMMS CSV."""
  flat = "$".join(path)
  if isinstance(d, Mapping) and flat in d:
    return d[flat]
  for p in path:
    if not isinstance(d, Mapping) or p not in d:
      return None
    d = d[p]
  return d


def _listify(v: Any) -> list[Any]:
  if v is None or v == "":
    return []
  if isinstance(v, str):
    return [s.strip() for s in re.split(r"[;,]", v) if s.strip()]
  return list(v) if isinstance(v, (list, tuple)) else [v]


def _number(v: Any) -> float | None:
  try:
    f = float(v[0] if isinstance(v, (list, tuple)) and v else v)
    return f if f == f else None
  except (TypeError, ValueError):
    return None


def _year_range(lo: Any, hi: Any) -> list[str | None] | None:
  lo, hi = _number(lo), _number(hi)
  if lo is None and hi is None:
    return None
  return [f"{int(lo):04d}-01-01T00:00:00Z" if lo is not None else None,
          f"{int(hi):04d}-12-31T23:59:59Z" if hi is not None else None]


RMMS_STATS = {"trainingDataStats": "train", "testingDataStats": "validation", "evaluationDataStats": "test"}


def from_rmms(rmm: Mapping[str, Any] | str | Path, *, response_type: str | None = None,
              source_authority: str | None = None, temporal_interval: str = "static",
              **overrides: Any) -> dict[str, Any]:
  """the `sdm:` block of a Range Modeling Metadata Standards record (Merow et al. 2019): a nested dict as the R
  package `rangeModelMetadata` holds it (or a path to it as JSON).

  Read: `model$algorithms` -> `sdm:method`; `model$algorithm$<name>` settings -> `sdm:method_detail`;
  `data$occurrence$taxon` -> `sdm:taxon` (or `sdm:taxa` for several); `data$environment$variableNames` ->
  `sdm:predictors`; `data$environment$yearMin|yearMax` -> `sdm:env_datetime`; `prediction$continuous$units|
  minVal|maxVal` -> `sdm:value_unit`, `sdm:value_range`; `assessment$trainingDataStats|testingDataStats|
  evaluationDataStats` -> `sdm:evaluation.metrics` with partition train, validation, test; `assessment$notes` ->
  `sdm:evaluation.notes`; `authorship$names` -> `sdm:source_authority` unless given. `sdm:response_type` is read from
  `prediction` (binary only -> `range`, else `suitability`) unless given: RMMS has no field for it.
  Keyword `overrides` are passed to `describe` and win.
  """
  if isinstance(rmm, (str, Path)):
    rmm = read_json(rmm)
  algs = _listify(_dig(rmm, "model", "algorithms"))
  method = normalize_method(algs[0]) if len(algs) == 1 else ("ensemble" if algs else None)
  details = []
  for name, settings in (_dig(rmm, "model", "algorithm") or {}).items() if isinstance(_dig(rmm, "model", "algorithm"),
                                                                                     Mapping) else []:
    if isinstance(settings, Mapping):
      kv = ", ".join(f"{k}={v}" for k, v in settings.items() if v not in (None, "", []))
      if kv:
        details.append(f"{name}: {kv}")
  if len(algs) > 1:
    details.insert(0, "algorithms: " + ", ".join(map(str, algs)))
  names = _listify(_dig(rmm, "data", "occurrence", "taxon"))
  metrics = []
  for block, part in RMMS_STATS.items():
    for k, v in (_dig(rmm, "assessment", block) or {}).items() if isinstance(_dig(rmm, "assessment", block),
                                                                               Mapping) else []:
      if _number(v) is not None:
        metrics.append(metric(str(k).lower(), _number(v), part))
  notes = _dig(rmm, "assessment", "notes")
  cont = _dig(rmm, "prediction", "continuous") or {}
  lo, hi = _number(_dig(cont, "minVal")), _number(_dig(cont, "maxVal"))
  if response_type is None:
    response_type = "range" if _dig(rmm, "prediction", "binary") and not cont else "suitability"
  if source_authority is None:
    authors = _listify(_dig(rmm, "authorship", "names"))
    source_authority = "; ".join(map(str, authors)) or None
  missing = [k for k, v in (("model$algorithms", method), ("authorship$names or source_authority", source_authority))
             if not v]
  if missing:
    raise DescribeError([("", f"the RMMS record has no {m}") for m in missing])
  args = _clean({
    "value_unit": _dig(cont, "units") or None,
    "value_range": [lo, hi] if lo is not None and hi is not None else None,
    "method_detail": "; ".join(details) or None,
    "predictors": [str(v) for v in _listify(_dig(rmm, "data", "environment", "variableNames"))] or None,
    "env_datetime": _year_range(_dig(rmm, "data", "environment", "yearMin"),
                                _dig(rmm, "data", "environment", "yearMax")),
    "taxon": names[0] if len(names) == 1 else None,
    "taxa": names if len(names) > 1 else None,
    "evaluation": evaluation(metrics or None, notes) if metrics or notes else None,
  })
  args.update(overrides)
  return describe(response_type, method, source_authority, temporal_interval, **args)


# ENMeval results column -> (metric name, partition)
ENMEVAL_METRICS = {
  "auc.train": ("auc", "train"), "cbi.train": ("boyce", "train"),
  "auc.val.avg": ("auc", "cv"), "cbi.val.avg": ("boyce", "cv"),
  "auc.diff.avg": ("auc_diff", "cv"), "or.10p.avg": ("omission_10p", "cv"), "or.mtp.avg": ("omission_mtp", "cv"),
}


def from_enmeval(results: Any, response_type: str, source_authority: str, *, select: str = "delta.AICc",
                 tune_args: str | None = None, algorithm: str = "maxent", temporal_interval: str = "static",
                 **overrides: Any) -> dict[str, Any]:
  """the `sdm:` block of one model of an ENMeval tuning run, from its results table (`eval.results(e)` in R, saved
  with `write.csv`): a CSV path, a pandas DataFrame or a list of row dicts.

  The model is the row named by `tune_args` (e.g. `"fc.LQ_rm.1"`), else the row with the lowest `select` column
  (`delta.AICc`; for a column where higher is better, such as `auc.val.avg`, prefix it with `-`). Its feature
  classes and regularization multiplier go to `sdm:method_detail`; `auc.train`, `auc.val.avg`, `cbi.*` and the
  omission rates go to `sdm:evaluation.metrics` with partition `train` or `cv`.
  """
  if isinstance(results, (str, Path)):
    with open(results, newline="", encoding="utf-8-sig") as f:
      rows = list(csv.DictReader(f))
  elif hasattr(results, "to_dict") and hasattr(results, "columns"):
    rows = results.to_dict("records")
  else:
    rows = [dict(r) for r in results]
  if not rows:
    raise DescribeError([("", "the ENMeval results table is empty")])
  if tune_args is not None:
    hit = [r for r in rows if str(r.get("tune.args")) == tune_args]
    if not hit:
      raise DescribeError([("", f"no row with tune.args {tune_args!r}")])
    row = hit[0]
  else:
    sign, col = (-1.0, select[1:]) if select.startswith("-") else (1.0, select)
    scored = [(sign * _number(r.get(col)), i) for i, r in enumerate(rows) if _number(r.get(col)) is not None]
    if not scored:
      raise DescribeError([("", f"no numeric values in column {col!r} to select a model by")])
    row = rows[min(scored)[1]]
  metrics = [metric(name, _number(row[col]), part) for col, (name, part) in ENMEVAL_METRICS.items()
             if _number(row.get(col)) is not None]
  bits = [f"ENMeval {row.get('tune.args') or ''}".strip()]
  bits += [f"{label} {row[col]}" for col, label in (("fc", "feature classes"), ("rm", "regularization multiplier"),
                                                    ("ncoef", "coefficients"), ("AICc", "AICc"))
           if row.get(col) not in (None, "", "NA")]
  bits.append(f"selected by {'tune.args' if tune_args else select} among {len(rows)} models")
  args: dict[str, Any] = {"method_detail": "; ".join(bits)}
  if metrics:
    args["evaluation"] = evaluation(metrics)
  args.update(overrides)
  return describe(response_type, normalize_method(algorithm), source_authority, temporal_interval, **args)


def from_odmap(odmap: Any, *, response_type: str | None = None, source_authority: str | None = None,
               temporal_interval: str = "static", **overrides: Any) -> dict[str, Any]:
  """the `sdm:` block that an ODMAP protocol (Zurell et al. 2020) supports, read through the specification's
  crosswalk: a CSV exported by the ODMAP application (or what `odmap_read` returns).

  ODMAP answers are free text, so only the elements the crosswalk maps one to one are read: modelling techniques ->
  `sdm:method`, focal taxon -> `sdm:taxon`/`sdm:taxa`, predictor variables -> `sdm:predictors`, author names ->
  `sdm:source_authority` (unless given), prediction unit -> `sdm:value_unit`, model settings -> `sdm:method_detail`,
  expert judgement -> `sdm:evaluation.notes` (the crosswalk also names `sdm:reviews` there, and `sdm:areas` for
  background data and post-processing: a Review Object needs a reviewer and a date and an Area Object its roles,
  which prose does not give, so pass `reviews=` and `areas=`). `response_type` must be given: ODMAP's "target
  output" is prose.
  """
  from .odmap import odmap_read
  rows = odmap if isinstance(odmap, list) else odmap_read(odmap)
  val = {r["element_id"]: r["value"] for r in rows if r.get("element_id") and r.get("value")}
  techniques = _listify(val.get("o_algorithms_1"))
  method = normalize_method(techniques[0]) if len(techniques) == 1 else ("ensemble" if techniques else None)
  source_authority = source_authority or val.get("o_authorship_2")
  problems = [(pointer(k), m) for k, v, m in (
    ("sdm:response_type", response_type, "give response_type: ODMAP's target output is free text"),
    ("sdm:method", method, "the protocol has no 'Modelling techniques' (o_algorithms_1)"),
    ("sdm:source_authority", source_authority, "the protocol has no 'Author names' (o_authorship_2); give "
     "source_authority")) if not v]
  if problems:
    raise DescribeError(problems)
  names = _listify(val.get("d_bio_1") or val.get("o_taxon_1"))
  detail = "; ".join(v for v in ([("algorithms: " + ", ".join(techniques)) if len(techniques) > 1 else None,
                                  val.get("m_settings_1"), val.get("o_algorithms_2")]) if v)
  args = _clean({
    "value_unit": val.get("p_output_1"),
    "method_detail": detail or None,
    "predictors": _listify(val.get("d_pred_1")) or None,
    "taxon": names[0] if len(names) == 1 else None,
    "taxa": names if len(names) > 1 else None,
    "evaluation": evaluation(notes=val["a_plausibility_2"]) if val.get("a_plausibility_2") else None,
  })
  args.update(overrides)
  return describe(response_type, method, source_authority, temporal_interval, **args)
