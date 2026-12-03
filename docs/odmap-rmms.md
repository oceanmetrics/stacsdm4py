# ODMAP and RMMS

The `sdm:` fields are a summary. The full account of how a model was made belongs in a reporting protocol, attached
to the Item as an asset with role `report`: an [ODMAP](https://doi.org/10.1111/ecog.04960) protocol or a Range
Modeling Metadata Standards (RMMS) record. This package reads both, and drafts an ODMAP protocol from an Item.

The ODMAP functions follow the specification's
[crosswalk](https://github.com/oceanmetrics/stac-sdm/blob/main/docs/odmap-crosswalk.md), which maps each ODMAP
element to the STAC fields that answer it. The ODMAP dictionary itself (GPL-3) is not in the package: a protocol is
read from your file.

The examples run in the folder that [Get started](get-started.md) leaves, which holds the Item
`catalog/cod/items/cod.json`.

## Draft a protocol from an Item

`odmap_draft()` returns one row per ODMAP element asked for under the objective, with `value` filled where the
Item says something about it:

```python
import json

import stacsdm4py as sdm

item = json.load(open("catalog/cod/items/cod.json"))
rows = sdm.odmap_draft(item, objective="mapping")
print(len(rows), sum(1 for r in rows if r["value"]))
#> 76 28
for r in rows:
  if r["element_id"] in ("o_taxon_1", "o_algorithms_1", "a_perform_2"):
    print(r["section"], "|", r["element"], "|", r["value"], "|", r["source"])
#> Overview | Focal Taxon | Gadus morhua (Atlantic cod) | direct
#> Overview | Modelling techniques | gam | direct
#> Assessment | Performance on validation data | auc = 0.88 (partition cv) | direct
```

`source` is the crosswalk's match for the element. Where one field answers a `direct` element the value is that
field's value; otherwise each part is labelled with the field it comes from. A prefilled value is a start for the
author, not the finished answer.

## Write it, check it, attach it

`odmap_write()` writes the CSV that the ODMAP application imports. `odmap_check()` says how complete a protocol is,
as advice, and lists the elements still empty:

```python
sdm.odmap_write(rows, "catalog/cod/items/odmap.csv")
check = sdm.odmap_check("catalog/cod/items/odmap.csv")
print(check.objective, check.filled, check.required, check.complete)
#> mapping 23 53 False
print([m["element"] for m in check.missing[:3]])
#> ['Study title', 'Contact', 'Study link']
```

Attached as an asset with role `report`, it answers the advice that `validate()` gives on an Item without one:

```python
print([a.rule for a in sdm.validate(item).advice])
#> ['report']
item["assets"]["odmap"] = {"href": "./odmap.csv", "type": "text/csv", "roles": ["report"],
                           "title": "ODMAP protocol", **sdm.describe_asset(report_standard="odmap")}
print([a.rule for a in sdm.validate(item).advice])
#> []
```

## From a protocol to the `sdm:` block

`from_odmap()` goes the other way, for a protocol an author filled in. ODMAP answers are free text, so only the
elements the crosswalk maps one to one are read. The response type is not among them and must be given:

```python
import csv

with open("protocol.csv", "w", newline="") as f:
  csv.writer(f).writerows([
    ["section", "subsection", "element", "Value"],
    ["Overview", "Authorship", "Author names", "Example Marine Institute"],
    ["Overview", "Focal Taxon", "Focal Taxon", "Gadus morhua"],
    ["Overview", "Algorithms", "Modelling techniques", "GAM"],
    ["Data", "Predictor variables", "Predictor variables", "depth, sst"],
    ["Prediction", "Prediction output", "Prediction unit", "probability"]])
print(sdm.from_odmap("protocol.csv", response_type="probability"))
#> {'sdm:response_type': 'probability', 'sdm:value_unit': 'probability', 'sdm:method': 'gam', 'sdm:source_authority': 'Example Marine Institute', 'sdm:predictors': ['depth', 'sst'], 'sdm:temporal_interval': 'static', 'sdm:taxon': {'scientific_name': 'Gadus morhua'}}
```

## From an RMMS record

`from_rmms()` takes the nested record of the R package `rangeModelMetadata`, as a dict or as the path of its JSON:

```python
record = {
  "authorship": {"names": ["Example Marine Institute"]},
  "data": {"occurrence": {"taxon": "Gadus morhua"},
           "environment": {"variableNames": ["depth", "sst"], "yearMin": 2000, "yearMax": 2019}},
  "model": {"algorithms": "maxnet", "algorithm": {"maxnet": {"featureSet": "LQ", "regularizationMultiplierSet": 2}}},
  "prediction": {"continuous": {"units": "relative occurrence rate", "minVal": 0, "maxVal": 1}},
  "assessment": {"testingDataStats": {"AUC": 0.83}}}
block = sdm.from_rmms(record)
print(block["sdm:method"], "|", block["sdm:method_detail"], "|", block["sdm:response_type"])
#> maxent | maxnet: featureSet=LQ, regularizationMultiplierSet=2 | suitability
print(block["sdm:env_datetime"], block["sdm:evaluation"])
#> ['2000-01-01T00:00:00Z', '2019-12-31T23:59:59Z'] {'metrics': [{'name': 'auc', 'value': 0.83, 'partition': 'validation'}]}
```

The record itself is attached like the ODMAP protocol, with `describe_asset(report_standard="rmms")`.

Reference: [`stacsdm4py.odmap`](api/odmap.md); `from_odmap` and `from_rmms` in
[`stacsdm4py.describe`](api/describe.md). From a shell: [`stacsdm odmap`](cli.md#stacsdm-odmap).
