"""the README's examples are real: every python block is run, in order, in an empty folder, and each `#>` line under
a `print` must be what was printed. A block that starts with `# not run:` is only compiled. The mechanism is in
`tests/_examples.py`; `tests/test_docs.py` applies it to the documentation pages."""

from _examples import README, not_run, python_blocks, run_block


def blocks():
  return python_blocks(README)


def test_the_readme_has_examples_and_says_which_are_not_run():
  found = blocks()
  assert len(found) >= 10 and sum(not_run(b) for b in found) == 2


def test_every_readme_example_runs_and_prints_what_the_readme_shows(tmp_path, monkeypatch):
  monkeypatch.chdir(tmp_path)
  ns: dict = {}
  for n, block in enumerate(blocks(), 1):
    label = f"README.md block {n}"
    if not_run(block):
      compile(block, label, "exec")
      continue
    run_block(block, ns, label)
