"""the examples of the documentation pages (`docs/`) are real, by the mechanism of the README's (`_examples.py`).

Each page's python blocks run in order, in one namespace, in a copy of the folder that the README's walkthrough
leaves behind (the pages say so: "the folder that Get started leaves"). A block whose first line is `# needs: ...`
is left out of that offline run and is a test of its own, marked as the other tests that need the same thing are;
one that starts with `# not run:` is only compiled.

The `console` blocks of the command-line page are run through `stacsdm4py.cli.main`: the lines after a `$ stacsdm
...` line must be what the command prints (a last line `...` leaves the rest out), and each `--help` text must be
the parser's, whatever the width it is wrapped at."""

from __future__ import annotations

import argparse
import contextlib
import io
import os
import re
import shlex
import shutil

import pytest
from _examples import DOCS, README, needs, not_run, python_blocks, run_block

from stacsdm4py import cli

PAGES = sorted(DOCS.rglob("*.md"))
PYTHON = {p: python_blocks(p) for p in PAGES if python_blocks(p)}

# a block that says `# needs: <key>` gets these marks
NEEDS = {
  "network": [pytest.mark.network],
  "tippecanoe": [pytest.mark.tippecanoe,
                 pytest.mark.skipif(not shutil.which("tippecanoe"), reason="needs the program tippecanoe")],
  "gdalwarp": [pytest.mark.skipif(not shutil.which("gdalwarp"), reason="needs the GDAL program gdalwarp")],
}


def name(page) -> str:
  return page.relative_to(DOCS).as_posix()


MARKED = [pytest.param(page, n, marks=NEEDS[needs(block)], id=f"{name(page)}:{n}:{needs(block)}")
          for page, found in PYTHON.items() for n, block in enumerate(found, 1) if needs(block)]


@pytest.fixture(scope="session")
def started(tmp_path_factory):
  """the folder the README's walkthrough leaves behind: `model_output.tif`, `catalog/`, `public_html/`, `tables/`."""
  folder = tmp_path_factory.mktemp("started")
  here = os.getcwd()
  os.chdir(folder)
  try:
    ns: dict = {}
    for n, block in enumerate(python_blocks(README), 1):
      if not not_run(block):
        run_block(block, ns, f"README.md block {n}")
  finally:
    os.chdir(here)
  return folder


@pytest.fixture
def folder(started, tmp_path, monkeypatch):
  """a fresh copy of that folder, as the working directory."""
  work = tmp_path / "work"
  shutil.copytree(started, work)
  monkeypatch.chdir(work)
  return work


def test_the_pages_have_examples_and_say_which_are_not_run_offline():
  assert len(PYTHON) >= 9 and sum(len(found) for found in PYTHON.values()) >= 30
  assert sorted({needs(block) for found in PYTHON.values() for block in found if needs(block)}) == [
    "gdalwarp", "network", "tippecanoe"]


@pytest.mark.parametrize("page", PYTHON, ids=name)
def test_every_docs_example_runs_offline_and_prints_what_the_page_shows(page, folder):
  ns: dict = {}
  for n, block in enumerate(PYTHON[page], 1):
    label = f"docs/{name(page)} block {n}"
    if needs(block) or not_run(block):
      compile(block, label, "exec")
      continue
    run_block(block, ns, label)


@pytest.mark.parametrize("page, n", MARKED)
def test_the_docs_examples_that_need_the_network_or_a_program(page, n, folder):
  ns: dict = {}
  for k, block in enumerate(PYTHON[page][:n], 1):
    if k == n or not (needs(block) or not_run(block)):
      run_block(block, ns, f"docs/{name(page)} block {k}")


# ---- the command-line page ----

CLI_PAGE = DOCS / "cli.md"


def console_steps() -> list[tuple[list[str], list[str]]]:
  """(argv, the output lines shown) for every `$ stacsdm ...` command of the page, in order."""
  steps = []
  for block in re.findall(r"```console\n(.*?)```", CLI_PAGE.read_text(), flags=re.S):
    command, shown = None, []
    for line in block.splitlines():
      if command is not None and command.endswith("\\"):
        command = command[:-1] + " " + line.strip()
      elif line.startswith("$ "):
        if command is not None:
          steps.append((shlex.split(command), shown))
        command, shown = line[2:], []
      else:
        shown.append(line)
    if command is not None:
      steps.append((shlex.split(command), shown))
  return steps


def run_cli(argv: list[str]) -> tuple[int, list[str]]:
  out = io.StringIO()
  with contextlib.redirect_stdout(out):
    try:
      status = cli.main(argv)
    except SystemExit as e:   # --help and --version leave through argparse
      status = e.code or 0
  return status, out.getvalue().splitlines()


def loose(lines: list[str]) -> str:
  """a help text without its wrapping, and with a short option's value as every Python version prints it
  (3.13 prints `-o, --out OUT` where 3.12 prints `-o OUT, --out OUT`)."""
  return re.sub(r"(-\w) [A-Z_]+, --", r"\1, --", " ".join(" ".join(lines).split()))


def subcommands(parser: argparse.ArgumentParser, path: tuple[str, ...] = ()) -> list[tuple[str, ...]]:
  found = [path]
  for action in parser._actions:
    if isinstance(action, argparse._SubParsersAction):
      for sub, p in action.choices.items():
        found += subcommands(p, (*path, sub))
  return found


def test_the_command_line_page_shows_the_help_of_every_subcommand():
  shown = {tuple(argv[1:-1]) for argv, _ in console_steps() if argv[-1] == "--help"}
  assert shown == set(subcommands(cli.parser())) and len(shown) == 9


def test_every_command_of_the_command_line_page_runs_and_prints_what_the_page_shows(folder, monkeypatch):
  monkeypatch.setenv("COLUMNS", "80")
  steps = console_steps()
  assert len(steps) >= 15 and all(argv[0] == "stacsdm" for argv, _ in steps)
  for argv, shown in steps:
    said = " ".join(argv)
    status, printed = run_cli(argv[1:])
    assert status == 0, f"`{said}` ends with status {status}"
    if argv[-1] == "--help":
      assert loose(printed) == loose(shown), f"the help of `{said}` is not what the page shows"
    elif shown and shown[-1] == "...":
      assert printed[:len(shown) - 1] == shown[:-1] and len(printed) >= len(shown), f"`{said}` prints something else"
    else:
      assert printed == shown, f"`{said}` prints something else than the page shows"
