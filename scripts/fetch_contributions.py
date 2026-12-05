#!/usr/bin/env python3
"""
Scrape real daily contribution counts from GitHub's public, unauthenticated
contributions endpoint (the same fragment the profile page itself uses) and
write data/contributions.json with the raw days plus derived stats
(current streak, longest streak, best day, monthly totals, and public
repository stars).

No token or GraphQL -- just public GitHub endpoints.
Run daily by .github/workflows/update-profile-art.yml.
"""
import datetime
import json
import os
import re
import sys

import requests
from bs4 import BeautifulSoup

USERNAME = os.environ.get("GH_PROFILE_USER", "Krishna009-pro")
URL = f"https://github.com/users/{USERNAME}/contributions"
GRAPHQL_URL = "https://api.github.com/graphql"
OUT_PATH = os.path.join(os.path.dirname(__file__), "..", "data", "contributions.json")


def fetch_days():
    resp = requests.get(URL, headers={"User-Agent": "profile-readme-bot/1.0"}, timeout=30)
    resp.raise_for_status()
    soup = BeautifulSoup(resp.text, "html.parser")

    cells = soup.select("td.ContributionCalendar-day")
    if not cells:
        print("no calendar cells found -- github markup may have changed", file=sys.stderr)
        sys.exit(1)

    days = []
    for td in cells:
        date = td.get("data-date")
        if not date:
            continue
        td_id = td.get("id")
        tooltip_el = soup.find("tool-tip", attrs={"for": td_id}) if td_id else None
        text = tooltip_el.get_text(strip=True) if tooltip_el else ""
        if re.search(r"no contributions", text, re.I):
            count = 0
        else:
            m = re.match(r"(\d+)", text)
            count = int(m.group(1)) if m else 0
        days.append({"date": date, "count": count})

    days.sort(key=lambda d: d["date"])
    return days


def fetch_profile_stats(start, end):
    end_exclusive = (
        datetime.date.fromisoformat(end) + datetime.timedelta(days=1)
    ).isoformat()
    query = """
    query($login: String!, $from: DateTime!, $to: DateTime!, $after: String) {
      user(login: $login) {
        contributionsCollection(from: $from, to: $to) {
          totalCommitContributions
          totalIssueContributions
          totalPullRequestContributions
          totalPullRequestReviewContributions
          totalRepositoryContributions
        }
        repositories(first: 100, after: $after, ownerAffiliations: OWNER, privacy: PUBLIC) {
          pageInfo { hasNextPage endCursor }
          nodes {
            stargazerCount
            forkCount
            languages(first: 100) {
              edges { size node { name } }
            }
          }
        }
      }
    }
    """
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": "profile-readme-bot/1.0",
    }
    stars = 0
    forks = 0
    languages = {}
    activity = None
    cursor = None

    while True:
        resp = requests.post(
            GRAPHQL_URL,
            json={
                "query": query,
                "variables": {
                    "login": USERNAME,
                    "from": f"{start}T00:00:00Z",
                    "to": f"{end_exclusive}T00:00:00Z",
                    "after": cursor,
                },
            },
            headers=headers,
            timeout=30,
        )
        resp.raise_for_status()
        payload = resp.json()
        if payload.get("errors"):
            raise ValueError(f"GitHub GraphQL request failed: {payload['errors']}")
        user = payload["data"]["user"]
        if user is None:
            raise ValueError(f"GitHub user {USERNAME} was not found")
        if activity is None:
            activity = user["contributionsCollection"]

        repositories = user["repositories"]
        for repo in repositories["nodes"]:
            stars += repo["stargazerCount"]
            forks += repo["forkCount"]
            for language in repo["languages"]["edges"]:
                name = language["node"]["name"]
                languages[name] = languages.get(name, 0) + language["size"]

        page_info = repositories["pageInfo"]
        if not page_info["hasNextPage"]:
            break
        cursor = page_info["endCursor"]
        if not cursor:
            raise ValueError("GitHub GraphQL pagination did not return a cursor")

    return {
        "stars": stars,
        "forks": forks,
        "languages": languages,
        "activity": {
            "commits": activity["totalCommitContributions"],
            "issues": activity["totalIssueContributions"],
            "pull_requests": activity["totalPullRequestContributions"],
            "reviews": activity["totalPullRequestReviewContributions"],
            "repositories": activity["totalRepositoryContributions"],
        },
    }


def compute_current_streak(days):
    idx = len(days) - 1
    if days[idx]["count"] == 0:
        idx -= 1  # today isn't over yet -- don't break the streak on it
    streak = 0
    end_idx = idx
    while idx >= 0 and days[idx]["count"] > 0:
        streak += 1
        idx -= 1
    start_idx = idx + 1
    if streak == 0:
        return 0, None, None
    return streak, days[start_idx]["date"], days[end_idx]["date"]


def compute_longest_streak(days):
    longest = run = 0
    longest_start = longest_end = None
    run_start_idx = None
    for i, d in enumerate(days):
        if d["count"] > 0:
            if run == 0:
                run_start_idx = i
            run += 1
            if run > longest:
                longest = run
                longest_start = days[run_start_idx]["date"]
                longest_end = days[i]["date"]
        else:
            run = 0
    return longest, longest_start, longest_end


def build_data(days):
    total = sum(d["count"] for d in days)
    active_days = sum(1 for d in days if d["count"] > 0)
    best = max(days, key=lambda d: d["count"])
    cur_len, cur_start, cur_end = compute_current_streak(days)
    long_len, long_start, long_end = compute_longest_streak(days)

    monthly = {}
    for d in days:
        key = d["date"][:7]
        monthly[key] = monthly.get(key, 0) + d["count"]
    monthly_list = [{"month": k, "total": v} for k, v in sorted(monthly.items())]

    return {
        "username": USERNAME,
        "generated_at": datetime.datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%SZ"),
        "range": {"start": days[0]["date"], "end": days[-1]["date"]},
        "total_contributions": total,
        "active_days": active_days,
        "avg_per_active_day": round(total / active_days, 1) if active_days else 0,
        "current_streak": {"length": cur_len, "start": cur_start, "end": cur_end},
        "longest_streak": {"length": long_len, "start": long_start, "end": long_end},
        "best_day": {"date": best["date"], "count": best["count"]},
        "monthly": monthly_list,
        "days": days,
    }


if __name__ == "__main__":
    days = fetch_days()
    data = build_data(days)
    data.update(fetch_profile_stats(data["range"]["start"], data["range"]["end"]))
    os.makedirs(os.path.dirname(OUT_PATH), exist_ok=True)
    with open(OUT_PATH, "w") as f:
        json.dump(data, f, indent=2)
    print(f"wrote {OUT_PATH}: {data['total_contributions']} contributions, "
          f"{data['stars']} stars, {data['forks']} forks, "
          f"current streak {data['current_streak']['length']}, "
          f"longest streak {data['longest_streak']['length']}")
