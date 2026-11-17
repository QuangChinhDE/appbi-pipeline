"""Run the compiled OpenAI Ads manifest on the real declarative runner.

A local HTTP server plays the Ads API from the published contract, and the
pinned `airbyte/source-declarative-manifest` image runs `check`, `discover`
and `read` against it exactly as a pipeline would -- the manifest is injected
through the config, the same way the product injects it. Only `url_base` is
pointed at the mock; nothing in this harness can reach api.ads.openai.com.

The fake key is a fixed string that is never a real credential.
"""

from __future__ import annotations

import copy
import json
import os
import shutil
import subprocess
import tempfile
import threading
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable
from urllib.parse import parse_qs, urlsplit

from app.connectors.base_vn._shared import RUNNER_REPOSITORY, RUNNER_VERSION
from app.connectors.openai_ads import compile_manifest

IMAGE = f"{RUNNER_REPOSITORY}:{RUNNER_VERSION}"
FAKE_KEY = "test-openai-ads-key-not-real"


def runner_available() -> bool:
    if os.environ.get("RUN_CONNECTOR_RUNNER_TESTS") != "1" or not shutil.which("docker"):
        return False
    probe = subprocess.run(["docker", "image", "inspect", IMAGE],
                           capture_output=True, text=True)
    return probe.returncode == 0


@dataclass
class Seen:
    method: str
    path: str
    query: dict[str, list[str]]
    auth: str


Route = Callable[[str, dict[str, list[str]]], tuple[int, Any, dict[str, str]]]


@dataclass
class MockAds:
    """The Ads API as a function of (path, query) -> (status, body, headers)."""

    route: Route
    seen: list[Seen] = field(default_factory=list)

    def __enter__(self) -> "MockAds":
        mock = self

        class Handler(BaseHTTPRequestHandler):
            def _answer(self) -> None:
                parts = urlsplit(self.path)
                query = parse_qs(parts.query, keep_blank_values=True)
                mock.seen.append(Seen(self.command, parts.path, query,
                                      self.headers.get("Authorization", "")))
                if self.command != "GET":
                    status, body, headers = 405, {"error": "read-only mock"}, {}
                else:
                    status, body, headers = mock.route(parts.path, query)
                payload = json.dumps(body).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                for key, value in headers.items():
                    self.send_header(key, value)
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = _answer

            def log_message(self, *args: Any) -> None:
                pass

        self._server = ThreadingHTTPServer(("0.0.0.0", 0), Handler)
        self.port = self._server.server_address[1]
        threading.Thread(target=self._server.serve_forever, daemon=True).start()
        return self

    def __exit__(self, *exc: Any) -> None:
        self._server.shutdown()

    def requests_to(self, path: str) -> list[Seen]:
        return [s for s in self.seen if s.path == path]


def manifest_for(port: int, base_url: str | None = None,
                 ceiling: int | None = None) -> dict[str, Any]:
    """The shipped manifest, aimed at the mock.

    `ceiling` lowers the pagination-loop record ceiling so a loop test fails
    in a few pages rather than after the production 100,000 records.
    """
    manifest = copy.deepcopy(compile_manifest())
    text = json.dumps(manifest).replace(
        "https://api.ads.openai.com/v1/", base_url or f"http://host.docker.internal:{port}/v1/")
    manifest = json.loads(text)
    if ceiling is not None:
        def lower(node: Any) -> None:
            if isinstance(node, dict):
                if node.get("type") == "PaginationResetLimits":
                    node["number_of_records"] = ceiling
                for value in node.values():
                    lower(value)
            elif isinstance(node, list):
                for value in node:
                    lower(value)
        lower(manifest)
    return manifest


@dataclass
class Result:
    returncode: int
    messages: list[dict[str, Any]]
    stderr: str

    def of(self, kind: str) -> list[dict[str, Any]]:
        return [m for m in self.messages if m.get("type") == kind]

    def records(self, stream: str) -> list[dict[str, Any]]:
        return [m["record"]["data"] for m in self.of("RECORD")
                if m["record"]["stream"] == stream]

    def states(self, stream: str) -> list[dict[str, Any]]:
        out = []
        for m in self.of("STATE"):
            state = m["state"]
            if state.get("type") == "STREAM" and \
                    state["stream"]["stream_descriptor"]["name"] == stream:
                out.append(state)
        return out

    def errors(self) -> list[str]:
        out = [m["trace"]["error"].get("message", "") for m in self.of("TRACE")
               if m["trace"].get("type") == "ERROR"]
        out += [m["log"]["message"] for m in self.of("LOG")
                if m["log"].get("level") in ("ERROR", "FATAL")]
        return out

    def text(self) -> str:
        return json.dumps(self.messages) + self.stderr


def run(command: str, port: int, config: dict[str, Any] | None = None,
        catalog: dict[str, Any] | None = None,
        state: list[dict[str, Any]] | None = None, timeout: int = 300,
        base_url: str | None = None, ceiling: int | None = None) -> Result:
    config = {"api_key": FAKE_KEY, **(config or {}),
              "__injected_declarative_manifest": manifest_for(port, base_url, ceiling)}
    with tempfile.TemporaryDirectory() as work:
        files = {"config.json": config}
        args = [command, "--config", "/data/config.json"]
        if command == "spec":
            args = ["spec"]
        if catalog is not None:
            files["catalog.json"] = catalog
            args += ["--catalog", "/data/catalog.json"]
        if state is not None:
            files["state.json"] = state
            args += ["--state", "/data/state.json"]
        for name, body in files.items():
            with open(os.path.join(work, name), "w", encoding="utf-8") as handle:
                json.dump(body, handle)
        proc = subprocess.run(
            ["docker", "run", "--rm", "--add-host=host.docker.internal:host-gateway",
             "-v", f"{work}:/data", IMAGE, *args],
            capture_output=True, text=True, encoding="utf-8", timeout=timeout)
    messages = []
    for line in proc.stdout.splitlines():
        line = line.strip()
        if line.startswith("{"):
            try:
                messages.append(json.loads(line))
            except json.JSONDecodeError:
                pass
    return Result(proc.returncode, messages, proc.stderr)


def configured_catalog(discovered: list[dict[str, Any]], names: list[str],
                       cursor: str = "readable_time") -> dict[str, Any]:
    by_name = {s["name"]: s for s in discovered}
    streams = []
    for name in names:
        stream = by_name[name]
        incremental = "incremental" in stream.get("supported_sync_modes", [])
        streams.append({
            "stream": stream,
            "sync_mode": "incremental" if incremental else "full_refresh",
            "destination_sync_mode": "append_dedup" if incremental else "overwrite",
            "cursor_field": [cursor] if incremental else [],
            "primary_key": stream.get("source_defined_primary_key") or [["id"]],
        })
    return {"streams": streams}
