"""a pystac extension class for the SDM extension: `SdmExtension.ext(item)` gives typed properties for every `sdm:`
field on an Item, a Collection, an Asset or an Item Asset Definition, and `SdmExtension.summaries(collection)` the
Collection summaries.

```python
from stacsdm4py import SdmExtension
sdm = SdmExtension.ext(item, add_if_missing=True)
sdm.response_type = "probability"
sdm.taxon = {"scientific_name": "Gadus morhua"}
SdmExtension.ext(item.assets["se"]).uncertainty_type = "se"
```
"""

from __future__ import annotations

from typing import Any, Generic, Iterable, Literal, TypedDict, TypeVar, Union, cast

import pystac
from pystac.extensions.base import ExtensionManagementMixin, PropertiesExtension, SummariesExtension
from pystac.extensions.hooks import ExtensionHooks

from . import _spec

T = TypeVar("T", pystac.Item, pystac.Collection, pystac.Asset, pystac.ItemAssetDefinition)
V = TypeVar("V")

SCHEMA_URI: str = _spec.SDM_1_1_0
SCHEMA_URIS: tuple[str, ...] = tuple(_spec.IDENTIFIERS)
PREFIX: str = "sdm:"

ResponseType = Literal["occurrence", "range", "suitability", "probability", "density", "biomass", "mixed", "richness",
                       "uncertainty"]
TemporalInterval = Literal["static", "annual", "seasonal", "monthly"]
Season = Literal["winter", "spring", "summer", "fall"]
UncertaintyType = Literal["se", "sd", "cv", "ci_lower", "ci_upper", "quantile", "range"]

RESPONSE_TYPES: tuple[str, ...] = ResponseType.__args__       # type: ignore[attr-defined]
TEMPORAL_INTERVALS: tuple[str, ...] = TemporalInterval.__args__   # type: ignore[attr-defined]
SEASONS: tuple[str, ...] = Season.__args__                    # type: ignore[attr-defined]
UNCERTAINTY_TYPES: tuple[str, ...] = UncertaintyType.__args__     # type: ignore[attr-defined]


class Taxon(TypedDict, total=False):
  scientific_name: str
  common_name: str
  authorities: dict[str, Union[int, str]]
  group: str
  redlist_code: str


class Importance(TypedDict, total=False):
  value: float
  metric: str


class Predictor(TypedDict, total=False):
  name: str
  title: str
  description: str
  unit: str
  temporal: Literal["static", "climatology", "dynamic"]
  depth: Union[float, str]
  importance: Importance
  asset: str
  href: str
  variable: str


class Aggregation(TypedDict, total=False):
  method: str
  of: str
  level: str
  group: str
  n_taxa: int


class Metric(TypedDict, total=False):
  name: str
  value: float
  partition: str
  threshold: float


class Evaluation(TypedDict, total=False):
  metrics: list[Metric]
  notes: str


class Area(TypedDict, total=False):
  roles: list[str]
  title: str
  description: str
  scheme: str
  gazetteer: str
  ids: list[Union[str, int]]
  asset: str
  href: str
  citation: str


class Reviewer(TypedDict, total=False):
  name: str
  id: str
  affiliation: str


class Review(TypedDict, total=False):
  reviewer: Reviewer
  date: str
  rating: int
  comment: str
  version: str


class SpatialKey(TypedDict, total=False):
  column: str
  scheme: str
  resolution: int
  href: str


class _Field(Generic[V]):
  """one `sdm:` field as a typed property: reads the wrapped properties (an Asset falls back to its Item's), writes
  them, and removes the key when set to None."""

  def __init__(self, name: str, doc: str):
    self.key = PREFIX + name
    self.__doc__ = doc

  def __get__(self, obj: Any, objtype: Any = None) -> V | None:
    if obj is None:
      return self   # type: ignore[return-value]
    return cast("V | None", obj._get_property(self.key, object))

  def __set__(self, obj: Any, value: V | None) -> None:
    obj._set_property(self.key, value)


# field name -> (python attribute, description); the order of the README tables
FIELDS: dict[str, str] = {
  "response_type": "what the per-cell value represents (closed vocabulary)",
  "value_unit": "unit of the value, e.g. percent, animals_km2, species, unitless",
  "value_range": "nominal [min, max] domain of the value",
  "method": "modeling approach (open vocabulary)",
  "method_detail": "free-text detail about algorithm settings or the merge rule",
  "source_authority": "originating authority or provider (open vocabulary)",
  "derived_from": "identifiers of the contributing datasets of a derived product",
  "predictors": "environmental predictors: Predictor Objects or plain names",
  "env_datetime": "[start, end] vintage of the environmental layers",
  "temporal_interval": "prediction granularity: static, annual, seasonal or monthly",
  "climatological": "true if the interval is a representative recurring period",
  "month": "month 1-12 of the interval",
  "season": "winter, spring, summer or fall",
  "taxon": "the predicted taxon of a single-taxon surface",
  "taxa": "the taxa behind a multi-taxon surface (not together with taxon)",
  "aggregation": "how a multi-taxon value was formed from per-taxon surfaces",
  "evaluation": "summary of model evaluation: metrics and notes",
  "areas": "areas that limit the model: where background was sampled (background), where the output is kept (mask)",
  "reviews": "expert reviews of the surface: reviewer, date, rating 1-5, comment, version; no contact details",
  "sql_template": "parameterized query that retrieves the surface from a backing store",
  "uncertainty_type": "asset: statistic held by an asset with role uncertainty",
  "uncertainty_level": "asset: level of an interval bound (ci_lower, ci_upper) or probability of a quantile, 0-1",
  "of": "asset: key of the asset in the same document that this asset qualifies",
  "value_column": "asset: the one column of a table asset that holds its value",
  "diagnostic": "asset: kind of diagnostic held by an asset with role diagnostic",
  "predictor": "asset: name of the predictor a diagnostic or predictor asset belongs to",
  "report_standard": "asset: reporting standard of an asset with role report (odmap, rmms)",
  "spatial_key": "asset: the identifier column of a table with no geometry column",
  "h3_resolution": "asset: DEPRECATED in favour of spatial_key; H3 resolution 0-15",
}


class SdmExtension(Generic[T], PropertiesExtension, ExtensionManagementMixin[Union[pystac.Item, pystac.Collection]]):
  """the `sdm:` fields of an Item, Collection, Asset or Item Asset Definition. Create one with `SdmExtension.ext`."""

  name: Literal["sdm"] = "sdm"

  response_type = _Field[str]("response_type", FIELDS["response_type"])
  value_unit = _Field[str]("value_unit", FIELDS["value_unit"])
  value_range = _Field[list[float]]("value_range", FIELDS["value_range"])
  method = _Field[str]("method", FIELDS["method"])
  method_detail = _Field[str]("method_detail", FIELDS["method_detail"])
  source_authority = _Field[str]("source_authority", FIELDS["source_authority"])
  derived_from = _Field[list[str]]("derived_from", FIELDS["derived_from"])
  predictors = _Field[list[Union[Predictor, str]]]("predictors", FIELDS["predictors"])
  env_datetime = _Field[list[Union[str, None]]]("env_datetime", FIELDS["env_datetime"])
  temporal_interval = _Field[str]("temporal_interval", FIELDS["temporal_interval"])
  climatological = _Field[bool]("climatological", FIELDS["climatological"])
  month = _Field[int]("month", FIELDS["month"])
  season = _Field[str]("season", FIELDS["season"])
  taxon = _Field[Taxon]("taxon", FIELDS["taxon"])
  taxa = _Field[list[Taxon]]("taxa", FIELDS["taxa"])
  aggregation = _Field[Aggregation]("aggregation", FIELDS["aggregation"])
  evaluation = _Field[Evaluation]("evaluation", FIELDS["evaluation"])
  areas = _Field[list[Area]]("areas", FIELDS["areas"])
  reviews = _Field[list[Review]]("reviews", FIELDS["reviews"])
  sql_template = _Field[str]("sql_template", FIELDS["sql_template"])
  uncertainty_type = _Field[str]("uncertainty_type", FIELDS["uncertainty_type"])
  uncertainty_level = _Field[float]("uncertainty_level", FIELDS["uncertainty_level"])
  of = _Field[str]("of", FIELDS["of"])
  value_column = _Field[str]("value_column", FIELDS["value_column"])
  diagnostic = _Field[str]("diagnostic", FIELDS["diagnostic"])
  predictor = _Field[str]("predictor", FIELDS["predictor"])
  report_standard = _Field[str]("report_standard", FIELDS["report_standard"])
  spatial_key = _Field[SpatialKey]("spatial_key", FIELDS["spatial_key"])
  h3_resolution = _Field[int]("h3_resolution", FIELDS["h3_resolution"])

  def apply(self, **fields: Any) -> "SdmExtension[T]":
    """set several fields by their names without the prefix (`response_type="density"`); an unknown name raises."""
    for k, v in fields.items():
      if k not in FIELDS:
        raise KeyError(f"sdm:{k} is not a field of the SDM extension")
      setattr(self, k, v)
    return self

  def to_dict(self) -> dict[str, Any]:
    """the `sdm:` fields set on this node itself (an Asset's own, not those it inherits from its Item)."""
    return {k: v for k, v in self.properties.items() if k.startswith(PREFIX)}

  @property
  def predictor_names(self) -> list[str]:
    """the names in `sdm:predictors`, whether an entry is a Predictor Object or a plain name."""
    return [p if isinstance(p, str) else p["name"] for p in self.predictors or []]

  @property
  def rating_mean(self) -> float | None:
    """the mean of the ratings in `sdm:reviews`, None when no review holds one."""
    stars = [r["rating"] for r in self.reviews or [] if isinstance(r.get("rating"), int)]
    return sum(stars) / len(stars) if stars else None

  @classmethod
  def get_schema_uri(cls) -> str:
    return SCHEMA_URI

  @classmethod
  def has_extension(cls, obj: Any) -> bool:
    """true when the object names the stac-sdm identifier of a bundled version (1.1.0 or 1.0.0). A download location
    of a schema, or the identifier of a version that was not released, is not one."""
    return obj.stac_extensions is not None and any(u in SCHEMA_URIS for u in obj.stac_extensions)

  @classmethod
  def declared_version(cls, obj: Any) -> str | None:
    """`1.1.0` or `1.0.0`: the version of the identifier the object names, None when it names none."""
    for u in obj.stac_extensions or []:
      if u in _spec.IDENTIFIERS:
        return _spec.IDENTIFIERS[u].removeprefix("sdm-")
    return None

  @classmethod
  def ext(cls, obj: T, add_if_missing: bool = False) -> "SdmExtension[T]":
    """extend an Item, Collection, Asset or Item Asset Definition.

    Raises:
      pystac.ExtensionNotImplemented: the object (or the asset's owner) does not declare the extension and
        `add_if_missing` is false.
      pystac.ExtensionTypeError: another type of object.
    """
    if isinstance(obj, pystac.Collection):
      cls.ensure_has_extension(obj, add_if_missing)
      return cast("SdmExtension[T]", CollectionSdmExtension(obj))
    if isinstance(obj, pystac.Item):
      cls.ensure_has_extension(obj, add_if_missing)
      return cast("SdmExtension[T]", ItemSdmExtension(obj))
    if isinstance(obj, pystac.Asset):
      cls.ensure_owner_has_extension(obj, add_if_missing)
      return cast("SdmExtension[T]", AssetSdmExtension(obj))
    if isinstance(obj, pystac.ItemAssetDefinition):
      cls.ensure_owner_has_extension(obj, add_if_missing)
      return cast("SdmExtension[T]", ItemAssetsSdmExtension(obj))
    raise pystac.ExtensionTypeError(cls._ext_error_message(obj))

  @classmethod
  def summaries(cls, obj: pystac.Collection, add_if_missing: bool = False) -> "SummariesSdmExtension":
    """the `sdm:` fields in the summaries of a Collection."""
    cls.ensure_has_extension(obj, add_if_missing)
    return SummariesSdmExtension(obj)


class ItemSdmExtension(SdmExtension[pystac.Item]):
  """the `sdm:` fields in the properties of an Item."""

  def __init__(self, item: pystac.Item):
    self.item = item
    self.properties = item.properties

  def __repr__(self) -> str:
    return f"<ItemSdmExtension Item id={self.item.id}>"


class CollectionSdmExtension(SdmExtension[pystac.Collection]):
  """the top-level `sdm:` fields of a Collection."""

  def __init__(self, collection: pystac.Collection):
    self.collection = collection
    self.properties = collection.extra_fields

  def __repr__(self) -> str:
    return f"<CollectionSdmExtension Collection id={self.collection.id}>"


class AssetSdmExtension(SdmExtension[pystac.Asset]):
  """the `sdm:` fields of an Asset; a field the Asset does not set is read from the properties of its Item."""

  additional_read_properties: Iterable[dict[str, Any]] | None

  def __init__(self, asset: pystac.Asset):
    self.asset_href = asset.href
    self.properties = asset.extra_fields
    self.additional_read_properties = [asset.owner.properties] if isinstance(asset.owner, pystac.Item) else None

  def __repr__(self) -> str:
    return f"<AssetSdmExtension Asset href={self.asset_href}>"


class ItemAssetsSdmExtension(SdmExtension[pystac.ItemAssetDefinition]):
  """the `sdm:` fields of an Item Asset Definition of a Collection."""

  def __init__(self, item_asset: pystac.ItemAssetDefinition):
    self.asset_defn = item_asset
    self.properties = item_asset.properties

  def __repr__(self) -> str:
    return "<ItemAssetsSdmExtension>"


class SummariesSdmExtension(SummariesExtension):
  """the `sdm:` fields in Collection summaries: each a list of the values that occur in the Items."""

  def get(self, name: str) -> list[Any] | None:
    """the summary of `sdm:<name>`."""
    return self.summaries.get_list(PREFIX + name)

  def set(self, name: str, values: list[Any] | None) -> None:
    """set, or with None remove, the summary of `sdm:<name>`."""
    if name not in FIELDS:
      raise KeyError(f"sdm:{name} is not a field of the SDM extension")
    self._set_summary(PREFIX + name, values)

  @property
  def response_type(self) -> list[str] | None:
    return self.get("response_type")

  @response_type.setter
  def response_type(self, v: list[str] | None) -> None:
    self.set("response_type", v)

  @property
  def method(self) -> list[str] | None:
    return self.get("method")

  @method.setter
  def method(self, v: list[str] | None) -> None:
    self.set("method", v)

  @property
  def source_authority(self) -> list[str] | None:
    return self.get("source_authority")

  @source_authority.setter
  def source_authority(self, v: list[str] | None) -> None:
    self.set("source_authority", v)

  @property
  def temporal_interval(self) -> list[str] | None:
    return self.get("temporal_interval")

  @temporal_interval.setter
  def temporal_interval(self, v: list[str] | None) -> None:
    self.set("temporal_interval", v)


class SdmExtensionHooks(ExtensionHooks):
  """migration hooks: with these registered (`register_hooks()`), pystac rewrites a 1.0.0 identifier to the 1.1.0
  one when it reads a document with `migrate=True`. 1.1.0 is additive, so the fields need no change."""
  schema_uri: str = SCHEMA_URI
  prev_extension_ids = {_spec.SDM_1_0_0, _spec.SDM_1_0_0_ALIAS}
  stac_object_types = {pystac.STACObjectType.COLLECTION, pystac.STACObjectType.ITEM}


SDM_EXTENSION_HOOKS: ExtensionHooks = SdmExtensionHooks()


def register_hooks() -> None:
  """opt in to the 1.0.0 -> 1.1.0 identifier migration when pystac reads documents (not done on import: reading a
  document should not change the identifier it names unless asked)."""
  pystac.EXTENSION_HOOKS.add_extension_hooks(SDM_EXTENSION_HOOKS)
