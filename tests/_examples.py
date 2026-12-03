"""how the examples of the README and of the documentation pages are kept real: every fenced python block of a
Markdown file is run, in order, and each `#> ` line under a `print` must be what was printed.

The first line of a block may say otherwise:

- `# not run: <why>`: the block is only compiled (it needs an account, or a registry of real nodes);
- `# needs: network`, `# needs: tippecanoe`, `# needs: gdalwarp`: the block is left out of the offline run and is
  its own test, marked as the tests that need the same thing are (`tests/test_docs.py`).
"""

from __future__ import annotations

import contextlib
import io
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
README = ROOT / "README.md"
DOCS = ROOT / "docs"


def python_blocks(path: Path) -> list[str]:
  return re.findall(r"```python\n(.*?)```", path.read_text(), flags=re.S)


def not_run(block: str) -> bool:
  return block.startswith("# not run:")


def needs(block: str) -> str | None:
  m = re.match(r"# needs: (\w+)", block)
  return m.group(1) if m else None


def run_block(block: str, ns: dict, label: str) -> None:
  """run one block in the namespace `ns` and compare what it prints with its `#> ` lines."""
  code = compile(block, label, "exec")
  out = io.StringIO()
  with contextlib.redirect_stdout(out):
    exec(code, ns)
  shown = [line[3:] for line in block.splitlines() if line.startswith("#> ")]
  assert out.getvalue().splitlines() == shown, f"{label} prints something else than it shows"
