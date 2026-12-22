"""A local server standing in for every API, and a throwaway profile home the
scripts run from. All data is made up."""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

SCRIPTS = Path(__file__).resolve().parent.parent


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def answer(self):
        url = urlsplit(self.path)
        length = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(length)) if length else None
        query = {key: values[0] for key, values in parse_qs(url.query).items()}
        self.server.requests.append((self.command, url.path, query, body))
        status, payload, headers = 404, {"error": "no route"}, {}
        for prefix, route in self.server.routes.items():
            if url.path == prefix:
                result = route(query, body)
                status, payload, headers = (
                    result if isinstance(result, tuple) else (200, result, {})
                )
        data = json.dumps(payload).encode()
        self.send_response(status)
        for name, value in headers.items():
            self.send_header(name, value)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    do_GET = do_POST = answer


class ScriptTest(unittest.TestCase):
    now = "2027-01-10T09:00:00+01:00"

    def setUp(self):
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.routes, self.server.requests = {}, []
        threading.Thread(target=self.server.serve_forever, args=(0.01,), daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        shutil.copytree(SCRIPTS, self.home / "scripts", ignore=shutil.ignore_patterns("tests"))
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        # Nothing from the caller's environment, so no proxy and no real token.
        self.env = {
            "PATH": os.environ["PATH"],
            "HOME": str(self.home),
            "JOBS_NOW": self.now,
        }

    @property
    def routes(self):
        return self.server.routes

    def run_script(self, name, *args, code=0):
        done = subprocess.run(
            [sys.executable, str(self.home / "scripts" / name), *args],
            env=self.env,
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertEqual(done.returncode, code, done.stderr + done.stdout)
        return done.stdout if code == 0 else done.stderr

    def job_status(self, script, status):
        cron = self.home / "cron"
        cron.mkdir(exist_ok=True)
        (cron / "jobs.json").write_text(
            json.dumps({"jobs": [{"script": script, "last_status": status}]})
        )


def mollie_page(key, items, following=None):
    return {
        "_embedded": {key: items},
        "_links": {"next": {"href": following} if following else None},
    }


def eur(value):
    return {"currency": "EUR", "value": value}
