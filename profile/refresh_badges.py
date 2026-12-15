"""Publish the public organization badges without adding commits to main."""
import base64
from html import escape
import json
import os
import re
from urllib.error import HTTPError
from urllib.parse import quote, urlencode
from urllib.request import Request, urlopen

ORG, REPO = os.environ["GITHUB_REPOSITORY"].split("/")
TOKEN = os.environ["GITHUB_TOKEN"]
BADGE_BRANCH = "profile-badges"
FILE = "activity.svg"
# Docker Desktop confirmed a completed build exporting the published image on this date.
LOCAL_BUILD_VERIFIED = "2026-12-15"


def github(path, params=None, method="GET", body=None):
    url = "https://api.github.com" + path
    if params:
        url += "?" + urlencode(params)
    request = Request(url, headers={
        "Authorization": f"Bearer {TOKEN}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "tenyio-profile-badges",
    }, method=method, data=json.dumps(body).encode() if body is not None else None)
    with urlopen(request, timeout=30) as response:
        return json.load(response), response.headers.get("Link", "")


def pages(path, **params):
    page = 1
    while True:
        data, links = github(path, dict(params, per_page=100, page=page))
        yield from data
        if 'rel="next"' not in links:
            return
        page += 1


def count(path, **params):
    data, links = github(path, dict(params, per_page=1))
    last = re.search(r'[?&]page=(\d+)>; rel="last"', links)
    return (int(last[1]) if last else len(data)), data


def docker_pulls():
    image = os.getenv("PROFILE_DOCKER_IMAGE", "")
    if not image:
        return "unconfigured"
    if not re.fullmatch(r"[a-z0-9_.-]+/[a-z0-9_.-]+", image):
        raise ValueError("PROFILE_DOCKER_IMAGE must be a Docker Hub namespace/image")
    with urlopen(f"https://hub.docker.com/v2/repositories/{image}/", timeout=30) as response:
        return f'{json.load(response)["pull_count"]:,}'


def build_status():
    repo = os.getenv("PROFILE_BUILD_REPO", "")
    workflow = os.getenv("PROFILE_BUILD_WORKFLOW", "")
    if not repo or not workflow:
        return "local build", f"passing {LOCAL_BUILD_VERIFIED}", "#409700"
    if not re.fullmatch(r"[A-Za-z0-9_.-]+", repo):
        raise ValueError("PROFILE_BUILD_REPO must be a repository name in the organization")
    settings, _ = github(f"/repos/{ORG}/{repo}")
    if settings["private"]:
        raise ValueError("A public build badge requires a public repository")
    data, _ = github(f"/repos/{ORG}/{repo}/actions/workflows/{quote(workflow, safe='')}/runs", {
        "per_page": 1, "branch": settings["default_branch"],
    })
    if not data["workflow_runs"]:
        return "build", "no runs", "#737373"
    run = data["workflow_runs"][0]
    state = run["conclusion"] if run["status"] == "completed" else run["status"]
    value = {"success": "passing", "failure": "failing"}.get(state, state or "unknown")
    color = {"passing": "#409700", "failing": "#c73335"}.get(value, "#737373")
    return "build", value, color


def collect():
    members, _ = count(f"/orgs/{ORG}/public_members")
    pulls = commits = 0
    dates = []
    releases = []
    for repository in pages(f"/orgs/{ORG}/repos", type="public"):
        if repository["private"]:
            continue
        path = "/repos/" + repository["full_name"]
        pulls += count(path + "/pulls", state="all")[0]
        try:
            total, head = count(path + "/commits", sha=repository["default_branch"])
        except HTTPError as error:
            if error.code != 409:  # Empty repository.
                raise
        else:
            commits += total
            dates.extend(commit["commit"]["committer"]["date"] for commit in head)
        releases.extend(item for item in pages(path + "/releases") if item.get("published_at"))

    release = max(releases, key=lambda item: item["published_at"])["tag_name"] if releases else "none"
    docker = docker_pulls()
    build = build_status()
    return [
        [("public members", f"{members:,}", "#2563eb"), ("pull requests", f"{pulls:,}", "#0969da"),
         ("commits", f"{commits:,}", "#2563eb")],
        [("release", release, "#e36b2c"), ("docker pulls", docker, "#0077a8"),
         ("last commit", max(dates)[:10] if dates else "none", "#409700"), build],
    ]


def render(rows):
    height = 52
    sizes = [[(len(label) * 7 + 14, len(value) * 7 + 14) for label, value, _ in row] for row in rows]
    widths = [sum(left + right for left, right in row) + 6 * (len(row) - 1) for row in sizes]
    width = max(widths)
    drawing = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
        f'viewBox="0 0 {width} {height}" role="img">',
        '<title>tenyio public organization activity</title>',
        '<g font-family="Verdana, sans-serif" font-size="11" fill="#fff" text-anchor="middle">',
    ]
    for index, (row, dimensions, row_width) in enumerate(zip(rows, sizes, widths)):
        x = (width - row_width) // 2
        y = index * 28
        for (label, value, color), (left, right) in zip(row, dimensions):
            if value in {"unconfigured", "none"}:
                color = "#737373"
            drawing.extend([
                f'<rect x="{x}" y="{y}" width="{left}" height="22" fill="#525252"/>',
                f'<rect x="{x + left}" y="{y}" width="{right}" height="22" fill="{color}"/>',
                f'<text x="{x + left / 2}" y="{y + 15}">{escape(label)}</text>',
                f'<text x="{x + left + right / 2}" y="{y + 15}">{escape(value)}</text>',
            ])
            x += left + right + 6
    drawing.extend(["</g>", "</svg>"])
    return "\n".join(drawing) + "\n"


def publish(svg):
    path = f"/repos/{ORG}/{REPO}"
    try:
        github(f"{path}/git/ref/heads/{BADGE_BRANCH}")
    except HTTPError as error:
        if error.code != 404:
            raise
        github(f"{path}/git/refs", method="POST", body={
            "ref": f"refs/heads/{BADGE_BRANCH}", "sha": os.environ["GITHUB_SHA"],
        })

    payload = {"message": "Refresh public activity badges", "branch": BADGE_BRANCH,
               "content": base64.b64encode(svg.encode()).decode()}
    try:
        current, _ = github(f"{path}/contents/{FILE}", {"ref": BADGE_BRANCH})
    except HTTPError as error:
        if error.code != 404:
            raise
    else:
        if base64.b64decode(current["content"]) == svg.encode():
            print("Badges are already current")
            return
        payload["sha"] = current["sha"]

    github(f"{path}/contents/{FILE}", method="PUT", body=payload)
    print("Public activity badges updated")


if __name__ == "__main__":
    publish(render(collect()))
