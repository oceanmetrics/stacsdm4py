"""shared fixtures: the sibling checkout of the specification, synthetic rasters and tables, a local HTTP server that
honours Range and conditional requests."""

from __future__ import annotations

import functools
import http.server
import os
import threading
from email.utils import formatdate
from pathlib import Path

import pytest

SPEC_SIBLING = Path(__file__).resolve().parents[2] / "stac-sdm"


@pytest.fixture(scope="session")
def spec_sibling() -> Path:
  if not (SPEC_SIBLING / "json-schema" / "schema.json").is_file():
    pytest.skip(f"no checkout of the specification at {SPEC_SIBLING}")
  return SPEC_SIBLING


class RangeHandler(http.server.SimpleHTTPRequestHandler):
  """static files with what an object store gives: `Range` (206 + Content-Range), `ETag` / `If-None-Match` (304) and
  `Last-Modified`. The class attribute `ranges = False` makes it ignore Range, like a plain web server; `log` records
  (method, path, status)."""
  ranges = True
  log: list = []

  def log_message(self, *args):
    pass

  def _etag(self, path: str) -> str:
    st = os.stat(path)
    return f'"{st.st_mtime_ns:x}-{st.st_size:x}"'

  def do_GET(self):
    path = self.translate_path(self.path)
    if not os.path.isfile(path):
      self.log.append(("GET", self.path, 404))
      return self.send_error(404)
    etag, size = self._etag(path), os.path.getsize(path)
    if self.headers.get("If-None-Match") == etag:
      self.log.append(("GET", self.path, 304))
      self.send_response(304)
      self.send_header("ETag", etag)
      self.end_headers()
      return
    start, end, status = 0, size - 1, 200
    rng = self.headers.get("Range")
    if self.ranges and rng and rng.startswith("bytes="):
      a, _, b = rng[6:].partition("-")
      start = int(a) if a else max(0, size - int(b))
      end = min(int(b), size - 1) if a and b else size - 1
      status = 206
    self.log.append(("GET", self.path, status))
    self.send_response(status)
    self.send_header("Content-Type", self.guess_type(path))
    self.send_header("Content-Length", str(end - start + 1))
    self.send_header("ETag", etag)
    self.send_header("Last-Modified", formatdate(os.path.getmtime(path), usegmt=True))
    self.send_header("Accept-Ranges", "bytes" if self.ranges else "none")
    if status == 206:
      self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
    self.end_headers()
    with open(path, "rb") as f:
      f.seek(start)
      try:
        self.wfile.write(f.read(end - start + 1))
      except (BrokenPipeError, ConnectionResetError):   # a client that asked for a range and got the whole file
        pass


@pytest.fixture
def serve():
  """`serve(folder, ranges=True)` -> (base URL without a final slash, the handler class, whose `log` lists requests);
  the servers stop at teardown."""
  servers = []

  def start(folder, ranges: bool = True):
    handler = type("Handler", (RangeHandler,), {"ranges": ranges, "log": []})
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(handler, directory=str(folder)))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    servers.append(srv)
    return f"http://127.0.0.1:{srv.server_address[1]}", handler

  yield start
  for s in servers:
    s.shutdown()
    s.server_close()
