# Describe

`describe()` builds the `sdm:` block: the fields that say what a surface is (what its values mean, how the model was
made, by whom and for which taxon). The block is a plain dict, checked against the bundled schema as it is built, so
a wrong value fails here with the field named ([Get started](get-started.md) shows one). It goes into the properties
of an Item or to the top level of a Collection.

The four required fields are positional: response type, method, source authority and temporal interval (`static`
unless given). The others are keywords named as in the
[specification](https://oceanmetrics.io/stac-sdm/), without the prefix.

## Several taxa in one surface

A surface that sums or counts over taxa lists them in `taxa` and says how they were combined:

```python
import stacsdm4py as sdm

block = sdm.describe(
  "richness", "stacked_sdm", "Example Marine Institute", "annual",
  taxa=["Gadus morhua", sdm.taxon("Melanogrammus aeglefinus", "haddock", worms=126437)],
  aggregation=sdm.aggregation("sum", of="probability", level="species", n_taxa=2),
  value_unit="species", value_range=[0, 2])
print(block["sdm:temporal_interval"], block["sdm:aggregation"])
#> annual {'method': 'sum', 'of': 'probability', 'level': 'species', 'n_taxa': 2}
print(block["sdm:taxa"])
#> [{'scientific_name': 'Gadus morhua'}, {'scientific_name': 'Melanogrammus aeglefinus', 'common_name': 'haddock', 'authorities': {'worms': 126437}}]
```

## Predictors and evaluation

A predictor is a name, or an object from `predictor()` that also holds its unit, how it varies in time and how much
it mattered. Metrics say on which data they were computed (`partition`):

```python
depth = sdm.predictor("depth", title="Bottom depth", unit="m", temporal="static",
                      importance=0.62, importance_metric="permutation")
print(depth)
#> {'name': 'depth', 'title': 'Bottom depth', 'unit': 'm', 'temporal': 'static', 'importance': {'value': 0.62, 'metric': 'permutation'}}
scores = sdm.evaluation([sdm.metric("auc", 0.88, "cv"), sdm.metric("tss", 0.61, "cv", threshold=0.4)],
                        notes="5-fold spatial block cross-validation")
block = sdm.describe("probability", "gam", "Example Marine Institute", predictors=[depth, "sst"], evaluation=scores)
print([m["name"] for m in block["sdm:evaluation"]["metrics"]])
#> ['auc', 'tss']
```

## Fields of one asset

Some fields belong to an asset, not to the Item: what statistic an uncertainty asset holds and of which asset, what
a diagnostic shows, which standard a report follows. `describe_asset()` builds those; none is required there.

```python
print(sdm.describe_asset(uncertainty_type="ci_lower", of="data", uncertainty_level=0.95))
#> {'sdm:uncertainty_type': 'ci_lower', 'sdm:uncertainty_level': 0.95, 'sdm:of': 'data'}
try:
  sdm.describe_asset(uncertainty_type="p95")
except sdm.DescribeError as e:
  print(e)
#> /sdm:uncertainty_type: 'p95' is not one of se, sd, cv, ci_lower, ci_upper, quantile, range
```

## An older version of the specification

`version="1.0.0"` checks the block against the 1.0.0 schema, which has plain predictor names only:

```python
try:
  sdm.describe("probability", "gam", "Example Marine Institute", version="1.0.0",
               predictors=[sdm.predictor("depth", unit="m")])
except sdm.DescribeError as e:
  print(e)
#> /sdm:predictors/0: {'name': 'depth', 'unit': 'm'} is not of type 'string'
```

## From the record a modeling tool leaves

`from_enmeval()` reads the results table of an ENMeval tuning run (a CSV path, a pandas DataFrame or a list of row
dicts) and describes the model with the lowest `delta.AICc`, or the row named by `tune_args`:

```python
results = [
  {"tune.args": "fc.L_rm.1", "fc": "L", "rm": 1, "auc.train": 0.81, "auc.val.avg": 0.78, "delta.AICc": 4.2},
  {"tune.args": "fc.LQ_rm.2", "fc": "LQ", "rm": 2, "auc.train": 0.86, "auc.val.avg": 0.83, "delta.AICc": 0.0}]
block = sdm.from_enmeval(results, "suitability", "Example Marine Institute", taxon="Gadus morhua")
print(block["sdm:method"], "|", block["sdm:method_detail"])
#> maxent | ENMeval fc.LQ_rm.2; feature classes LQ; regularization multiplier 2; selected by delta.AICc among 2 models
print(block["sdm:evaluation"]["metrics"])
#> [{'name': 'auc', 'value': 0.86, 'partition': 'train'}, {'name': 'auc', 'value': 0.83, 'partition': 'cv'}]
```

`from_rmms()` and `from_odmap()` do the same for a Range Model Metadata record and an ODMAP protocol:
see [ODMAP and RMMS](odmap-rmms.md).

## With pystac

`SdmExtension` reads and writes the same fields on pystac objects: an Item, a Collection, an Asset (which falls back
to its Item's fields) and a Collection's summaries. Here on the Item that Get started wrote:

```python
import pystac
from stacsdm4py import SdmExtension

obj = pystac.Item.from_file("catalog/cod/items/cod.json")
ext = SdmExtension.ext(obj)
print(ext.response_type, ext.taxon["scientific_name"], ext.predictor_names)
#> probability Gadus morhua ['depth', 'sst']

asset = SdmExtension.ext(obj.assets["diagnostics"])
print(asset.diagnostic, asset.response_type, asset.to_dict())
#> bundle probability {'sdm:diagnostic': 'bundle'}

ext.apply(method_detail="thin plate splines, k=5")
print(obj.properties["sdm:method_detail"])
#> thin plate splines, k=5

coll = pystac.Collection.from_file("catalog/cod/collection.json")
print(SdmExtension.summaries(coll).method)
#> ['gam']
```

Reference: [`stacsdm4py.describe`](api/describe.md), [`stacsdm4py.extension`](api/extension.md).
