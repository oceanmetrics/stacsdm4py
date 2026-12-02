#!/usr/bin/env python
"""copy the schemas, conformance fixtures, examples and ODMAP crosswalk from a checkout of the stac-sdm specification
into `src/stacsdm4py/schemas/`.

  uv run python scripts/sync_spec.py            # from ../stac-sdm
  uv run python scripts/sync_spec.py --check    # exit 1 and list the differences, write nothing
  uv run python scripts/sync_spec.py --spec /path/to/stac-sdm
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

from stacsdm4py import _spec

DEFAULT_SPEC = Path(__file__).resolve().parents[2] / "stac-sdm"


def _git(spec: Path, *args: str) -> str | None:
  r = subprocess.run(["git", "-C", str(spec), *args], capture_output=True, text=True)
  return r.stdout.strip() if r.returncode == 0 else None


def main(argv: list[str] | None = None) -> int:
  ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
  ap.add_argument("--spec", type=Path, default=DEFAULT_SPEC, help="checkout of the specification (default ../stac-sdm)")
  ap.add_argument("--check", action="store_true", help="only report differences")
  args = ap.parse_args(argv)
  if not args.spec.is_dir():
    print(f"no checkout at {args.spec}", file=sys.stderr)
    return 2
  if args.check:
    diff = _spec.diff_with(args.spec)
    print("\n".join(diff) if diff else "in sync")
    return 1 if diff else 0
  source = {"repository": "oceanmetrics/stac-sdm", "branch": _git(args.spec, "rev-parse", "--abbrev-ref", "HEAD"),
            "commit": _git(args.spec, "rev-parse", "HEAD"),
            "dirty": bool(_git(args.spec, "status", "--porcelain"))}
  written = _spec.sync_from(args.spec, source)
  print(f"vendored {len(written)} files from {args.spec} ({source['branch']} @ {(source['commit'] or '')[:7]})")
  return 0


if __name__ == "__main__":
  sys.exit(main())
