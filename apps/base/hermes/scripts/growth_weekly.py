"""Search Console clicks and positions, and Cloudflare visits, countries and
pages, for the last week against the week before, as a short table. Skips the
model when the totals barely moved since the last report."""

from datetime import timedelta
from decimal import Decimal
from urllib.parse import quote

import jobkit

# Search Console data is complete after about three days.
LAG_DAYS = 3
TOP = 5
MIN_CHANGE_PCT = 10
BOTS = ["Unknown", "Curl", "GoogleBot", "BingBot", "ChromeHeadless"]


def search(start, end, dimensions):
    site = quote(jobkit.env("GSC_SITE"), safe="")
    answer = jobkit.request(
        jobkit.env("GSC_API_URL", "https://searchconsole.googleapis.com")
        + f"/webmasters/v3/sites/{site}/searchAnalytics/query",
        jobkit.env("GSC_TOKEN"),
        {
            "startDate": start.isoformat(),
            "endDate": end.isoformat(),
            "dimensions": dimensions,
            "rowLimit": TOP,
        },
    )
    return answer.get("rows", [])


QUERY = """
query($zone: string, $filter: filter, $pages: filter) {
  viewer {
    zones(filter: {zoneTag: $zone}) {
      total: httpRequestsAdaptiveGroups(limit: 1, filter: $filter) { sum { visits } }
      countries: httpRequestsAdaptiveGroups(limit: 5, filter: $filter, orderBy: [sum_visits_DESC]) {
        sum { visits }
        dimensions { name: clientCountryName }
      }
      pages: httpRequestsAdaptiveGroups(limit: 5, filter: $pages, orderBy: [sum_visits_DESC]) {
        sum { visits }
        dimensions { name: clientRequestPath }
      }
    }
  }
}
"""


def traffic(start, end):
    filters = {
        "datetime_geq": f"{start.isoformat()}T00:00:00Z",
        "datetime_lt": f"{(end + timedelta(days=1)).isoformat()}T00:00:00Z",
        "requestSource": "eyeball",
        # Most requests are bots; those posing as a browser remain.
        "verifiedBotCategory": "",
        "userAgentBrowser_notin": BOTS,
        "clientRequestHTTPHost_in": jobkit.env("CF_HOSTS").split(","),
    }
    pages = {**filters, "edgeResponseContentTypeName": "html"}
    answer = jobkit.request(
        jobkit.env("CF_API_URL", "https://api.cloudflare.com/client/v4/graphql"),
        jobkit.env("CF_ANALYTICS_TOKEN"),
        {
            "query": QUERY,
            "variables": {"zone": jobkit.env("CF_ZONE_ID"), "filter": filters, "pages": pages},
        },
    )
    zones = not answer.get("errors") and answer["data"]["viewer"]["zones"]
    if not zones:
        raise SystemExit(f"Cloudflare query failed: {answer.get('errors') or 'no zone'}")
    zone = zones[0]
    visits = sum(group["sum"]["visits"] for group in zone["total"])
    top = {
        key: [(group["dimensions"]["name"], group["sum"]["visits"]) for group in zone[key]]
        for key in ("pages", "countries")
    }
    return visits, top


def week(end):
    start = end - timedelta(days=6)
    rows = search(start, end, [])
    total = rows[0] if rows else {"clicks": 0, "impressions": 0, "position": 0}
    visits, top = traffic(start, end)
    totals = {
        "clicks": int(total["clicks"]),
        "impressions": int(total["impressions"]),
        "position": str(round(Decimal(str(total["position"])), 1)),
        "visits": visits,
    }
    return totals, top


def changed(now, before):
    if abs(Decimal(now["position"]) - Decimal(before["position"])) >= 1:
        return True
    return any(
        abs(now[key] - before[key]) * 100 >= MIN_CHANGE_PCT * max(before[key], 1)
        for key in ("clicks", "impressions", "visits")
    )


def main():
    state = jobkit.baseline("growth", __file__)
    end = jobkit.now().date() - timedelta(days=LAG_DAYS)
    totals, top = week(end)
    if state and not changed(totals, state["totals"]):
        print(f"Little changed: under {MIN_CHANGE_PCT}% since the report of {state['end']}.")
        jobkit.skip_model()
        return

    previous = week(end - timedelta(days=7))[0]
    print(f"Week to {end} against the week before\n")
    print("| Metric | Week | Before |\n|---|---|---|")
    for key in totals:
        print(f"| {key} | {totals[key]} | {previous[key]} |")
    print("\nTop queries (clicks, position):")
    for row in search(end - timedelta(days=6), end, ["query"]):
        print(
            f"- {jobkit.clean(row['keys'][0])}: {int(row['clicks'])}, "
            f"{round(Decimal(str(row['position'])), 1)}"
        )
    for key in top:
        print(f"\nTop {key} (visits):")
        for name, visits in top[key]:
            print(f"- {jobkit.clean(name)}: {visits}")
    jobkit.save_state("growth", {"end": end.isoformat(), "totals": totals, "before": state})


if __name__ == "__main__":
    main()
