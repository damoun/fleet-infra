"""Failed CI runs and waiting PRs in one GitHub organisation, and Cloudflare 5XX
errors by host and path. Wakes the model only when the list changes or the 5XX
count rises past the threshold."""

import re
from datetime import timedelta, timezone
from urllib.parse import quote

import jobkit

FAILED = {"failure", "timed_out", "startup_failure"}
# Older failures of a workflow that has not run since are dropped.
CI_DAYS = 7


def github(path, key=None):
    """Every item of a paginated GitHub list."""
    url = jobkit.env("GITHUB_API_URL", "https://api.github.com") + path
    token = jobkit.env("VEXA_GITHUB_TOKEN")
    while url:
        page, headers = jobkit.request(url, token, accept="application/vnd.github+json")
        if key == "items" and page["incomplete_results"]:
            raise SystemExit("GitHub search returned incomplete results")
        yield from page[key] if key else page
        match = re.search(r'<([^>]+)>;\s*rel="next"', headers.get("Link") or "")
        url = match and match.group(1)


def failed_runs(repo, since):
    latest = {}
    for run in github(
        f"/repos/{repo}/actions/runs?per_page=100&created={quote('>=' + since)}",
        "workflow_runs",
    ):
        # A cancelled or skipped run says nothing about the branch.
        if run["status"] != "completed" or run["conclusion"] in ("cancelled", "skipped"):
            continue
        key = (run["workflow_id"], run["head_branch"])
        if key not in latest or run["created_at"] > latest[key]["created_at"]:
            latest[key] = run
    return {
        f"ci {repo} {workflow} {branch}": (
            f"CI failed: {repo} / {jobkit.clean(run['name'])} on "
            f"{jobkit.clean(branch)} {run['html_url']}"
        )
        for (workflow, branch), run in latest.items()
        if run["conclusion"] in FAILED
    }


def github_items(now):
    org = jobkit.env("GITHUB_ORG")
    repos = [
        repo["full_name"]
        for repo in github(f"/orgs/{org}/repos?per_page=100&type=all")
        if not repo["archived"]
    ]
    # A token that lost its access lists nothing, which is not "all green".
    if not repos:
        raise SystemExit("GitHub lists no repository for the organisation")
    items = {}
    since = (now - timedelta(days=CI_DAYS)).date().isoformat()
    for repo in repos:
        items.update(failed_runs(repo, since))
    query = quote(f"org:{org} is:pr is:open draft:false archived:false")
    for pr in github(f"/search/issues?q={query}&per_page=100", "items"):
        repo = "/".join(pr["repository_url"].split("/")[-2:])
        items[f"pr {repo}#{pr['number']}"] = (
            f"PR waiting: {repo}#{pr['number']} {jobkit.clean(pr['title'])} "
            f"{pr['html_url']}"
        )
    return items


QUERY = """
query($zone: string, $filter: filter) {
  viewer {
    zones(filter: {zoneTag: $zone}) {
      total: httpRequestsAdaptiveGroups(limit: 1, filter: $filter) { count }
      paths: httpRequestsAdaptiveGroups(limit: 20, filter: $filter, orderBy: [count_DESC]) {
        count
        dimensions {
          clientRequestHTTPHost
          clientRequestPath
          edgeResponseStatus
          originResponseStatus
        }
      }
    }
  }
}
"""


def server_errors(now):
    # The newest minutes are still being ingested.
    end = now.astimezone(timezone.utc) - timedelta(minutes=5)
    stamp = "%Y-%m-%dT%H:%M:%SZ"
    filters = {
        "datetime_geq": (end - timedelta(hours=1)).strftime(stamp),
        "datetime_lt": end.strftime(stamp),
        "edgeResponseStatus_geq": 500,
        "requestSource": "eyeball",
        "clientRequestHTTPHost_in": jobkit.env("CF_HOSTS").split(","),
    }
    answer, _ = jobkit.request(
        jobkit.env("CF_API_URL", "https://api.cloudflare.com/client/v4/graphql"),
        jobkit.env("CF_ANALYTICS_TOKEN"),
        {"query": QUERY, "variables": {"zone": jobkit.env("CF_ZONE_ID"), "filter": filters}},
    )
    zones = not answer.get("errors") and answer["data"]["viewer"]["zones"]
    if not zones:
        raise SystemExit(f"Cloudflare query failed: {answer.get('errors') or 'no zone'}")
    total = sum(group["count"] for group in zones[0]["total"])
    lines = []
    for group in zones[0]["paths"]:
        where = group["dimensions"]
        # Origin status 0 means Cloudflare answered itself.
        lines.append(
            f"{group['count']:>5}  {where['edgeResponseStatus']} "
            f"(origin {where['originResponseStatus'] or 'none'})  "
            f"{jobkit.clean(where['clientRequestHTTPHost'])}"
            f"{jobkit.clean(where['clientRequestPath'], 120)}"
        )
    return total, lines


def main():
    state = jobkit.baseline("engineering", __file__)
    now = jobkit.now()
    items = github_items(now)
    total, paths = server_errors(now)
    threshold = int(jobkit.env("CF_5XX_THRESHOLD", "20"))
    above = total > threshold

    before = state["items"] if state else {}
    new = [key for key in items if key not in before]
    gone = [key for key in before if key not in items]
    spike = above and not (state and state["above"])

    if new or gone or spike:
        print(f"Engineering: {len(items)} open item(s), {total} 5XX in the last hour.")
        for key in sorted(items):
            print(f"- {'NEW ' if key in new else ''}{items[key]}")
        for key in gone:
            print(f"- GONE {before[key]}")
        if above:
            print(f"\n5XX over the threshold of {threshold}, sampled counts:")
            print("\n".join(paths))
    else:
        jobkit.skip_model()
    print(end="", flush=True)
    jobkit.save_state("engineering", {"items": items, "above": above, "before": state})


if __name__ == "__main__":
    main()
