# Command line

The package installs the command `stacsdm`, with one subcommand for each step. A subcommand prints what it did and
ends with status 0; `stacsdm validate` ends with 1 when the document is invalid, and any subcommand with 2 when it
could not run (a missing file, a missing extra, a refusal of the hosted API), with the reason on standard error.

The commands below run in the folder that [Get started](get-started.md) leaves, which holds the raster
`model_output.tif` and the catalog `catalog/`. The test suite runs them, and compares each help text with what the
command prints (`tests/test_docs.py`). A line `...` stands for output that is left out here.

```console
$ stacsdm --version
stacsdm4py 0.2.0
```

```console
$ stacsdm --help
usage: stacsdm [-h] [--version] {validate,cog,item,publish,harvest,odmap} ...

Species distribution models as STAC (sdm extension).

positional arguments:
  {validate,cog,item,publish,harvest,odmap}
    validate            validate a STAC document, a diagnostics bundle or a
                        catalog folder
    cog                 write a raster as a Cloud-Optimized GeoTIFF (and its
                        EPSG:3857 copy)
    item                write a STAC Item around a COG or a Parquet table
    publish             publish a catalog folder to a folder, an object store,
                        a STAC API or 'hosted'
    harvest             read the nodes of a registry and write the ledger
    odmap               check an ODMAP protocol, or draft one from an Item

options:
  -h, --help            show this help message and exit
  --version             show program's version number and exit
```

## stacsdm validate

A JSON file, a URL or a catalog folder: see [Validate](validate.md).

```console
$ stacsdm validate catalog/cod/items/cod.json
ok (valid; 0 errors, 1 advice)
  advice  /assets: no ODMAP or RMMS record: attach one as an asset with role report and sdm:report_standard (stacsdm4py.odmap_draft prefills an ODMAP protocol from this Item)
```

```console
$ stacsdm validate --help
usage: stacsdm validate [-h] [--level {valid,conformant}]
                        [--schema {sdm-1.1.0,sdm-1.0.0,diagnostics-1.1.0}]
                        [--engine {auto,rashid,native}] [--network]
                        [--no-core] [--no-advice] [--json]
                        target

positional arguments:
  target                a JSON file, a URL, or a catalog folder

options:
  -h, --help            show this help message and exit
  --level {valid,conformant}
  --schema {sdm-1.1.0,sdm-1.0.0,diagnostics-1.1.0}
                        force a bundled schema (default: from stac_extensions)
  --engine {auto,rashid,native}
  --network             fetch STAC schemas that are not bundled
  --no-core             skip STAC core and the other extensions
  --no-advice
  --json                print the result as JSON
```

## stacsdm cog

Writes a raster as a COG, and its EPSG:3857 copy unless `--no-web-mercator`: see [Convert](convert.md).

```console
$ stacsdm cog model_output.tif surface.tif --no-web-mercator
{
  "cog": "surface.tif",
  "cog_3857": null,
  "zoom": null,
  "overviews": [
    [
      400,
      300
    ],
    [
      200,
      150
    ]
  ],
  "proj:code": "EPSG:4326"
}
```

```console
$ stacsdm cog --help
usage: stacsdm cog [-h] [--no-web-mercator] [--resampling {nearest,mode}]
                   [--blocksize BLOCKSIZE]
                   src dst

positional arguments:
  src
  dst

options:
  -h, --help            show this help message and exit
  --no-web-mercator     do not write <dst stem>_3857.tif
  --resampling {nearest,mode}
                        overview resampling
  --blocksize BLOCKSIZE
```

## stacsdm item

Writes the Item of a COG or of a Parquet table. The `sdm:` block comes from the options, or from a JSON file given
with `--sdm`: see [Assemble](assemble.md).

```console
$ stacsdm item surface.tif --response-type probability --method gam \
    --source-authority "Example Marine Institute" --taxon "Gadus morhua" \
    --datetime 2019-01-01T00:00:00Z -o item.json
item.json
$ stacsdm validate item.json --no-advice
ok (valid; 0 errors, 0 advice)
$ stacsdm item tables/density.parquet --response-type density --method density_surface_model \
    --source-authority "Example Agency" --taxon "Balaenoptera musculus" \
    --key cell --scheme h3 --resolution 5 --value-column density \
    --bbox -123 37 -121 38 --datetime 2019-07-01T00:00:00Z -o whale.json
whale.json
```

```console
$ stacsdm item --help
usage: stacsdm item [-h] [--sdm SDM] [--response-type RESPONSE_TYPE]
                    [--method METHOD] [--source-authority SOURCE_AUTHORITY]
                    [--temporal-interval TEMPORAL_INTERVAL]
                    [--value-unit VALUE_UNIT] [--taxon TAXON]
                    [--predictor PREDICTOR] [--climatological] [--id ID]
                    [--href HREF] [--title TITLE] [--collection COLLECTION]
                    [--datetime DATETIME] [--start-datetime START_DATETIME]
                    [--end-datetime END_DATETIME] [--web-mercator] [--key KEY]
                    [--scheme SCHEME] [--resolution RESOLUTION]
                    [--key-href KEY_HREF] [--value-column VALUE_COLUMN]
                    [--bbox W S E N] [--pmtiles PMTILES] [-o OUT]
                    file

positional arguments:
  file                  a .tif (COG) or .parquet file

options:
  -h, --help            show this help message and exit
  --sdm SDM             a JSON file holding the sdm: block (instead of the
                        options below)
  --response-type RESPONSE_TYPE
  --method METHOD
  --source-authority SOURCE_AUTHORITY
  --temporal-interval TEMPORAL_INTERVAL
  --value-unit VALUE_UNIT
  --taxon TAXON         scientific name
  --predictor PREDICTOR
                        a predictor name (repeat)
  --climatological
  --id ID
  --href HREF
  --title TITLE
  --collection COLLECTION
  --datetime DATETIME
  --start-datetime START_DATETIME
  --end-datetime END_DATETIME
  --web-mercator        add the <stem>_3857.tif beside the COG
  --key KEY             keyed table: the identifier column
  --scheme SCHEME       keyed table: h3, s2, places, grid, ...
  --resolution RESOLUTION
  --key-href KEY_HREF   keyed table: where the geometries live
  --value-column VALUE_COLUMN
                        table: the column that holds the value (repeat for
                        further data columns, one asset each)
  --bbox W S E N
  --pmtiles PMTILES     polygons: the PMTiles file for display
  -o OUT, --out OUT     write the Item here (default: stdout)
```

## stacsdm publish

Copies a catalog folder to a folder, an object store, a STAC API or the hosted API (`hosted`, with the token in
`$STACSDM_TOKEN`): see [Publish](publish.md).

```console
$ stacsdm publish catalog site/sdm --base-url https://example.org/sdm
{
  "kind": "folder",
  "target": "site/sdm",
  "files": 7,
...
```

```console
$ stacsdm publish --help
usage: stacsdm publish [-h] [--base-url BASE_URL] [--collection COLLECTION]
                       [--api API] [--ping NODE] [--tries TRIES]
                       [--no-quota-check] [--dry-run] [--no-validate]
                       src_dir target

positional arguments:
  src_dir
  target                a folder, s3://, r2://, gs://, a STAC API URL, or
                        'hosted'

options:
  -h, --help            show this help message and exit
  --base-url BASE_URL   the public URL the tree is served under
  --collection COLLECTION
                        hosted: the collection name
  --api API             hosted: the API base URL (default $STACSDM_API)
  --ping NODE           then ask the community harvester to read this node
  --tries TRIES         hosted: how often an item is sent while another
                        publish of the account runs (default 3)
  --no-quota-check      hosted: do not check the sizes against the account
                        first; the API answers
  --dry-run
  --no-validate
```

## stacsdm harvest

`stacsdm harvest nodes.json federation` reads the nodes of the registry `nodes.json` over the network and writes
the ledger under `federation/ledger/`: see [Harvest](harvest.md).

```console
$ stacsdm harvest --help
usage: stacsdm harvest [-h] [--state STATE]
                       [--max-items-per-collection MAX_ITEMS_PER_COLLECTION]
                       [--level {valid,conformant}] [--network]
                       [--keep-contacts]
                       nodes_json out_dir

positional arguments:
  nodes_json
  out_dir

options:
  -h, --help            show this help message and exit
  --state STATE         state file of the conditional requests (default
                        <out_dir>/state.json)
  --max-items-per-collection MAX_ITEMS_PER_COLLECTION
  --level {valid,conformant}
  --network             fetch STAC schemas that are not bundled
  --keep-contacts       keep the emails and phones of contacts and providers
                        in the ledger's copies (default: left out)
```

## stacsdm odmap

Drafts an ODMAP protocol from an Item, and says how complete a protocol is: see [ODMAP and RMMS](odmap-rmms.md).

```console
$ stacsdm odmap draft item.json --objective mapping -o odmap.csv
odmap.csv: 15 of 76 elements prefilled
$ stacsdm odmap check odmap.csv
ODMAP (Mapping and interpolation): 13 of 53 required elements filled (25%), 2 optional
  advice  o_authorship_1: Overview / Authorship / Study title is empty
  advice  o_authorship_3: Overview / Authorship / Contact is empty
  advice  o_authorship_4: Overview / Authorship / Study link is empty
...
```

```console
$ stacsdm odmap --help
usage: stacsdm odmap [-h] {check,draft} ...

positional arguments:
  {check,draft}
    check        completeness of an ODMAP protocol CSV, as advice
    draft        an ODMAP protocol prefilled from a STAC Item's fields

options:
  -h, --help     show this help message and exit
```

```console
$ stacsdm odmap draft --help
usage: stacsdm odmap draft [-h] [--objective {inference,mapping,transfer}]
                           [-o OUT]
                           file

positional arguments:
  file

options:
  -h, --help            show this help message and exit
  --objective {inference,mapping,transfer}
  -o OUT, --out OUT     write a CSV the ODMAP application imports
```

```console
$ stacsdm odmap check --help
usage: stacsdm odmap check [-h] [--objective {inference,mapping,transfer}]
                           [--json]
                           file

positional arguments:
  file

options:
  -h, --help            show this help message and exit
  --objective {inference,mapping,transfer}
  --json
```
