"""the vendored copy of the stac-sdm specification: schemas, conformance fixtures, examples and the ODMAP crosswalk.

The files under `stacsdm4py/schemas/` mirror the layout of the specification repository (`json-schema/`,
`conformance/`, `examples/`, `docs/odmap-crosswalk.csv`) and are copied from a sibling checkout by
`scripts/sync_spec.py`; nothing here is edited by hand. `diff_with(spec_dir)` says how the copy differs from a checkout.
"""

from __future__ import annotations

import filecmp
import json
import shutil
from functools import lru_cache
from pathlib import Path
from typing import Any

SPEC_DIR = Path(__file__).resolve().parent / "schemas"

SDM_1_1_0 = "https://oceanmetrics.io/stac-sdm/v1.1.0/schema.json"
SDM_1_0_0 = "https://marinesensitivity.github.io/stac-sdm/v1.0.0/schema.json"
SDM_1_0_0_ALIAS = "https://oceanmetrics.io/stac-sdm/v1.0.0/schema.json"
DIAGNOSTICS_1_1_0 = "https://oceanmetrics.io/stac-sdm/v1.1.0/diagnostics.json"

LATEST = "sdm-1.1.0"

# schema key -> (identifier, path under SPEC_DIR); the keys are those of conformance/manifest.json
SCHEMAS: dict[str, tuple[str, str]] = {
  "sdm-1.1.0":         (SDM_1_1_0, "json-schema/schema.json"),
  "sdm-1.0.0":         (SDM_1_0_0, "json-schema/v1.0.0/schema.json"),
  "diagnostics-1.1.0": (DIAGNOSTICS_1_1_0, "json-schema/diagnostics.json"),
}

# every identifier a document may name in `stac_extensions`, and the schema it is judged by. A stac-sdm identifier
# that is not here (an unreleased version) selects no schema: such a document is invalid, never judged by another
# version.
IDENTIFIERS: dict[str, str] = {
  SDM_1_1_0: "sdm-1.1.0",
  SDM_1_0_0: "sdm-1.0.0",
}

# where a copy of a schema can be downloaded, which is not an identifier: a document naming one is judged by that
# schema, whose own `stac_extensions` rule it then fails
DOWNLOAD_LOCATIONS: dict[str, str] = {
  SDM_1_0_0_ALIAS: "sdm-1.0.0",
}

# what the sync copies: (path in the spec repository, kind)
VENDORED = [
  ("json-schema/schema.json", "file"),
  ("json-schema/diagnostics.json", "file"),
  ("json-schema/v1.0.0/schema.json", "file"),
  ("conformance", "dir"),
  ("examples", "dir"),
  ("docs/odmap-crosswalk.csv", "file"),
  ("LICENSE", "file"),
]


@lru_cache(maxsize=None)
def schema(key: str) -> dict[str, Any]:
  """the bundled JSON Schema named by a manifest key (`sdm-1.1.0`, `sdm-1.0.0`, `diagnostics-1.1.0`)."""
  if key not in SCHEMAS:
    raise KeyError(f"unknown schema {key!r}; bundled: {sorted(SCHEMAS)}")
  return json.loads((SPEC_DIR / SCHEMAS[key][1]).read_text())


def identifier(key: str) -> str:
  """the identifier URL of a bundled schema."""
  return SCHEMAS[key][0]


def manifest() -> dict[str, Any]:
  """the vendored `conformance/manifest.json`."""
  return json.loads((SPEC_DIR / "conformance" / "manifest.json").read_text())


def conformance_dir() -> Path:
  return SPEC_DIR / "conformance"


def examples_dir() -> Path:
  return SPEC_DIR / "examples"


def crosswalk_path() -> Path:
  return SPEC_DIR / "docs" / "odmap-crosswalk.csv"


# ---- sync with a checkout of the specification ----

def _files(root: Path, rel: str, kind: str) -> list[str]:
  if kind == "file":
    return [rel]
  base = root / rel
  return sorted(str(p.relative_to(root)) for p in base.rglob("*") if p.is_file() and p.name != ".DS_Store")


def diff_with(spec_dir: str | Path) -> list[str]:
  """how the vendored copy differs from the checkout at `spec_dir`: one line per file that is missing on either side
  or whose bytes differ (empty = in sync)."""
  spec_dir = Path(spec_dir)
  out = []
  for rel, kind in VENDORED:
    theirs = set(_files(spec_dir, rel, kind)) if (spec_dir / rel).exists() else set()
    ours = set(_files(SPEC_DIR, rel, kind)) if (SPEC_DIR / rel).exists() else set()
    out += [f"{f}: in the specification, not vendored" for f in sorted(theirs - ours)]
    out += [f"{f}: vendored, not in the specification" for f in sorted(ours - theirs)]
    out += [f"{f}: differs" for f in sorted(theirs & ours)
            if not filecmp.cmp(spec_dir / f, SPEC_DIR / f, shallow=False)]
  return out


def sync_from(spec_dir: str | Path, source: dict[str, Any] | None = None) -> list[str]:
  """replace the vendored copy with the files of the checkout at `spec_dir`; returns the files written. `source`
  (e.g. the commit and branch) is recorded in `schemas/SOURCE.json`."""
  spec_dir = Path(spec_dir)
  if not (spec_dir / "json-schema" / "schema.json").is_file():
    raise FileNotFoundError(f"{spec_dir} is not a checkout of the stac-sdm specification")
  written = []
  for rel, kind in VENDORED:
    dst = SPEC_DIR / rel
    if kind == "dir" and dst.exists():
      shutil.rmtree(dst)
    for f in _files(spec_dir, rel, kind):
      (SPEC_DIR / f).parent.mkdir(parents=True, exist_ok=True)
      shutil.copyfile(spec_dir / f, SPEC_DIR / f)
      written.append(f)
  if source is not None:
    (SPEC_DIR / "SOURCE.json").write_text(json.dumps(source, indent=2) + "\n")
  schema.cache_clear()
  return written
