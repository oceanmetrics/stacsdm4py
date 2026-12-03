# Areas and expert reviews

Two fields that are new in stac-sdm 1.1.0; a document that names 1.0.0 cannot hold them. In the first example,
`sdm` is the package (`import stacsdm4py as sdm`) and `item` is the Item built in [Get started](get-started.md).

{% include-markdown "../README.md" start="### Areas and expert reviews\n" end="A STAC record is public, so" %}

A STAC record is public, so a review holds no contact detail. `review()` refuses an `@` in a reviewer's name, id or
affiliation where it is given, and the specification's schema rejects it: name the reviewer by an ORCID iD or by a
URL the publisher issues.

{% include-markdown "../README.md" start="keep the contact details out of the public record\n```\n" end="## Validate" %}

## An area that is only described

An area with a title and a scheme is valid, yet a client cannot draw it. `validate()` says so as advice, here on the
Item that Get started wrote:

```python
import json

import stacsdm4py as sdm

item = json.load(open("catalog/cod/items/cod.json"))
sdm.add_area(item, sdm.area("background", title="A 200 km buffer around the records", scheme="buffer"))
res = sdm.validate(item)
print(res.ok, [(a.pointer, a.message) for a in res.advice if a.rule == "area-geometry"])
#> True [('/properties/sdm:areas/0', 'the area gives no geometry a client can fetch: give gazetteer with ids (preferred), or asset, or href')]
```

## Reviews of several versions

A review is added and never replaced: one of an earlier version stays, marked by its `version`. The mean rating is
over all of them, here read through the pystac extension:

```python
import pystac
from stacsdm4py import SdmExtension

sdm.add_review(item, sdm.review(sdm.reviewer(id="https://example.org/reviewers/r-0042"), "2026-11-20",
                                rating=3, comment="Too far north in winter.", version="7"))
sdm.add_review(item, sdm.review(sdm.reviewer("Josiah Carberry", id="https://orcid.org/0000-0002-1825-0097"),
                                "2026-12-01", rating=5, version="8"))
ext = SdmExtension.ext(pystac.Item.from_dict(item, migrate=False))
print(len(ext.reviews), ext.rating_mean, [r["version"] for r in ext.reviews])
#> 2 4.0 ['7', '8']
```

A harvested ledger holds the same two numbers for each Item, in the columns `n_reviews` and `rating_mean`
([Harvest](harvest.md)). An ODMAP draft answers its background data, post-processing and expert judgement
elements from these fields ([ODMAP and RMMS](odmap-rmms.md)).

Reference: `area`, `reviewer`, `review`, `add_area` and `add_review` in [`stacsdm4py.describe`](api/describe.md).
