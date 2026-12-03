"""the README's examples are real: every python block is run, in order, in an empty folder, and each `#>` line under
a `print` must be what was printed. A block that starts with `# not run:` is only compiled."""

import contextlib
import io
import re
from pathlib import Path

README = Path(__file__).resolve().parents[1] / "README.md"


def blocks():
  return re.findall(r"```python\n(.*?)```", README.read_text(), flags=re.S)


def test_the_readme_has_examples_and_says_which_are_not_run():
  found = blocks()
  assert len(found) >= 10 and sum(b.startswith("# not run:") for b in found) == 2


def test_every_readme_example_runs_and_prints_what_the_readme_shows(tmp_path, monkeypatch):
  monkeypatch.chdir(tmp_path)
  ns: dict = {}
  for n, block in enumerate(blocks(), 1):
    code = compile(block, f"README.md block {n}", "exec")
    if block.startswith("# not run:"):
      continue
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
      exec(code, ns)
    shown = [line[3:] for line in block.splitlines() if line.startswith("#> ")]
    assert out.getvalue().splitlines() == shown, f"README block {n} prints something else than it shows"
