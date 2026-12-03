"""validate STAC documents that use the SDM extension, and diagnostics bundles, against the bundled schemas.

Two levels:

- `valid`: the document passes the stac-sdm schema of the version it names (1.0.0 at either of its URLs, 1.1.0), the
  reader checks the schemas cannot express (equal array lengths in a diagnostics bundle), STAC core, and the other
  extensions it declares when their schemas are at hand. Nothing here touches the network unless `network=True`.
- `conformant`: also, every asset is reachable (by an HTTP range request where the format is read in parts), its
  layout is cloud-optimized (COG, Parquet footer, PMTiles header) and its `file:size` and `file:checksum` match. For a
  catalog root this is delegated to Portolan's `rashid` when it is installed; otherwise a smaller native set runs.

A result carries `errors` (each with a JSON Pointer and a message) and `advice`. Advice never fails a document: it
names recommended diagnostics, reporting and pairing metadata that are missing, and an area of `sdm:areas` whose
geometry cannot be fetched.
"""

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any, Iterable

from . import _spec
from ._util import COG_T, PARQUET_T, PMTILES_T, file_url_to_path, has_scheme, have, is_url, pointer, read_json

LEVELS = ("valid", "conformant")
REQUIRED_SDM = ["sdm:response_type", "sdm:method", "sdm:source_authority", "sdm:temporal_interval"]
SDM_ID_RE = re.compile(r"/stac-sdm/v\d+\.\d+\.\d+[^/]*/schema\.json$")
RANGE_TYPES = (COG_T, PARQUET_T, PMTILES_T)
MAX_CHECKSUM_BYTES = 100 * 1024 * 1024

# the keys of one curve whose arrays must be as long as the first one named (README, "Diagnostics as data")
PAIRED = {
  "response_curve":   ["x", "y", "lower", "upper", "density"],
  "roc":              ["fpr", "tpr", "thresholds"],
  "precision_recall": ["recall", "precision", "thresholds"],
  "calibration":      ["predicted", "observed", "n"],
}

# rashid rules that judge Portolan's own metadata conventions, not the format or the host
RASHID_DISABLED = frozenset({
  "PTL-DAT-015", "PTL-DAT-017", "PTL-DAT-018", "PTL-DAT-019", "PTL-DAT-020", "PTL-DAT-021", "PTL-DAT-023",
})


# ---- the result ----

@dataclass
class Issue:
  """one finding: where (`pointer`, a JSON Pointer into the document; `path`, the document, when several were
  checked), what (`message`), and which rule or schema keyword raised it."""
  pointer: str
  message: str
  rule: str = ""
  stage: str = "schema"          # schema | core | extension | conformance | advice
  path: str | None = None
  schema: str | None = None
  fix_hint: str | None = None
  expected: Any = None
  actual: Any = None

  def to_dict(self) -> dict[str, Any]:
    return {k: v for k, v in asdict(self).items() if v is not None and v != ""} | {"pointer": self.pointer}

  def __str__(self) -> str:
    where = f"{self.path}: " if self.path else ""
    return f"{where}{self.pointer or '(document)'}: {self.message}"


@dataclass
class ValidationResult:
  """the verdict on one document, or on every document of a tree.

  `ok` is true when there is no error at the level asked for. `achieved` is the level the document reaches:
  `invalid`, `valid` or `conformant` (`conformant` only when that level was asked for and passed). `checks` lists
  what ran and `skipped` what did not, with the reason; a check that could not run is never silent."""
  level: str = "valid"
  errors: list[Issue] = field(default_factory=list)
  advice: list[Issue] = field(default_factory=list)
  schemas: list[str] = field(default_factory=list)
  checks: list[str] = field(default_factory=list)
  skipped: list[str] = field(default_factory=list)
  kind: str | None = None        # Feature | Collection | Catalog | diagnostics
  sdm: bool = False              # the document is judged by a stac-sdm schema
  documents: int = 1

  @property
  def ok(self) -> bool:
    return not self.errors

  @property
  def achieved(self) -> str:
    if any(e.stage != "conformance" for e in self.errors):
      return "invalid"
    if self.level == "conformant" and not self.errors:
      return "conformant"
    return "valid"

  def to_dict(self) -> dict[str, Any]:
    return {"ok": self.ok, "level": self.level, "achieved": self.achieved, "kind": self.kind, "sdm": self.sdm,
            "schemas": self.schemas, "documents": self.documents, "checks": self.checks, "skipped": self.skipped,
            "errors": [e.to_dict() for e in self.errors], "advice": [a.to_dict() for a in self.advice]}

  def summary(self) -> str:
    head = f"{'ok' if self.ok else 'INVALID'} ({self.achieved}; {len(self.errors)} errors, {len(self.advice)} advice"
    head += f", {self.documents} documents)" if self.documents != 1 else ")"
    lines = [head] + [f"  error   {e}" for e in self.errors] + [f"  advice  {a}" for a in self.advice]
    return "\n".join(lines + [f"  skipped {s}" for s in self.skipped])

  def raise_for_errors(self) -> "ValidationResult":
    if self.errors:
      raise ValueError("; ".join(str(e) for e in self.errors[:20]))
    return self

  def _extend(self, other: "ValidationResult", path: str | None = None) -> None:
    for src, dst in ((other.errors, self.errors), (other.advice, self.advice)):
      for i in src:
        dst.append(i if path is None or i.path else Issue(**{**asdict(i), "path": path}))
    for s in other.schemas:
      if s not in self.schemas:
        self.schemas.append(s)
    for c in other.checks:
      if c not in self.checks:
        self.checks.append(c)
    self.skipped += [f"{path}: {s}" if path else s for s in other.skipped]
    self.sdm = self.sdm or other.sdm


# ---- JSON Schema errors as issues ----

NO_CONTACT = ("a STAC record is public, so a review holds no email address, telephone number or other contact "
              "detail: name the reviewer by an ORCID iD (https://orcid.org/0000-0002-1825-0097), an OceanExpert "
              "profile URL (https://oceanexpert.org/expert/12345) or a URL the publisher issues, and keep the "
              "contact details out of the public record")

STRUCTURAL_KEYS = {"type", "properties", "assets", "item_assets", "summaries"}


def _inapplicable(leaf, own: list) -> bool:
  """true when a leaf error says its `anyOf`/`oneOf` branch is about another kind of thing than the instance: a type
  mismatch on the instance itself, a `type` constant that differs, or a missing container key."""
  path = list(leaf.absolute_path)
  if leaf.validator == "type" and path == own:
    return True
  if leaf.validator == "const" and path == own + ["type"]:
    return True
  return leaf.validator == "required" and path == own and bool(_missing(leaf) & STRUCTURAL_KEYS)


def _missing(e) -> set[str]:
  m = re.match(r"^'(.*)' is a required property$", e.message or "")
  if m and m.group(1) in e.validator_value:
    return {m.group(1)}
  inst = e.instance if isinstance(e.instance, dict) else {}
  return {k for k in e.validator_value if k not in inst}


def _leaves(e) -> list:
  """the errors that explain `e`: for an `anyOf`/`oneOf`, the errors of the branches that apply to the instance."""
  if e.validator not in ("anyOf", "oneOf") or not e.context:
    return [e]
  branches: dict[Any, list] = {}
  for sub in e.context:
    branches.setdefault(sub.relative_schema_path[0], []).extend(_leaves(sub))
  own = list(e.absolute_path)
  everything = [l for ls in branches.values() for l in ls]
  # no branch is even begun (each only lacks its keys): one error on the instance, not one per key
  if all(l.validator == "required" and list(l.absolute_path) == own for l in everything):
    inst = e.instance if isinstance(e.instance, dict) else {}
    if not any(k in inst for l in everything for k in l.validator_value):
      return [e]
  applicable = {i: ls for i, ls in branches.items() if not any(_inapplicable(l, own) for l in ls)}
  chosen = applicable or branches
  return [l for ls in chosen.values() for l in ls]


def _short(v: Any, n: int = 120) -> str:
  s = json.dumps(v, ensure_ascii=False) if not isinstance(v, str) else repr(v)
  return s if len(s) <= n else s[: n - 3] + "..."


def _issues_of(e, validator, schema_key: str, stage: str) -> list[Issue]:
  """one leaf error as issues. The pointer names the key that is wrong: the missing key of a `required`, the
  unknown key of an `additionalProperties`, the last key of a forbidden combination, else the instance."""
  base = pointer(*e.absolute_path)
  mk = lambda ptr, msg, **kw: Issue(ptr, msg, rule=e.validator, stage=stage, schema=schema_key, **kw)
  if e.validator == "required":
    return [mk(pointer(k, prefix=base), f"{k} is required") for k in sorted(_missing(e))]
  if e.validator == "additionalProperties" and isinstance(e.instance, dict):
    props = e.schema.get("properties", {})
    pats = [re.compile(p) for p in e.schema.get("patternProperties", {})]
    extra = [k for k in e.instance if k not in props and not any(p.search(k) for p in pats)]
    ns = "sdm:" if any(k.startswith("sdm:") for k in extra) else ""
    return [mk(pointer(k, prefix=base), f"{k} is not a field of {'the ' + ns + ' namespace' if ns else 'this object'}"
               + (f" in {schema_key}" if schema_key else "")) for k in extra]
  if e.validator == "not" and isinstance(e.validator_value, dict):
    keys = e.validator_value.get("required")
    if keys:
      return [mk(pointer(keys[-1], prefix=base), f"{' and '.join(keys)} must not appear together")]
    inner = (e.validator_value.get("additionalProperties") or {}).get("not")
    if inner is not None and isinstance(e.instance, dict):   # "at least one member satisfies `inner`"
      out = [mk(base, "no entry satisfies the extension: each needs at least one valid sdm: field")]
      sub = validator.evolve(schema=inner)
      for k, v in e.instance.items():
        for se in sub.iter_errors(v):
          for leaf in _leaves(se):
            for i in _issues_of(leaf, validator, schema_key, stage):
              out.append(Issue(pointer(k, prefix=base) + i.pointer, i.message, rule=i.rule, stage=stage,
                               schema=schema_key))
      return out
  if e.validator in ("anyOf", "oneOf"):
    names = sorted({k for b in e.validator_value if isinstance(b, dict) for k in b.get("required", [])})
    if names and all(isinstance(b, dict) and set(b) <= {"required", "$comment"} for b in e.validator_value):
      shown = ", ".join(names) if len(names) <= 4 else f"{', '.join(names[:3])}, ... ({len(names)} fields)"
      return [mk(base, f"at least one of {shown} is required")]
    return [mk(base, "matches none of the forms the schema allows here: "
               "an Item or Collection with the required sdm: fields, or sdm: fields in summaries, assets or "
               "item_assets" if not e.absolute_path else f"{_short(e.instance)} matches none of the allowed forms")]
  if e.validator == "enum":
    return [mk(base, f"{_short(e.instance)} is not one of {', '.join(map(str, e.validator_value))}",
               expected=list(e.validator_value), actual=e.instance)]
  if e.validator == "contains" and e.absolute_path and e.absolute_path[-1] == "stac_extensions":
    want = (e.validator_value or {}).get("const")
    return [mk(base, f"stac_extensions does not name {want}", expected=want)]
  path = list(e.absolute_path)
  if e.validator == "pattern" and len(path) >= 4 and path[-2] == "reviewer" and path[-4] == "sdm:reviews":
    # the value is not repeated: it may be the contact detail the rule keeps out of public records
    what = "holds an @" if isinstance(e.instance, str) and "@" in e.instance else "is not an http(s) URL"
    return [mk(base, f"reviewer {path[-1]} {what}: {NO_CONTACT}",
               fix_hint="name the reviewer by an ORCID iD or OceanExpert profile URL in reviewer.id")]
  msg = e.message if len(e.message) <= 300 else e.message[:297] + "..."
  return [mk(base, msg)]


def _schema_issues(doc: Any, schema: dict, schema_key: str, stage: str = "schema", registry=None) -> list[Issue]:
  import jsonschema
  cls = jsonschema.validators.validator_for(schema, default=jsonschema.Draft7Validator)
  v = cls(schema, registry=registry) if registry is not None else cls(schema)
  out, seen = [], set()
  for e in sorted(v.iter_errors(doc), key=lambda e: [str(p) for p in e.absolute_path]):
    for leaf in _leaves(e):
      for i in _issues_of(leaf, v, schema_key, stage):
        if (i.pointer, i.rule, i.message) not in seen:
          seen.add((i.pointer, i.rule, i.message))
          out.append(i)
  return out


def _other_schema_issues(doc: Any, schema: dict, schema_key: str, stage: str, registry=None) -> list[Issue]:
  """the issues of a document against a schema that is not stac-sdm's (STAC core, another extension): one per rule
  the document breaks, the most telling failure of an `anyOf` / `oneOf` rather than one line per branch."""
  import jsonschema
  from jsonschema.exceptions import relevance
  cls = jsonschema.validators.validator_for(schema, default=jsonschema.Draft7Validator)
  v = cls(schema, registry=registry) if registry is not None else cls(schema)

  def telling(e):
    # down an anyOf / oneOf: leave the branches written for another `type` of document (an Item is not told it
    # should have been a Collection), then take the branch that fails least, and its most relevant error
    while e.context:
      branches: dict = {}
      for c in e.context:
        branches.setdefault(c.relative_schema_path[0] if c.relative_schema_path else 0, []).append(c)
      other = lambda errs: any(c.validator in ("const", "enum") and list(c.relative_path)[-1:] == ["type"]
                               for c in errs)
      kept = [b for b in branches.values() if not other(b)] or list(branches.values())
      e = max(min(kept, key=len), key=relevance)
    return e

  out, seen = [], set()
  for e in sorted(v.iter_errors(doc), key=lambda e: [str(p) for p in e.absolute_path]):
    b = telling(e)
    tokens = list(b.absolute_path)
    message = b.message if len(b.message) <= 300 else b.message[:297] + "..."
    if b.validator == "required" and isinstance(b.instance, dict):
      missing = [r for r in b.validator_value if r not in b.instance]
      if missing:
        tokens.append(missing[0])
        message = f"{missing[0]} is required"
    i = Issue(pointer(*tokens), message, rule=str(b.validator), stage=stage, schema=schema_key)
    if (i.pointer, i.message) not in seen:
      seen.add((i.pointer, i.message))
      out.append(i)
  return out


# ---- the stac-sdm schemas ----

def sdm_identifiers(doc: dict) -> list[str]:
  """the stac-sdm identifiers a document names in `stac_extensions`, known or not."""
  ext = doc.get("stac_extensions") if isinstance(doc, dict) else None
  return [u for u in (ext if isinstance(ext, list) else []) if isinstance(u, str)
          and (u in _spec.IDENTIFIERS or u in _spec.DOWNLOAD_LOCATIONS or SDM_ID_RE.search(u))]


def has_sdm_fields(doc: dict) -> bool:
  """true when an `sdm:` key appears where the extension puts fields (top level, properties, summaries, assets,
  item_assets)."""
  def any_sdm(d) -> bool:
    return isinstance(d, dict) and any(isinstance(k, str) and k.startswith("sdm:") for k in d)
  if any_sdm(doc) or any_sdm(doc.get("properties")) or any_sdm(doc.get("summaries")):
    return True
  return any(any_sdm(a) for key in ("assets", "item_assets") for a in (doc.get(key) or {}).values()
             if isinstance(doc.get(key), dict))


def _sdm_issues(doc: dict, key: str) -> list[Issue]:
  return _schema_issues(doc, _spec.schema(key), key)


def length_errors(bundle: dict) -> list[Issue]:
  """the equal-length rules of a diagnostics bundle, which JSON Schema cannot express: within one curve, every array
  is as long as its first (`x`, `fpr`, `recall`, `predicted`)."""
  out = []

  def unequal(obj, keys, where):
    if not isinstance(obj, dict) or not isinstance(obj.get(keys[0]), list):
      return
    n = len(obj[keys[0]])
    for k in keys[1:]:
      if isinstance(obj.get(k), list) and len(obj[k]) != n:
        out.append(Issue(f"{where}/{k}", f"length {len(obj[k])}, expected {n} (as {keys[0]})",
                         rule="diagnostics-equal-lengths", schema="diagnostics-1.1.0", expected=n, actual=len(obj[k])))

  curves = bundle.get("response_curves")
  for i, c in enumerate(curves if isinstance(curves, list) else []):
    unequal(c, PAIRED["response_curve"], f"/response_curves/{i}")
  ev = bundle.get("evaluation") if isinstance(bundle.get("evaluation"), dict) else {}
  for k in ("roc", "precision_recall", "calibration"):
    unequal(ev.get(k), PAIRED[k], f"/evaluation/{k}")
  return out


def validate_diagnostics(bundle: Any, schema: str = "diagnostics-1.1.0") -> ValidationResult:
  """a diagnostics bundle against its schema, then the equal-length reader checks."""
  res = ValidationResult(kind="diagnostics", schemas=[schema], checks=[schema], sdm=True)
  res.errors = _schema_issues(bundle, _spec.schema(schema), schema)
  if not res.errors and isinstance(bundle, dict):
    res.errors = length_errors(bundle)
    res.checks.append("diagnostics-equal-lengths")
  return res


# ---- STAC core and other extensions (through the schemas pystac ships) ----

@lru_cache(maxsize=1)
def _pystac_cache() -> dict[str, dict]:
  from pystac.validation.local_validator import get_local_schema_cache
  return get_local_schema_cache()


@lru_cache(maxsize=1)
def _network_validator():
  import pystac.validation
  return pystac.validation.JsonSchemaSTACValidator()


@lru_cache(maxsize=None)
def _bundled_extension_schema(uri: str) -> dict | None:
  """the schema of a `.../<name>/<version>/schema.json` extension when pystac ships it."""
  import importlib.resources
  from urllib.parse import urlparse
  parts = urlparse(uri).path.strip("/").split("/")
  if len(parts) < 3 or parts[-1] != "schema.json":
    return None
  name, version = parts[-3], parts[-2]
  try:
    f = importlib.resources.files("pystac.extensions").joinpath("json-schema", name.replace("-", "_"),
                                                               f"{version}.json")
    if not f.is_file():
      f = importlib.resources.files("pystac.extensions").joinpath("json-schema", name, f"{version}.json")
    if not f.is_file():
      return None
    s = json.loads(f.read_text())
  except (ModuleNotFoundError, FileNotFoundError, OSError, ValueError):
    return None
  return s if s.get("$id", "").rstrip("#") == uri else None


def _registry(extra: dict[str, dict] | None = None, network: bool = False):
  from referencing import Registry, Resource
  res = [(k, Resource.from_contents(v)) for k, v in {**_pystac_cache(), **(extra or {})}.items()]
  if network:
    nv = _network_validator()
    return Registry(retrieve=lambda uri: Resource.from_contents(nv._get_schema(uri))).with_resources(res)
  return Registry().with_resources(res)


def _core_schema_uri(kind: str, version: str) -> str | None:
  import pystac
  from pystac.validation.schema_uri_map import DefaultSchemaUriMap
  t = {"Feature": pystac.STACObjectType.ITEM, "Collection": pystac.STACObjectType.COLLECTION,
       "Catalog": pystac.STACObjectType.CATALOG}.get(kind)
  try:
    return DefaultSchemaUriMap().get_object_schema_uri(t, version) if t else None
  except Exception:
    return None


def _core_issues(doc: dict, network: bool) -> tuple[list[Issue], list[str], list[str]]:
  """(issues, checks run, checks skipped) of STAC core and of the non-SDM extensions the document declares."""
  import pystac
  issues, ran, skipped = [], [], []
  kind, version = doc.get("type"), doc.get("stac_version")
  uri = _core_schema_uri(kind, version) if isinstance(version, str) else None
  if uri is None:
    issues.append(Issue("/stac_version" if kind in ("Feature", "Collection", "Catalog") else "/type",
                        f"not a STAC document this package can judge (type {kind!r}, stac_version {version!r})",
                        rule="stac-core", stage="core"))
    return issues, ran, skipped

  def run(schema_uri: str, label: str, stage: str) -> None:
    schema = _pystac_cache().get(schema_uri) or _bundled_extension_schema(schema_uri)
    if schema is None and network:
      try:
        schema = _network_validator()._get_schema(schema_uri)
      except Exception as e:
        skipped.append(f"{label}: schema {schema_uri} could not be fetched ({type(e).__name__})")
        return
    if schema is None:
      skipped.append(f"{label}: schema {schema_uri} is not bundled with pystac {pystac.__version__}; "
                     "pass network=True to fetch it")
      return
    try:
      issues.extend(_other_schema_issues(doc, schema, label, stage, _registry({schema_uri: schema}, network)))
      ran.append(label)
    except Exception as e:   # an unresolvable $ref in a fetched schema, not a verdict on the document
      skipped.append(f"{label}: schema {schema_uri} could not be applied ({type(e).__name__}: {str(e)[:120]})")

  run(uri, f"stac-core-{version}", "core")
  ext = doc.get("stac_extensions")
  for u in ext if isinstance(ext, list) else []:
    if isinstance(u, str) and u not in _spec.IDENTIFIERS and not SDM_ID_RE.search(u):
      m = re.search(r"/([^/]+)/(v[^/]+)/schema\.json$", u)
      run(u, f"{m.group(1)}-{m.group(2)}" if m else u, "extension")
  return issues, ran, skipped


# ---- advice ----

LEVEL_TYPES = ("ci_lower", "ci_upper", "quantile")   # the uncertainty types sdm:uncertainty_level applies to
PARQUET_TYPES = ("application/vnd.apache.parquet", "application/x-parquet")


def _roles(asset: dict) -> list[str]:
  r = asset.get("roles")
  return [x for x in r if isinstance(x, str)] if isinstance(r, list) else []


def advise(doc: dict) -> list[Issue]:
  """recommendations for a STAC document that uses the SDM extension. Never errors: each names something the
  specification recommends (README: diagnostics, evaluation, uncertainty pairing, reports, federation practice) that
  the document does not give."""
  out: list[Issue] = []
  add = lambda ptr, msg, rule, **kw: out.append(Issue(ptr, msg, rule=rule, stage="advice", **kw))
  is_item = doc.get("type") == "Feature"
  props = doc.get("properties", {}) if is_item else doc
  props = props if isinstance(props, dict) else {}
  pp = "/properties" if is_item else ""
  assets = doc.get("assets") if isinstance(doc.get("assets"), dict) else {}
  assets = {k: a for k, a in assets.items() if isinstance(a, dict)}
  by_role = lambda role: {k: a for k, a in assets.items() if role in _roles(a)}
  v11 = _spec.SDM_1_1_0 in (doc.get("stac_extensions") or [])   # sdm:value_column is asked of 1.1.0 documents only

  # predictors, evaluation and diagnostics ----
  preds = props.get("sdm:predictors") if isinstance(props.get("sdm:predictors"), list) else []
  names = [p if isinstance(p, str) else p.get("name") for p in preds if isinstance(p, (str, dict))]
  diag = by_role("diagnostic")
  kinds = {a.get("sdm:diagnostic") for a in diag.values()}
  modelled = is_item and props.get("sdm:method") not in (None, "expert_range_polygon", "critical_habitat",
                                                         "core_area", "derived_merge")
  if modelled and "sdm:response_type" in props:
    if not preds:
      add(pp + "/sdm:predictors", "no sdm:predictors: list the environmental predictors of the model", "predictors")
    ev = props.get("sdm:evaluation")
    if not isinstance(ev, dict) or not ev.get("metrics"):
      add(pp + "/sdm:evaluation", "no sdm:evaluation metrics: report at least one metric from data the model was not "
          "fitted to", "evaluation")
    else:
      parts = [m.get("partition") for m in ev["metrics"] if isinstance(m, dict)]
      if any(p is None for p in parts):
        add(pp + "/sdm:evaluation/metrics", "give partition (train, validation, test, cv) for every metric",
            "evaluation-partition")
      elif all(p == "train" for p in parts):
        add(pp + "/sdm:evaluation/metrics", "every metric is from the training data: report one from data the model "
            "was not fitted to", "evaluation-held-out")
    if preds and not diag:
      add("/assets", "no asset with role diagnostic: response curves, variable importance and an evaluation curve are "
          "recommended (as figures, or as one diagnostics bundle)", "diagnostics")
    elif preds and "bundle" not in kinds:
      missing = [k for k in ("response_curve", "variable_importance") if k not in kinds]
      if missing:
        add("/assets", f"no diagnostic asset of kind {', '.join(missing)}", "diagnostics")
  for k, a in diag.items():
    if "sdm:diagnostic" not in a:
      add(pointer("assets", k), "role diagnostic without sdm:diagnostic: say what the asset shows", "diagnostic-kind")
    if a.get("sdm:diagnostic") == "response_curve" and "sdm:predictor" not in a:
      add(pointer("assets", k), "a response_curve figure names its predictor in sdm:predictor", "diagnostic-predictor")
  for k, a in assets.items():
    p = a.get("sdm:predictor")
    if isinstance(p, str) and names and p not in names:
      add(pointer("assets", k, "sdm:predictor"), f"{p!r} is not a name in sdm:predictors", "predictor-name")
    if "predictor" in _roles(a) and "sdm:predictor" not in a:
      add(pointer("assets", k), "role predictor without sdm:predictor", "predictor-name")
  for i, p in enumerate(preds):
    if isinstance(p, dict) and isinstance(p.get("asset"), str) and assets and p["asset"] not in assets:
      add(pointer("sdm:predictors", i, "asset", prefix=pp), f"{p['asset']!r} is not an asset key of this document",
          "predictor-asset")
  if len(set(names)) != len(names):
    add(pp + "/sdm:predictors", "predictor names are not unique", "predictor-name")

  # uncertainty pairing ----
  data = by_role("data")
  for k, a in by_role("uncertainty").items():
    if "sdm:uncertainty_type" not in a:
      add(pointer("assets", k), "role uncertainty without sdm:uncertainty_type", "uncertainty-type")
    of = a.get("sdm:of")
    if of is None and len([d for d in data if d != k]) > 1:
      add(pointer("assets", k), "several data assets: give sdm:of, the key of the data asset this uncertainty belongs "
          "to", "uncertainty-of")
    kind = a.get("sdm:uncertainty_type")
    if kind in LEVEL_TYPES and "sdm:uncertainty_level" not in a:
      add(pointer("assets", k), f"sdm:uncertainty_type {kind} without sdm:uncertainty_level: give the "
          + ("probability of the quantile (0.05 for the 5th percentile)" if kind == "quantile"
             else "level of the interval the bound belongs to (0.95 for a 95% interval)"), "uncertainty-level")
  for k, a in assets.items():
    if "sdm:uncertainty_level" in a and a.get("sdm:uncertainty_type") not in LEVEL_TYPES:
      kind = a.get("sdm:uncertainty_type")
      add(pointer("assets", k, "sdm:uncertainty_level"), "sdm:uncertainty_level is the level of an interval bound "
          "(ci_lower, ci_upper) or the probability of a quantile: it does not apply to "
          + (f"sdm:uncertainty_type {kind}" if kind is not None else "an asset without sdm:uncertainty_type"),
          "uncertainty-level-type")

  # the value column of a table asset (1.1.0) ----
  for k, a in assets.items():
    vc = a.get("sdm:value_column")
    names_ = [c.get("name") for c in a.get("table:columns") or [] if isinstance(c, dict)] \
      if isinstance(a.get("table:columns"), list) else []
    is_table = str(a.get("type") or "").split(";")[0].strip() in PARQUET_TYPES or "table:columns" in a \
      or "sdm:spatial_key" in a
    if v11 and is_table and vc is None and {"data", "uncertainty"} & set(_roles(a)):
      add(pointer("assets", k), "a table asset without sdm:value_column: name the column that holds its value (a "
          "table with several value columns is listed as several assets with the same href)", "value-column")
    if isinstance(vc, str) and names_ and vc not in names_:
      add(pointer("assets", k, "sdm:value_column"), f"{vc!r} is not a column in table:columns "
          f"({', '.join(map(str, names_))})", "value-column-name", actual=vc)
  for k, a in assets.items():
    of = a.get("sdm:of")
    if isinstance(of, str) and of not in assets:
      add(pointer("assets", k, "sdm:of"), f"{of!r} is not an asset key of this document", "of-key")

  # multi-taxon surfaces ----
  taxa, agg = props.get("sdm:taxa"), props.get("sdm:aggregation")
  if isinstance(taxa, list) and isinstance(agg, dict) and isinstance(agg.get("n_taxa"), int) \
      and agg["n_taxa"] != len(taxa):
    add(pp + "/sdm:aggregation/n_taxa", f"n_taxa is {agg['n_taxa']}, sdm:taxa lists {len(taxa)}", "n-taxa",
        expected=len(taxa), actual=agg["n_taxa"])
  if props.get("sdm:response_type") == "richness" and not isinstance(agg, dict):
    add(pp + "/sdm:aggregation", "a richness surface says how taxa were combined in sdm:aggregation", "aggregation")
  if is_item and "sdm:response_type" in props and "sdm:taxon" not in props and "sdm:taxa" not in props \
      and not by_role("taxa") and not isinstance(agg, dict):
    add(pp + "/sdm:taxon", "no sdm:taxon or sdm:taxa: say which taxon the surface predicts", "taxon")

  # areas ----
  areas = props.get("sdm:areas") if isinstance(props.get("sdm:areas"), list) else []
  named = set()
  for i, a in enumerate(areas):
    if not isinstance(a, dict):
      continue
    where = pointer("sdm:areas", i, prefix=pp)
    if not ("gazetteer" in a and "ids" in a) and "asset" not in a and "href" not in a:
      add(where, "the area gives no geometry a client can fetch: give gazetteer with ids (preferred), or asset, or "
          "href" + (" (ids without gazetteer do not say where they resolve)" if "ids" in a else
                    " (gazetteer without ids names no area)" if "gazetteer" in a else ""), "area-geometry")
    key = a.get("asset")
    if isinstance(key, str):
      named.add(key)
      if key not in assets:
        add(where + "/asset", f"{key!r} is not an asset key of this document", "area-asset", actual=key)
      elif "area" not in _roles(assets[key]):
        add(pointer("assets", key), "named by asset in sdm:areas without role area", "area-role")
  for k in by_role("area"):
    if k not in named:
      add(pointer("assets", k), "role area, and no entry of sdm:areas names it in asset", "area-role")

  # keyed tables and deprecations ----
  for where, d in [(pp, props)] + [(pointer("assets", k), a) for k, a in assets.items()]:
    if "sdm:h3_resolution" in d:
      add(where + "/sdm:h3_resolution", "sdm:h3_resolution is deprecated since 1.1.0: use sdm:spatial_key "
          f"{{column, scheme: h3, resolution: {d['sdm:h3_resolution']}}}", "deprecated")
    sk = d.get("sdm:spatial_key")
    if isinstance(sk, dict):
      if sk.get("scheme") in ("h3", "s2") and "resolution" not in sk:
        add(where + "/sdm:spatial_key", f"scheme {sk['scheme']}: give resolution", "spatial-key")
      if sk.get("scheme") in ("places", "grid") and "href" not in sk:
        add(where + "/sdm:spatial_key", f"scheme {sk['scheme']}: give href, where the geometries live", "spatial-key")

  # reports and federation practice ----
  if is_item and "sdm:response_type" in props:
    links = doc.get("links") if isinstance(doc.get("links"), list) else []
    reports = by_role("report")
    for k, a in reports.items():
      if "sdm:report_standard" not in a:
        add(pointer("assets", k), "role report without sdm:report_standard (odmap, rmms)", "report-standard")
    if modelled and not reports and not any(isinstance(l, dict) and l.get("rel") == "describedby" for l in links):
      add("/assets", "no ODMAP or RMMS record: attach one as an asset with role report and sdm:report_standard "
          "(stacsdm4py.odmap_draft prefills an ODMAP protocol from this Item)", "report")
    no_sum = [k for k, a in assets.items() if "file:checksum" not in a and set(_roles(a)) & {"data", "uncertainty"}]
    if no_sum:
      add("/assets", f"no file:checksum on {', '.join(sorted(no_sum))}: a harvested copy cannot be verified",
          "checksum")
  return out


# ---- one document ----

def _load(obj: Any, client=None) -> tuple[Any, str | None]:
  """(the JSON value, the href it came from) of a dict, a pystac object, JSON text, a path or a URL."""
  if isinstance(obj, (dict, list)):
    return obj, None
  if hasattr(obj, "to_dict") and hasattr(obj, "STAC_OBJECT_TYPE"):
    try:
      href = obj.get_self_href()
    except Exception:
      href = None
    return json.loads(json.dumps(obj.to_dict(include_self_link=True, transform_hrefs=False))), href
  if is_url(obj):
    import httpx
    c = client or httpx.Client(follow_redirects=True, timeout=30)
    try:
      r = c.get(obj)
      r.raise_for_status()
      return r.json(), str(obj)
    finally:
      if client is None:
        c.close()
  if isinstance(obj, (str, bytes)) and str(obj if isinstance(obj, str) else obj[:1].decode("latin-1")).lstrip()[:1] \
      in ("{", "["):
    return json.loads(obj), None   # the JSON text itself
  path = Path(file_url_to_path(str(obj)))
  return read_json(path), str(path)


def _self_href(doc: dict) -> str | None:
  for l in doc.get("links") or []:
    if isinstance(l, dict) and l.get("rel") == "self" and isinstance(l.get("href"), str) and has_scheme(l["href"]):
      return l["href"]
  return None


def validate(obj: Any, level: str = "valid", *, schema: str | None = None, core: bool = True,
             network: bool = False, advice: bool = True, base_href: str | None = None, client=None,
             engine: str = "auto", max_checksum_bytes: int = MAX_CHECKSUM_BYTES) -> ValidationResult:
  """validate a STAC Item, Collection or Catalog that uses the SDM extension, or a diagnostics bundle.

  Args:
    obj: a dict, a pystac object, a path or URL of a JSON file, or a directory / root `catalog.json` (then every
      document reachable from the root is validated: see `validate_tree`).
    level: `valid` (schemas and reader checks) or `conformant` (also the assets: reachable, cloud-optimized,
      checksum matches).
    schema: force a bundled schema by its manifest key (`sdm-1.1.0`, `sdm-1.0.0`, `diagnostics-1.1.0`). By default
      the schema is chosen from the identifier in `stac_extensions`; a JSON object that is not a STAC document is
      read as a diagnostics bundle.
    core: also validate STAC core and the other declared extensions with the schemas pystac ships; one that is not
      at hand is listed in `skipped`, never dropped silently.
    network: allow fetching schemas that are not bundled.
    advice: add recommendations (never errors).
    base_href: the href of the document, to resolve relative asset hrefs (level `conformant`) when `obj` is a dict.
    client: an `httpx.Client` for the HTTP requests of level `conformant`.
    engine: `auto` (rashid for a catalog root when installed, else native), `rashid` or `native`.

  Returns:
    a `ValidationResult` with `ok`, `errors` (JSON Pointer and message each), `advice`, `schemas`, `checks`,
    `skipped` and `achieved` (`invalid`, `valid` or `conformant`).
  """
  if level not in LEVELS:
    raise ValueError(f"level {level!r}: use one of {', '.join(LEVELS)}")
  if schema is not None and schema not in _spec.SCHEMAS:
    raise ValueError(f"schema {schema!r}: bundled schemas are {', '.join(sorted(_spec.SCHEMAS))}")
  if isinstance(obj, (str, Path)) and not is_url(obj):
    p = Path(file_url_to_path(str(obj)))
    if p.is_dir() or p.name == "catalog.json":
      return validate_tree(p, level, core=core, network=network, advice=advice, client=client, engine=engine,
                           max_checksum_bytes=max_checksum_bytes)
  doc, href = _load(obj, client)
  res = ValidationResult(level=level)

  # a diagnostics bundle ----
  is_stac = isinstance(doc, dict) and (doc.get("type") in ("Feature", "Collection", "Catalog") or "stac_version" in doc)
  if (schema or "").startswith("diagnostics") or (schema is None and not is_stac):
    res = validate_diagnostics(doc, schema or "diagnostics-1.1.0")
    res.level = level
    return res

  # the stac-sdm schema(s) ----
  res.kind = doc.get("type")
  if schema is not None:
    res.schemas, res.sdm = [schema], True
    res.errors += _sdm_issues(doc, schema)
  else:
    # the schema is the one of the identifier the document names. An identifier of a version that was never released
    # selects none: the document is invalid at /stac_extensions and is not judged by another version's schema
    named = sdm_identifiers(doc)
    for ident in named:
      key = _spec.IDENTIFIERS.get(ident) or _spec.DOWNLOAD_LOCATIONS.get(ident)
      res.sdm = True
      if key is None:
        res.errors.append(Issue("/stac_extensions", f"{ident} is not the identifier of a released stac-sdm version "
                                f"({', '.join(_spec.IDENTIFIERS)}); no other version's schema is applied",
                                rule="unknown-identifier", actual=ident, expected=list(_spec.IDENTIFIERS)))
        continue
      if key in res.schemas:
        continue
      res.schemas.append(key)
      issues = _sdm_issues(doc, key)
      if ident in _spec.DOWNLOAD_LOCATIONS and _spec.identifier(key) not in named:
        # judged by the schema's own rule: stac_extensions must contain the identifier, and this URL is not it
        for i in issues:
          if i.pointer == "/stac_extensions":
            i.rule, i.actual, i.expected = "identifier-download-location", ident, _spec.identifier(key)
            i.message = (f"{ident} is where a copy of the {key.removeprefix('sdm-')} schema can be downloaded, not "
                         f"its identifier: stac_extensions must contain {_spec.identifier(key)}")
            i.fix_hint = f"name {_spec.identifier(key)} in stac_extensions"
      res.errors += issues
    if not res.sdm and has_sdm_fields(doc):
      res.sdm = True
      res.errors.append(Issue("/stac_extensions", "sdm: fields are present, and stac_extensions names no stac-sdm "
                              f"identifier ({_spec.SDM_1_1_0})", rule="undeclared-extension", expected=_spec.SDM_1_1_0))
    elif not res.sdm:
      res.skipped.append("stac-sdm: the document does not declare the SDM extension and has no sdm: field")
  res.checks += res.schemas

  # STAC core and the other extensions ----
  if core:
    issues, ran, skipped = _core_issues(doc, network)
    res.errors += issues
    res.checks += ran
    res.skipped += skipped
  else:
    res.skipped.append("stac-core: not asked for (core=False)")

  if advice and res.sdm:
    res.advice += advise(doc)

  if level == "conformant":
    from . import _conformance
    base = base_href or href or _self_href(doc)
    _conformance.check_assets(doc, base, res, client=client, max_checksum_bytes=max_checksum_bytes)
  return res


# ---- a tree of documents ----

def walk(root: str | Path, broken: list | None = None) -> Iterable[tuple[Path, dict]]:
  """every STAC document reachable from a root catalog on disk through `child` and `item` links, root first. A link
  to a file that is not there is appended to `broken` as (the linking document, the index of the link, the href)."""
  root = Path(root)
  root = root / "catalog.json" if root.is_dir() else root
  seen, queue = set(), [(root.resolve(), None)]
  while queue:
    p, origin = queue.pop(0)
    if p in seen:
      continue
    if not p.is_file():
      if broken is not None and origin is not None:
        broken.append(origin)
      continue
    seen.add(p)
    doc = read_json(p)
    yield p, doc
    for i, l in enumerate(doc.get("links") or [] if isinstance(doc, dict) else []):
      if isinstance(l, dict) and l.get("rel") in ("child", "item") and isinstance(l.get("href"), str) \
          and not has_scheme(l["href"]):
        queue.append(((p.parent / l["href"]).resolve(), (p, i, l["href"])))


def validate_tree(root: str | Path, level: str = "valid", *, core: bool = True, network: bool = False,
                  advice: bool = True, client=None, engine: str = "auto",
                  max_checksum_bytes: int = MAX_CHECKSUM_BYTES) -> ValidationResult:
  """validate every document of a static catalog on disk (root `catalog.json`, then `child` and `item` links). Each
  issue names its document in `path`, relative to the root folder. At level `conformant` the asset and hosting checks
  go to rashid when it is installed (`engine="auto"`), else to the native set."""
  root = Path(root)
  top = root if root.is_dir() else root.parent
  if not (top / "catalog.json").is_file():
    raise FileNotFoundError(f"no catalog.json in {top}")
  if engine not in ("auto", "rashid", "native"):
    raise ValueError(f"engine {engine!r}: use auto, rashid or native")
  res = ValidationResult(level=level, kind="tree", documents=0)
  use_rashid = level == "conformant" and (engine == "rashid" or (engine == "auto" and have("rashid_core")))
  if use_rashid and engine == "auto":
    from . import _conformance
    old = _conformance.rashid_too_old()
    if old:   # an older rashid is importable: said, and the native checks are run instead
      res.skipped.append(f"rashid: {old}; the native asset checks were run instead")
      use_rashid = False
  broken: list = []
  relative = lambda p: str(p.relative_to(top.resolve())) if p.is_relative_to(top.resolve()) else str(p)
  for p, doc in walk(top, broken):
    rel = relative(p)
    one = validate(doc, "valid" if use_rashid else level, core=core, network=network, advice=advice,
                   base_href=str(p), client=client, max_checksum_bytes=max_checksum_bytes)
    res._extend(one, rel)
    res.documents += 1
  for p, i, href in broken:
    res.errors.append(Issue(pointer("links", i, "href"), f"links to {href}, and there is no such file",
                            rule="broken-link", stage="core", path=relative(p)))
  if use_rashid:
    from . import _conformance
    _conformance.run_rashid(top, res)
  return res
