"""HTTP, state files and output cleaning shared by the cron scripts.

Hermes runs a cron script from <profile home>/scripts with no arguments,
delivers its stdout, and skips the model when the last line is
{"wakeAgent": false}. Any exception here ends the run with a non-zero exit,
so a failed fetch is reported and never looks like "nothing changed".
"""

import json
import os
import sys
import tempfile
import urllib.error
import urllib.request
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

HOME = Path(__file__).resolve().parent.parent
TZ = ZoneInfo("Europe/Amsterdam")


def now():
    fixed = os.environ.get("JOBS_NOW")  # for tests
    return datetime.fromisoformat(fixed).astimezone(TZ) if fixed else datetime.now(TZ)


def env(name, default=None):
    value = os.environ.get(name) or default
    if value is None:
        raise SystemExit(f"{name} is not set")
    return value


def request(url, token, body=None, accept="application/json"):
    """Return (parsed JSON, response headers). urllib honours HTTPS_PROXY and
    SSL_CERT_FILE, which is how the dummy token reaches the egress proxy."""
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": accept,
        "User-Agent": "hermes-cron",
    }
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        headers["Content-Type"] = "application/json"
    where = f"{'GET' if data is None else 'POST'} {url.split('?')[0]}"
    try:
        with urllib.request.urlopen(
            urllib.request.Request(url, data=data, headers=headers), timeout=60
        ) as response:
            return json.load(response, parse_float=Decimal), response.headers
    except urllib.error.HTTPError as error:
        detail = error.read(300).decode(errors="replace")
        raise SystemExit(f"{where}: HTTP {error.code} {detail}") from None
    except (OSError, ValueError) as error:
        raise SystemExit(f"{where}: {error}") from None


def mollie(path, key, **params):
    """Every item of a paginated Mollie list."""
    query = urlencode({"limit": 250, **params})
    url = f"{env('MOLLIE_API_URL', 'https://api.mollie.com')}{path}?{query}"
    while url:
        page, _ = request(url, env("MOLLIE_TOKEN"))
        yield from page["_embedded"][key]
        url = (page["_links"].get("next") or {}).get("href")


def cloudflare(query, **variables):
    """The one zone a Cloudflare GraphQL query returns."""
    answer, _ = request(
        env("CF_API_URL", "https://api.cloudflare.com/client/v4/graphql"),
        env("CF_ANALYTICS_TOKEN"),
        {"query": query, "variables": {"zone": env("CF_ZONE_ID"), **variables}},
    )
    zones = not answer.get("errors") and answer["data"]["viewer"]["zones"]
    if not zones:
        raise SystemExit(f"Cloudflare query failed: {answer.get('errors') or 'no zone'}")
    return zones[0]


def clean(text, limit=80):
    """Make text from outside safe to print: one line, short, and no "@", which
    would start a bot's turn in a group chat."""
    text = "".join(c if c.isprintable() else " " for c in str(text))
    return " ".join(text.replace("@", "(at)").split())[:limit]


def skip_model():
    print(json.dumps({"wakeAgent": False}))


def previous_run_failed(script):
    """True when the last cron run of this script failed in the model or in
    delivery, so what it recorded as reported never arrived."""
    path = HOME / "cron" / "jobs.json"
    if not path.exists():
        return False
    return any(
        Path(job.get("script") or "").name == Path(script).name
        and job.get("last_status") not in (None, "ok")
        for job in json.loads(path.read_text())["jobs"]
    )


def load_state(name):
    path = HOME / "script-state" / f"{name}.json"
    return json.loads(path.read_text()) if path.exists() else None


def baseline(name, script):
    """The state to compare against. After a failed run that is the one before
    the last, so a report that never arrived is made again."""
    state = load_state(name)
    if state and previous_run_failed(script):
        state = state["before"]
        # Saved first: if this run fails too, the next one must not see "ok"
        # and take the lost report as delivered.
        save_state(name, state and {**state, "before": state})
    if state:
        state.pop("before", None)
    return state


def save_state(name, data):
    sys.stdout.flush()  # a report that cannot be written must not be recorded
    path = HOME / "script-state" / f"{name}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", dir=path.parent, delete=False) as tmp:
        json.dump(data, tmp, default=str)
    os.replace(tmp.name, path)
