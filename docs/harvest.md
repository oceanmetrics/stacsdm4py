# Harvest

{% include-markdown "../README.md" start="## Harvest\n" end="## Command line" %}

## Try it without a network

`harvest()` takes the registry as a list too, and an `httpx.Client` to read with. Here the client answers from the
folder that [Get started](get-started.md) published for `https://example.org/sdm`, so the run reads no network:

```python
from pathlib import Path

import httpx
import stacsdm4py as sdm


def answer(request):   # stands for the web server of example.org: /sdm/... is the folder public_html/sdm/...
  path = Path("public_html") / request.url.path.lstrip("/")
  return httpx.Response(200, content=path.read_bytes()) if path.is_file() else httpx.Response(404)


nodes = [{"id": "example-node", "title": "An example SDM node", "url": "https://example.org/sdm/catalog.json",
          "kind": "static", "added": "2026-12-01"}]
res = sdm.harvest(nodes, "federation", client=httpx.Client(transport=httpx.MockTransport(answer)))
print(res["items"], res["nodes"]["example-node"]["counts"])
#> 1 {'valid': 1, 'conformant': 0, 'invalid': 0, 'not_sdm': 0}
print(sorted(p.name for p in Path("federation/ledger").iterdir()))
#> ['catalog.json', 'collections.json', 'items.parquet', 'nodes-status.json']
```

## Read the ledger

`items.parquet` is a plain Parquet file: any reader opens it. `read_ledger()` gives its rows as dicts:

```python
from stacsdm4py.harvest import read_ledger

row = read_ledger("federation")[0]
print(row["node"], row["collection"], row["id"], row["level"], row["canonical"])
#> example-node cod cod valid https://example.org/sdm/cod/items/cod.json
print(row["sdm:method"], row["n_reviews"], row["rating_mean"], row["deprecated"])
#> gam 0 None False
```

Reference: [`stacsdm4py.harvest`](api/harvest.md). From a shell: [`stacsdm harvest`](cli.md#stacsdm-harvest).
