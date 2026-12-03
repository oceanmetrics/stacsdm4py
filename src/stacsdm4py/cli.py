"""the `stacsdm` command: validate, cog, item, publish, harvest, odmap.

    stacsdm validate item.json                       # exit 1 when invalid
    stacsdm validate ./catalog --level conformant
    stacsdm cog model.tif surface.tif
    stacsdm item surface.tif --response-type probability --method gam --source-authority "Example Institute" \\
      --datetime 2019-01-01T00:00:00Z -o item.json
    stacsdm publish ./catalog s3://bucket/sdm --base-url https://example.org/sdm
    stacsdm publish ./catalog/cod hosted            # token from $STACSDM_TOKEN
    stacsdm harvest nodes.json ./federation
    stacsdm odmap check protocol.csv --objective mapping
    stacsdm odmap draft item.json -o odmap.csv
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any


def _print(obj: Any) -> None:
  print(json.dumps(obj, indent=2, ensure_ascii=False, default=str))


def _validate(a) -> int:
  from .validate import validate
  res = validate(a.target, a.level, schema=a.schema, core=not a.no_core, network=a.network, advice=not a.no_advice,
                 engine=a.engine)
  _print(res.to_dict()) if a.json else print(res.summary())
  return 0 if res.ok else 1


def _cog(a) -> int:
  from .convert import to_cog
  out = to_cog(a.src, a.dst, web_mercator=not a.no_web_mercator, resampling=a.resampling, blocksize=a.blocksize)
  _print(out)
  return 0


def _sdm_block(a) -> dict:
  from .describe import check_block, describe
  if a.sdm:
    return check_block(json.loads(Path(a.sdm).read_text()))
  missing = [f"--{k.replace('_', '-')}" for k in ("response_type", "method", "source_authority") if not getattr(a, k)]
  if missing:
    raise SystemExit(f"stacsdm item: give --sdm block.json, or {', '.join(missing)}")
  return describe(a.response_type, a.method, a.source_authority, a.temporal_interval, value_unit=a.value_unit,
                  taxon=a.taxon, predictors=a.predictor or None, climatological=True if a.climatological else None)


def _item(a) -> int:
  from . import assemble
  sdm = _sdm_block(a)
  path = Path(a.file)
  common = dict(id=a.id, href=a.href, datetime=a.datetime, start_datetime=a.start_datetime,
                end_datetime=a.end_datetime, title=a.title, collection=a.collection)
  if path.suffix.lower() in (".tif", ".tiff"):
    item = assemble.item_from_raster(path, sdm, web_mercator=a.web_mercator or None, **common)
  else:
    sk = None
    if a.key:
      from .describe import spatial_key
      sk = spatial_key(a.key, a.scheme, a.resolution, a.key_href)
    item = assemble.item_from_table(path, sdm, spatial_key=sk, bbox=a.bbox, pmtiles=a.pmtiles,
                                    value_column=a.value_column or None, **common)
  text = json.dumps(item, indent=2, ensure_ascii=False) + "\n"
  if a.out:
    Path(a.out).write_text(text)
    print(a.out)
  else:
    sys.stdout.write(text)
  return 0


def _publish(a) -> int:
  from .publish import HostedError, publish
  try:
    out = publish(a.src_dir, a.target, base_url=a.base_url, collection=a.collection, api=a.api, dry_run=a.dry_run,
                  validate_first=not a.no_validate, tries=a.tries, quota_check=not a.no_quota_check)
  except HostedError as e:
    print(f"stacsdm publish: {e}", file=sys.stderr)
    return 2
  if a.ping:
    from .publish import ping_harvester
    out["harvest"] = ping_harvester(a.ping, api=a.api)
  _print(out)
  return 0


def _harvest(a) -> int:
  from .harvest import harvest
  out = harvest(a.nodes_json, a.out_dir, a.state, max_items_per_collection=a.max_items_per_collection,
                level=a.level, network=a.network, redact_contacts=not a.keep_contacts)
  _print(out)
  return 0


def _odmap(a) -> int:
  from . import odmap
  if a.odmap_cmd == "check":
    res = odmap.odmap_check(a.file, a.objective)
    if a.json:
      _print({"objective": res.objective, "required": res.required, "filled": res.filled,
              "completeness": round(res.completeness, 3), "missing": [m["element_id"] for m in res.missing]})
    else:
      print(res.summary())
    return 0
  rows = odmap.odmap_draft(json.loads(Path(a.file).read_text()), a.objective)
  if a.out:
    odmap.odmap_write(rows, a.out)
    print(f"{a.out}: {sum(1 for r in rows if r['value'])} of {len(rows)} elements prefilled")
  else:
    _print([{k: r[k] for k in ("element_id", "section", "subsection", "element", "value")} for r in rows])
  return 0


def parser() -> argparse.ArgumentParser:
  from . import __version__
  ap = argparse.ArgumentParser(prog="stacsdm", description="Species distribution models as STAC (sdm extension).")
  ap.add_argument("--version", action="version", version=f"stacsdm4py {__version__}")
  sub = ap.add_subparsers(dest="cmd", required=True)

  v = sub.add_parser("validate", help="validate a STAC document, a diagnostics bundle or a catalog folder")
  v.add_argument("target", help="a JSON file, a URL, or a catalog folder")
  v.add_argument("--level", choices=["valid", "conformant"], default="valid")
  v.add_argument("--schema", choices=["sdm-1.1.0", "sdm-1.0.0", "diagnostics-1.1.0"], default=None,
                 help="force a bundled schema (default: from stac_extensions)")
  v.add_argument("--engine", choices=["auto", "rashid", "native"], default="auto")
  v.add_argument("--network", action="store_true", help="fetch STAC schemas that are not bundled")
  v.add_argument("--no-core", action="store_true", help="skip STAC core and the other extensions")
  v.add_argument("--no-advice", action="store_true")
  v.add_argument("--json", action="store_true", help="print the result as JSON")
  v.set_defaults(fn=_validate)

  c = sub.add_parser("cog", help="write a raster as a Cloud-Optimized GeoTIFF (and its EPSG:3857 copy)")
  c.add_argument("src")
  c.add_argument("dst")
  c.add_argument("--no-web-mercator", action="store_true", help="do not write <dst stem>_3857.tif")
  c.add_argument("--resampling", choices=["nearest", "mode"], default="nearest", help="overview resampling")
  c.add_argument("--blocksize", type=int, default=512)
  c.set_defaults(fn=_cog)

  i = sub.add_parser("item", help="write a STAC Item around a COG or a Parquet table")
  i.add_argument("file", help="a .tif (COG) or .parquet file")
  i.add_argument("--sdm", help="a JSON file holding the sdm: block (instead of the options below)")
  i.add_argument("--response-type")
  i.add_argument("--method")
  i.add_argument("--source-authority")
  i.add_argument("--temporal-interval", default="static")
  i.add_argument("--value-unit")
  i.add_argument("--taxon", help="scientific name")
  i.add_argument("--predictor", action="append", help="a predictor name (repeat)")
  i.add_argument("--climatological", action="store_true")
  i.add_argument("--id")
  i.add_argument("--href")
  i.add_argument("--title")
  i.add_argument("--collection")
  i.add_argument("--datetime")
  i.add_argument("--start-datetime")
  i.add_argument("--end-datetime")
  i.add_argument("--web-mercator", action="store_true", help="add the <stem>_3857.tif beside the COG")
  i.add_argument("--key", help="keyed table: the identifier column")
  i.add_argument("--scheme", help="keyed table: h3, s2, places, grid, ...")
  i.add_argument("--resolution", type=int)
  i.add_argument("--key-href", help="keyed table: where the geometries live")
  i.add_argument("--value-column", action="append",
                 help="table: the column that holds the value (repeat for further data columns, one asset each)")
  i.add_argument("--bbox", type=float, nargs=4, metavar=("W", "S", "E", "N"))
  i.add_argument("--pmtiles", help="polygons: the PMTiles file for display")
  i.add_argument("-o", "--out", help="write the Item here (default: stdout)")
  i.set_defaults(fn=_item)

  p = sub.add_parser("publish", help="publish a catalog folder to a folder, an object store, a STAC API or 'hosted'")
  p.add_argument("src_dir")
  p.add_argument("target", help="a folder, s3://, r2://, gs://, a STAC API URL, or 'hosted'")
  p.add_argument("--base-url", help="the public URL the tree is served under")
  p.add_argument("--collection", help="hosted: the collection name")
  p.add_argument("--api", help="hosted: the API base URL (default $STACSDM_API)")
  p.add_argument("--ping", metavar="NODE", help="then ask the community harvester to read this node")
  p.add_argument("--tries", type=int, default=3,
                 help="hosted: how often an item is sent while another publish of the account runs (default 3)")
  p.add_argument("--no-quota-check", action="store_true",
                 help="hosted: do not check the sizes against the account first; the API answers")
  p.add_argument("--dry-run", action="store_true")
  p.add_argument("--no-validate", action="store_true")
  p.set_defaults(fn=_publish)

  h = sub.add_parser("harvest", help="read the nodes of a registry and write the ledger")
  h.add_argument("nodes_json")
  h.add_argument("out_dir")
  h.add_argument("--state", help="state file of the conditional requests (default <out_dir>/state.json)")
  h.add_argument("--max-items-per-collection", type=int)
  h.add_argument("--level", choices=["valid", "conformant"], default="valid")
  h.add_argument("--network", action="store_true", help="fetch STAC schemas that are not bundled")
  h.add_argument("--keep-contacts", action="store_true",
                 help="keep the emails and phones of contacts and providers in the ledger's copies (default: left out)")
  h.set_defaults(fn=_harvest)

  o = sub.add_parser("odmap", help="check an ODMAP protocol, or draft one from an Item")
  osub = o.add_subparsers(dest="odmap_cmd", required=True)
  oc = osub.add_parser("check", help="completeness of an ODMAP protocol CSV, as advice")
  oc.add_argument("file")
  oc.add_argument("--objective", choices=["inference", "mapping", "transfer"])
  oc.add_argument("--json", action="store_true")
  od = osub.add_parser("draft", help="an ODMAP protocol prefilled from a STAC Item's fields")
  od.add_argument("file")
  od.add_argument("--objective", choices=["inference", "mapping", "transfer"])
  od.add_argument("-o", "--out", help="write a CSV the ODMAP application imports")
  o.set_defaults(fn=_odmap)
  return ap


def main(argv: list[str] | None = None) -> int:
  a = parser().parse_args(argv)
  try:
    return int(a.fn(a) or 0)
  except (ValueError, FileNotFoundError, NotADirectoryError, RuntimeError, ImportError) as e:
    print(f"stacsdm {a.cmd}: {e}", file=sys.stderr)
    return 2


if __name__ == "__main__":
  sys.exit(main())
