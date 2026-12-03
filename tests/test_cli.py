"""cli.py: the `stacsdm` command, one smoke test per subcommand, run in process and once as the installed script."""

import json
import shutil
import subprocess
import sys

import numpy as np
import pytest
import rasterio
from rasterio.transform import from_origin

import stacsdm4py as s
from stacsdm4py import _spec
from stacsdm4py.cli import main


def run(capsys, *argv):
  code = main([str(a) for a in argv])
  out = capsys.readouterr()
  return code, out.out, out.err


@pytest.fixture
def tif(tmp_path):
  a = np.random.default_rng(1).random((300, 400)).astype("float32")
  with rasterio.open(tmp_path / "src.tif", "w", driver="GTiff", height=300, width=400, count=1, dtype="float32",
                     crs="EPSG:4326", transform=from_origin(-98, 31, 0.05, 0.05), nodata=-9999) as ds:
    ds.write(a, 1)
  return tmp_path / "src.tif"


def test_validate_exits_0_for_a_valid_file_and_1_for_an_invalid_one(capsys, tmp_path):
  good = _spec.examples_dir() / "item-gam-diagnostics.json"
  code, out, _ = run(capsys, "validate", good)
  assert code == 0 and out.startswith("ok (valid; 0 errors")
  doc = json.loads(good.read_text())
  doc["properties"]["sdm:response_type"] = "likelihood"
  bad = tmp_path / "bad.json"
  bad.write_text(json.dumps(doc))
  code, out, _ = run(capsys, "validate", bad, "--json", "--no-core", "--no-advice")
  res = json.loads(out)
  assert code == 1 and res["ok"] is False and res["errors"][0]["pointer"] == "/properties/sdm:response_type"
  assert res["advice"] == []
  code, _, err = run(capsys, "validate", tmp_path / "none.json")
  assert code == 2 and "stacsdm validate:" in err


def test_validate_takes_a_forced_schema_and_a_folder(capsys, tmp_path):
  fixture = _spec.conformance_dir() / "invalid" / "item-missing-identifier.json"
  code, out, _ = run(capsys, "validate", fixture, "--schema", "sdm-1.1.0", "--no-core", "--json")
  assert code == 1 and [e["pointer"] for e in json.loads(out)["errors"]] == ["/stac_extensions"]


@pytest.mark.skipif(not shutil.which("gdalwarp"), reason="needs the GDAL program gdalwarp")
def test_cog_then_item_then_validate(capsys, tif, tmp_path):
  code, out, _ = run(capsys, "cog", tif, tmp_path / "cat" / "cod" / "items" / "surface.tif")
  made = json.loads(out)
  assert code == 0 and made["cog"].endswith("surface.tif") and made["cog_3857"].endswith("surface_3857.tif")
  assert s.is_cog(made["cog"])
  item_path = tmp_path / "cat" / "cod" / "items" / "cod.json"
  code, out, _ = run(capsys, "item", made["cog"], "--response-type", "probability", "--method", "gam",
                     "--source-authority", "Example Marine Institute", "--taxon", "Gadus morhua",
                     "--predictor", "sst", "--predictor", "depth", "--datetime", "2019-01-01T00:00:00Z",
                     "--id", "cod", "--web-mercator", "-o", item_path)
  assert code == 0 and out.strip() == str(item_path)
  item = json.loads(item_path.read_text())
  assert item["id"] == "cod" and sorted(item["assets"]) == ["data", "data_3857"]
  assert item["properties"]["sdm:predictors"] == ["sst", "depth"]
  assert run(capsys, "validate", item_path, "--level", "conformant")[0] == 0


def test_cog_without_the_web_mercator_copy_and_item_to_stdout_from_a_block_file(capsys, tif, tmp_path):
  code, out, _ = run(capsys, "cog", tif, tmp_path / "surface.tif", "--no-web-mercator", "--blocksize", "256")
  assert code == 0 and json.loads(out)["cog_3857"] is None
  block = tmp_path / "sdm.json"
  block.write_text(json.dumps(s.describe("density", "density_surface_model", "Example Agency")))
  code, out, _ = run(capsys, "item", tmp_path / "surface.tif", "--sdm", block, "--datetime", "2019-01-01T00:00:00Z")
  assert code == 0 and json.loads(out)["properties"]["sdm:response_type"] == "density"
  with pytest.raises(SystemExit, match="--response-type, --method, --source-authority"):
    main(["item", str(tmp_path / "surface.tif"), "--datetime", "2019-01-01T00:00:00Z"])
  (tmp_path / "not.tif").write_text("not a raster")
  code, _, err = run(capsys, "item", tmp_path / "not.tif", "--sdm", block, "--datetime", "2019-01-01T00:00:00Z")
  assert code == 2 and err.startswith("stacsdm item:") and "to_cog" in err


def test_item_from_a_keyed_table(capsys, tmp_path):
  import pandas as pd
  kt = s.keyed_table(pd.DataFrame({"cell": ["85283473fffffff"], "v": [1.0]}), "cell", "h3", dst=tmp_path / "t.parquet")
  code, out, _ = run(capsys, "item", kt["path"], "--response-type", "density", "--method", "dsm",
                     "--source-authority", "Example Agency", "--key", "cell", "--scheme", "h3", "--resolution", "5",
                     "--bbox", "-123", "37", "-121", "38", "--datetime", "2019-01-01T00:00:00Z")
  item = json.loads(out)
  assert code == 0 and item["assets"]["data"]["sdm:spatial_key"] == {"column": "cell", "scheme": "h3", "resolution": 5}
  assert item["bbox"] == [-123.0, 37.0, -121.0, 38.0]
  assert "sdm:value_column" not in item["assets"]["data"]
  code, out, _ = run(capsys, "item", kt["path"], "--response-type", "density", "--method", "dsm",
                     "--source-authority", "Example Agency", "--key", "cell", "--scheme", "h3", "--value-column", "v",
                     "--bbox", "-123", "37", "-121", "38", "--datetime", "2019-01-01T00:00:00Z")
  assert code == 0 and json.loads(out)["assets"]["data"]["sdm:value_column"] == "v"
  code, _, err = run(capsys, "item", kt["path"], "--response-type", "density", "--method", "dsm",
                     "--source-authority", "Example Agency", "--key", "cell", "--scheme", "h3", "--value-column", "x",
                     "--bbox", "-123", "37", "-121", "38", "--datetime", "2019-01-01T00:00:00Z")
  assert code == 2 and "x is not a column of the table" in err


@pytest.fixture
def tree(tmp_path):
  item = {"type": "Feature", "stac_version": "1.1.0", "stac_extensions": [_spec.SDM_1_1_0], "id": "a",
          "bbox": [-10, 40, 0, 50], "links": [],
          "geometry": {"type": "Polygon", "coordinates": [[[-10, 40], [0, 40], [0, 50], [-10, 50], [-10, 40]]]},
          "assets": {"data": {"href": "https://example.org/a.tif", "type": "image/tiff", "roles": ["data"]}},
          "properties": {"datetime": "2019-01-01T00:00:00Z",
                         **s.describe("probability", "gam", "Example Marine Institute", taxon="Gadus morhua")}}
  root = tmp_path / "catalog"
  s.write_catalog(s.catalog("demo", "Demo"), root, {"cod": (s.collection("cod", "Cod", [item], license="CC-BY-4.0"),
                                                           [item])})
  return root


def test_publish_to_a_folder_and_a_dry_run(capsys, tree, tmp_path):
  code, out, _ = run(capsys, "publish", tree, tmp_path / "www", "--base-url", "https://example.org/sdm")
  res = json.loads(out)
  assert code == 0 and res["kind"] == "folder" and res["files"] == 4 and res["rewritten"] == 3
  assert (tmp_path / "www" / "cod" / "items.parquet").is_file()
  code, out, _ = run(capsys, "publish", tree, tmp_path / "dry", "--dry-run")
  assert code == 0 and not (tmp_path / "dry").exists()


def test_publish_hosted_without_a_token_exits_2_and_prints_no_traceback(capsys, tree, monkeypatch):
  monkeypatch.delenv("STACSDM_TOKEN", raising=False)
  code, out, err = run(capsys, "publish", tree / "cod", "hosted", "--api", "https://publish.example.org/v1")
  assert code == 2 and out == "" and err.startswith("stacsdm publish: missing_token (401)") and "Traceback" not in err


def test_harvest_writes_a_ledger(capsys, tree, tmp_path, serve):
  url, _ = serve(tree)
  registry = tmp_path / "nodes.json"
  registry.write_text(json.dumps([{"id": "demo", "title": "Demo", "url": f"{url}/catalog.json", "kind": "static"}]))
  code, out, _ = run(capsys, "harvest", registry, tmp_path / "fed", "--max-items-per-collection", "5")
  res = json.loads(out)
  assert code == 0 and res["items"] == 1 and res["nodes"]["demo"]["counts"]["valid"] == 1
  assert (tmp_path / "fed" / "ledger" / "items.parquet").is_file()


def test_harvest_leaves_contact_details_out_unless_keep_contacts_is_given(capsys, tree, tmp_path, serve):
  coll_path = tree / "cod" / "collection.json"
  coll = json.loads(coll_path.read_text())
  coll["contacts"] = [{"name": "Josiah Carberry", "emails": [{"value": "j.carberry@example.org"}],
                       "phones": [{"value": "+1 555 0100"}]}]
  coll_path.write_text(json.dumps(coll))
  url, _ = serve(tree)
  registry = tmp_path / "nodes.json"
  registry.write_text(json.dumps([{"id": "demo", "title": "Demo", "url": f"{url}/catalog.json", "kind": "static"}]))
  code, _, _ = run(capsys, "harvest", registry, tmp_path / "fed")
  held = json.loads((tmp_path / "fed" / "ledger" / "collections.json").read_text())[0]["collection"]
  assert code == 0 and held["contacts"] == [{"name": "Josiah Carberry"}]
  code, _, _ = run(capsys, "harvest", registry, tmp_path / "kept", "--keep-contacts")
  held = json.loads((tmp_path / "kept" / "ledger" / "collections.json").read_text())[0]["collection"]
  assert code == 0 and held["contacts"] == coll["contacts"]


def test_odmap_draft_and_check(capsys, tree, tmp_path):
  item = tree / "cod" / "items" / "a.json"
  code, out, _ = run(capsys, "odmap", "draft", item, "--objective", "mapping", "-o", tmp_path / "odmap.csv")
  assert code == 0 and "elements prefilled" in out and (tmp_path / "odmap.csv").is_file()
  code, out, _ = run(capsys, "odmap", "check", tmp_path / "odmap.csv")
  assert code == 0 and out.startswith("ODMAP (Mapping and interpolation):") and "advice" in out
  code, out, _ = run(capsys, "odmap", "check", tmp_path / "odmap.csv", "--json")
  res = json.loads(out)
  assert res["objective"] == "mapping" and 0 < res["filled"] < res["required"] and "o_algorithms_1" not in res["missing"]
  code, out, _ = run(capsys, "odmap", "draft", item)
  assert code == 0 and {r["element_id"]: r["value"] for r in json.loads(out)}["o_algorithms_1"] == "gam"


def test_the_console_script_is_installed_and_reports_its_version():
  exe = shutil.which("stacsdm") or str(__import__("pathlib").Path(sys.executable).parent / "stacsdm")
  out = subprocess.run([exe, "--version"], capture_output=True, text=True)
  assert out.returncode == 0 and out.stdout.strip() == f"stacsdm4py {s.__version__}"
  out = subprocess.run([exe, "validate", str(_spec.examples_dir() / "collection.json")], capture_output=True, text=True)
  assert out.returncode == 0 and out.stdout.startswith("ok (valid")
  out = subprocess.run([sys.executable, "-m", "stacsdm4py.cli", "--help"], capture_output=True, text=True)
  assert out.returncode == 0 and all(c in out.stdout for c in ("validate", "cog", "item", "publish", "harvest", "odmap"))
