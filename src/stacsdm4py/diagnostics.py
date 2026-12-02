"""model diagnostics as STAC assets: a diagnostics bundle (the numbers behind response curves, variable importance
and evaluation curves, as one JSON file a viewer can draw) and figures.

README "Diagnostics": any figure is an asset with role `diagnostic` and an `sdm:diagnostic` saying what it shows; a
bundle is linked the same way with `sdm:diagnostic: "bundle"` and type `application/json`, and is validated by its
own schema plus the equal-length rule the schema cannot express.
"""

from __future__ import annotations

import math
import mimetypes
import os
from pathlib import Path
from typing import Any, Mapping, Sequence

from . import _spec
from ._util import JSON_T, multihash_sha256, read_json, write_json
from .validate import validate_diagnostics

DIAGNOSTIC_KINDS = ("response_curve", "variable_importance", "roc", "precision_recall", "calibration", "residuals",
                    "spatial_cv", "bundle")
FIGURE_TYPES = {".png": "image/png", ".svg": "image/svg+xml", ".pdf": "application/pdf", ".html": "text/html",
                ".json": JSON_T}


class DiagnosticsError(ValueError):
  """a diagnostics bundle that fails its schema or the equal-length rule; `issues` holds the validation issues."""

  def __init__(self, issues):
    self.issues = issues
    super().__init__("; ".join(str(i) for i in issues))


def _plain(v: Any) -> Any:
  """numpy and pandas values as JSON values: arrays as lists, numpy scalars as Python ones, NaN as null (a position
  with no estimate)."""
  if hasattr(v, "tolist") and not isinstance(v, (str, bytes)):
    v = v.tolist()
  if isinstance(v, Mapping):
    return {str(k): _plain(x) for k, x in v.items() if x is not None}
  if isinstance(v, (list, tuple)):
    return [_plain(x) for x in v]
  if isinstance(v, float) and not math.isfinite(v):
    return None
  return v


def _curves(response_curves: Any) -> list[dict]:
  """response curves from a list of curve objects, or a mapping predictor -> curve object or (x, y) pair."""
  if isinstance(response_curves, Mapping):
    out = []
    for name, c in response_curves.items():
      c = dict(c) if isinstance(c, Mapping) else dict(zip(("x", "y", "lower", "upper"), c))
      out.append({"predictor": name, **c})
    response_curves = out
  return [_plain(dict(c)) for c in response_curves]


def _importance(variable_importance: Any, metric: str | None) -> list[dict]:
  """variable importance from a list of entries, or a mapping predictor -> value or (value, sd)."""
  if isinstance(variable_importance, Mapping):
    out = []
    for name, v in variable_importance.items():
      e = dict(v) if isinstance(v, Mapping) else (dict(zip(("value", "sd"), v)) if isinstance(v, (list, tuple))
                                                  else {"value": v})
      out.append({"predictor": name, **e})
    variable_importance = out
  out = [_plain(dict(e)) for e in variable_importance]
  for e in out:
    if metric and "metric" not in e:
      e["metric"] = metric
  return out


def diagnostics_bundle(path: str | Path | None = None, *, response_curves: Any = None, variable_importance: Any = None,
                       evaluation: Mapping[str, Any] | None = None, importance_metric: str | None = None,
                       title: str | None = None, description: str | None = None,
                       extra: Mapping[str, Any] | None = None) -> dict[str, Any]:
  """build a diagnostics bundle, validate it, and write it to `path` (when given). Returns the bundle.

  Args:
    response_curves: a list of `{predictor, x, y, unit?, type?, lower?, upper?, density?}`, or a mapping
      predictor -> such an object (without `predictor`) or an `(x, y)` / `(x, y, lower, upper)` tuple. `type` is
      one of marginal, partial, ale, smooth. Arrays may be numpy arrays; NaN is written as null.
    variable_importance: a list of `{predictor, value, sd?, metric?}`, or a mapping predictor -> value or
      `(value, sd)`; `importance_metric` fills `metric` where an entry has none.
    evaluation: `{metrics?, roc?, precision_recall?, calibration?}`: `metrics` as in `sdm:evaluation`, `roc` with
      `fpr` and `tpr`, `precision_recall` with `recall` and `precision`, `calibration` with `predicted` and
      `observed`.
    extra: keys of the producer's own, passed through.

  Raises:
    DiagnosticsError: none of the three blocks, a missing required key, a curve type outside the vocabulary, or
      arrays of one curve that differ in length. Nothing is written then.
  """
  bundle: dict[str, Any] = {"$schema": _spec.DIAGNOSTICS_1_1_0}
  if title:
    bundle["title"] = title
  if description:
    bundle["description"] = description
  if response_curves is not None:
    bundle["response_curves"] = _curves(response_curves)
  if variable_importance is not None:
    bundle["variable_importance"] = _importance(variable_importance, importance_metric)
  if evaluation is not None:
    bundle["evaluation"] = _plain(dict(evaluation))
  for k, v in (extra or {}).items():
    if k in bundle:
      raise ValueError(f"extra key {k!r} is a key of the bundle itself")
    bundle[k] = _plain(v)
  res = validate_diagnostics(bundle)
  if not res.ok:
    raise DiagnosticsError(res.errors)
  if path is not None:
    write_json(path, bundle)
  return bundle


def importance_to_predictors(bundle: Mapping[str, Any], predictors: Sequence[str | Mapping[str, Any]] | None = None
                             ) -> list[dict[str, Any]]:
  """`sdm:predictors` with `importance` taken from a bundle's `variable_importance`: the given predictors (names or
  Predictor Objects; default: the predictors the bundle names) as Predictor Objects, each with the bundle's value
  and metric. The bundle and the Item then say the same thing."""
  imp = {e["predictor"]: e for e in bundle.get("variable_importance") or []}
  base = list(predictors) if predictors is not None else list(imp)
  out = []
  for p in base:
    obj = {"name": p} if isinstance(p, str) else dict(p)
    e = imp.get(obj["name"])
    if e is not None:
      obj["importance"] = {"value": e["value"], **({"metric": e["metric"]} if e.get("metric") else {})}
    out.append(obj)
  return out


def add_diagnostic(item: Any, path: str | Path, kind: str, predictor: str | None = None, *, key: str | None = None,
                   href: str | None = None, title: str | None = None, media_type: str | None = None,
                   file_info: bool = True) -> Any:
  """add a diagnostic to an Item (a dict, or a pystac Item; changed in place and returned): an asset with role
  `diagnostic`, `sdm:diagnostic` = `kind`, and `sdm:predictor` for a per-predictor figure.

  Args:
    path: the figure (`.png`, `.svg`, `.pdf`, `.html`) or the bundle (`.json`) on disk.
    kind: what the asset shows: response_curve, variable_importance, roc, precision_recall, calibration, residuals,
      spatial_cv, bundle (recommended), or a value of your own (the vocabulary is open).
    predictor: the predictor's name, required for `response_curve`; it must be a name in `sdm:predictors` when the
      Item lists predictors.
    key: the asset key (default `diagnostics` for a bundle, else `<kind>` or `<kind>_<predictor>`).
    href: the href to write (default `./<file name>`).

  Raises:
    DiagnosticsError: `kind="bundle"` and the file fails the bundle schema.
    ValueError: a response curve without a predictor, an unknown predictor, a key already in use.
  """
  path = Path(path)
  if not kind or not isinstance(kind, str):
    raise ValueError("kind is required: what the diagnostic shows")
  if kind == "response_curve" and not predictor:
    raise ValueError("a response_curve figure belongs to one predictor: give predictor")
  is_dict = isinstance(item, dict)
  props = item["properties"] if is_dict else item.properties
  names = [p if isinstance(p, str) else p.get("name") for p in props.get("sdm:predictors") or []]
  if predictor and names and predictor not in names:
    raise ValueError(f"predictor {predictor!r} is not in sdm:predictors ({', '.join(map(str, names))})")
  mtype = media_type or FIGURE_TYPES.get(path.suffix.lower()) or mimetypes.guess_type(path.name)[0]
  if kind == "bundle":
    if not path.is_file():
      raise FileNotFoundError(path)
    res = validate_diagnostics(read_json(path))
    if not res.ok:
      raise DiagnosticsError(res.errors)
    mtype = JSON_T
  if mtype is None:
    raise ValueError(f"{path.name}: give media_type (image/png, image/svg+xml, application/pdf, text/html)")
  key = key or ("diagnostics" if kind == "bundle" else (f"{kind}_{predictor}" if predictor else kind))
  asset: dict[str, Any] = {"href": href or f"./{path.name}", "type": mtype, "roles": ["diagnostic"]}
  if title:
    asset["title"] = title
  asset["sdm:diagnostic"] = kind
  if predictor:
    asset["sdm:predictor"] = predictor
  if file_info and path.is_file():
    asset["file:size"] = os.path.getsize(path)
    asset["file:checksum"] = multihash_sha256(path)
  from ._util import EXT
  if is_dict:
    if key in item.setdefault("assets", {}):
      raise ValueError(f"asset key {key!r} is already in use")
    item["assets"][key] = asset
    if "file:size" in asset and EXT["file"] not in item.setdefault("stac_extensions", []):
      item["stac_extensions"].append(EXT["file"])
  else:
    import pystac
    if key in item.assets:
      raise ValueError(f"asset key {key!r} is already in use")
    extra = {k: v for k, v in asset.items() if k not in ("href", "type", "roles", "title")}
    item.add_asset(key, pystac.Asset(href=asset["href"], media_type=mtype, roles=["diagnostic"], title=title,
                                     extra_fields=extra))
    if "file:size" in asset and EXT["file"] not in item.stac_extensions:
      item.stac_extensions.append(EXT["file"])
  return item
