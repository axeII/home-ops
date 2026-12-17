#!/usr/bin/env python3
"""Merge one Renovate pull request that passes the policy in docs/auto-merge.md.

Every open bot PR is judged from facts, never from labels other workflows set:
the files it changes, Renovate's type/* label, the age of its head commit, its
CI, and for cluster changes konflate's render. The oldest PR that passes is
merged and the run ends. The merge pushes to main, which starts the next run,
so the queue drains one PR at a time with a pause for Flux in between.

The script also keeps the needs-review label in step with its own verdict, so
the PR list shows what waits for a human.

Usage: auto-merge.py [--dry-run]    (--dry-run merges nothing, edits no label)
Needs: gh, authenticated with a token that can read Actions runs.
"""

import argparse
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

REPO = os.environ.get("GITHUB_REPOSITORY", "axeII/home-ops")
BOT = "bot-akira"
KONFLATE = "https://konflate.juno.moe"
TZ = ZoneInfo("Europe/Paris")

# Minimum age of the head commit, in days, per area and Renovate update type.
# A type missing from an area's row is never merged unattended.
MIN_AGE_DAYS = {
    "cluster": {"digest": 2, "patch": 2, "minor": 3},  # kubernetes/**
    "vm": {"digest": 2, "patch": 2, "minor": 3},  # vm/** (docker compose)
    "tools": {"digest": 1, "patch": 1, "minor": 1},  # mise.toml only
    "actions": {"digest": 2, "patch": 2, "minor": 2, "major": 2},  # .github/**
}
# Minors in these areas are spread over the week: at most MINORS_PER_DAY merge
# per day (Europe/Paris). Renovate opens about 11 such minors a week (18 at
# most, Oct-Dec 2026), so 3 a day keeps up and still drains a backlog.
LIMITED_AREAS = {"cluster", "vm"}
MINORS_PER_DAY = 3
# Always manual, matched against title and branch. Not applied to tools: the
# flux2 CLI moves no cluster component.
CRITICAL = re.compile(r"ceph|cilium|flux|dragonfly|talos", re.IGNORECASE)
# Talos and Kubernetes upgrades, driven by these tuppr CRs and talos/topf.yaml.
UPGRADE_FILES = {
    "kubernetes/apps/system-upgrade/app/talos-upgrade.yaml",
    "kubernetes/apps/system-upgrade/app/kubernetes-upgrade.yaml",
}
# Talos and Kubernetes clients move with the cluster, in the talos and
# kubernetes Renovate groups.
CLUSTER_CLIENTS = re.compile(r"^[-+](talosctl|kubectl) *=", re.MULTILINE)
HOLD_LABELS = {"hold", "do not merge"}
REVIEW_LABEL = "needs-review"
# Main must sit still this long before a merge, so Flux reconciles one change
# at a time. A run waits at most MAX_WAIT for that.
SETTLE = timedelta(minutes=10)
MAX_WAIT = timedelta(minutes=30)


@dataclass
class Verdict:
    # merge: passes everything. wait: allowed later (age, day, pending CI).
    # manual: needs a human. hold: a human already holds it.
    outcome: str
    reason: str
    area: str = "-"
    update: str = "-"
    # Whether the PR should carry needs-review; None leaves the label alone
    # because the policy could not be decided (konflate not ready, gh error).
    review: bool | None = None


def gh(*args: str) -> str:
    return subprocess.run(
        ["gh", *args], check=True, capture_output=True, text=True
    ).stdout


def gh_json(*args: str):
    return json.loads(gh(*args))


def parse_time(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def quiet_window(now: datetime) -> bool:
    """Sunday (Talos upgrade and recovery) and 23:00-02:00 (backups)."""
    local = now.astimezone(TZ)
    return local.isoweekday() == 7 or local.hour >= 23 or local.hour < 2


minors_today: int | None = None


def minors_merged_today(now: datetime) -> int:
    """Cluster and vm minors merged since midnight in Paris, by anyone.

    Judged by changed files like everything else, so tools and actions minors
    never count. Read once per run; the 10-minute settle before each run gives
    GitHub's search index time to list the previous merge.
    """
    global minors_today
    if minors_today is None:
        midnight = now.astimezone(TZ).replace(hour=0, minute=0, second=0, microsecond=0)
        merged = gh_json(
            "pr", "list", "--repo", REPO, "--app", BOT, "--state", "merged",
            "--search", f"merged:>={midnight.isoformat()} label:type/minor",
            "--limit", "100", "--json", "files",
        )
        minors_today = sum(area_of([f["path"] for f in pr["files"]])[0] in LIMITED_AREAS for pr in merged)
    return minors_today


def area_of(files: list[str]) -> tuple[str | None, str]:
    if not files:
        return None, "changes no files"
    if any(f.startswith("talos/") or f in UPGRADE_FILES for f in files):
        return None, "touches talos/ or a tuppr upgrade CR"
    if files == ["mise.toml"]:
        return "tools", ""
    if all(f.startswith(".github/") for f in files):
        return "actions", ""
    if all(f.startswith("vm/") for f in files):
        return "vm", ""
    # Renovate bumps a core chart in bootstrap/helmfile.yaml together with its
    # HelmRelease. The helmfile only runs at bootstrap, so konflate's render of
    # kubernetes/ covers what the merge changes.
    if all(f.startswith(("kubernetes/", "bootstrap/")) for f in files) and any(
        f.startswith("kubernetes/") for f in files
    ):
        return "cluster", ""
    return None, "changes files outside one auto-merge area"


konflate_down = ""


def konflate(number: int, head: str) -> tuple[str, str]:
    """Konflate must have rendered this head and found only version bumps."""
    global konflate_down
    if konflate_down:
        return "wait", konflate_down
    request = urllib.request.Request(
        f"{KONFLATE}/api/prs/{number}/summary",
        headers={"Accept": "application/json", "User-Agent": "home-ops-auto-merge"},
    )
    try:
        with urllib.request.urlopen(request, timeout=15) as response:
            body = json.load(response)
    except urllib.error.HTTPError as error:
        return "wait", f"konflate has no render ({error.code})"
    except (OSError, ValueError) as error:
        # One timeout is enough: skip konflate for the rest of the run.
        konflate_down = f"konflate unavailable ({error})"
        return "wait", konflate_down
    diff = body.get("diff") or {}
    if body.get("status") != "ready" or diff.get("headSha") != head:
        return "wait", "konflate has not rendered the head commit yet"
    if diff.get("failures"):
        return "manual", f"konflate: {len(diff['failures'])} render failures"
    cautions = [w.get("rule", "?") for w in diff.get("warnings") or [] if w.get("level") == "caution"]
    if cautions:
        return "manual", "konflate caution: " + ", ".join(cautions)
    if diff.get("routine") is not True:
        return "manual", "konflate: changes more than image and chart versions"
    return "merge", ""


def ci(number: int, view: dict) -> tuple[str, str] | None:
    """Return (outcome, reason) when CI blocks the merge, None when it allows it.

    Each check counts by its latest run, so a check that cancel-in-progress
    superseded does not count against the PR. Workflow runs are read as well:
    a workflow that fails to start leaves no check behind.
    """
    head = view["headRefOid"]
    checks: dict[str, tuple[str, bool, bool, str]] = {}
    for c in view["statusCheckRollup"]:
        if c["__typename"] == "CheckRun":
            key = f"{c.get('workflowName') or ''}/{c['name']}"
            done = c["status"] == "COMPLETED"
            ok = c.get("conclusion") in ("SUCCESS", "SKIPPED", "NEUTRAL")
            label = f"{c['name']}={c.get('conclusion') if done else c['status']}"
        else:
            key = f"status/{c['context']}"
            done = c["state"] not in ("PENDING", "EXPECTED")
            ok = c["state"] == "SUCCESS"
            label = f"{c['context']}={c['state']}"
        # An unfinished run sorts last, so a pending re-run beats an old result.
        order = (c.get("startedAt") or "") if done else "~"
        if key not in checks or order >= checks[key][0]:
            checks[key] = (order, done, ok, label)
    if not checks:
        return "wait", "no checks reported yet"

    results = [(done, ok, label) for _, done, ok, label in checks.values()]
    runs = gh_json(
        "run", "list", "--repo", REPO, "--commit", head, "--limit", "200",
        "--json", "workflowDatabaseId,workflowName,databaseId,status,conclusion",
    )
    for workflow in {r["workflowDatabaseId"] for r in runs}:
        mine = sorted(
            (r for r in runs if r["workflowDatabaseId"] == workflow),
            key=lambda r: r["databaseId"],
        )
        running = [r for r in mine if r["status"] != "completed"]
        live = [r for r in mine if r["conclusion"] != "cancelled"]
        run = (running or live or mine)[-1]
        done = run["status"] == "completed"
        ok = run["conclusion"] in ("success", "skipped", "neutral")
        results.append((done, ok, f"workflow {run['workflowName']}={run['conclusion'] or run['status']}"))

    failing = [label for done, ok, label in results if done and not ok]
    if failing:
        return "manual", "CI failing: " + ", ".join(failing)
    pending = [label for done, _, label in results if not done]
    if pending:
        return "wait", "CI pending: " + ", ".join(pending)

    # GitHub computes the merge state lazily and often answers UNKNOWN first.
    state = view["mergeStateStatus"]
    for _ in range(5):
        if state != "UNKNOWN":
            break
        time.sleep(3)
        state = gh_json("pr", "view", str(number), "--repo", REPO, "--json", "mergeStateStatus")["mergeStateStatus"]
    if state not in ("CLEAN", "HAS_HOOKS"):
        return "wait", f"merge state {state}"
    return None


def judge(pr: dict, now: datetime) -> tuple[Verdict, dict | None]:
    labels = {label["name"] for label in pr["labels"]}
    if labels & HOLD_LABELS:
        return Verdict("hold", "labelled " + ", ".join(sorted(labels & HOLD_LABELS))), None
    if pr["isDraft"]:
        return Verdict("hold", "draft"), None

    update = next((t for t in ("major", "minor", "patch", "digest") if f"type/{t}" in labels), None)
    view = gh_json(
        "pr", "view", str(pr["number"]), "--repo", REPO, "--json",
        "files,changedFiles,commits,headRefOid,mergeStateStatus,statusCheckRollup",
    )
    files = sorted(f["path"] for f in view["files"])
    area, why = area_of(files)
    # gh lists at most 100 files; a cut-off list could hide a talos/ path.
    if view["changedFiles"] != len(files):
        area, why = None, f"changes {view['changedFiles']} files, more than gh lists"

    def verdict(outcome: str, reason: str, review: bool | None = None) -> tuple[Verdict, dict]:
        if review is None and outcome != "wait":
            review = outcome == "manual"
        return Verdict(outcome, reason, area or "-", update or "-", review), view

    # Policy: decides whether a human has to merge it.
    if area is None:
        return verdict("manual", why)
    if update is None:
        return verdict("manual", "no type/* label from Renovate")
    if area != "tools" and CRITICAL.search(f"{pr['title']} {pr['headRefName']}"):
        return verdict("manual", "critical infrastructure")
    min_days = MIN_AGE_DAYS[area].get(update)
    if min_days is None:
        return verdict("manual", f"{update} update")
    # A major under .github/ from any other manager (a tool or image pinned in
    # a workflow) runs with the repo's secrets, so only action bumps qualify.
    if area == "actions" and update == "major" and "renovate/github-action" not in labels:
        return verdict("manual", "major update outside a uses: pin")
    if area == "tools" and CLUSTER_CLIENTS.search(gh("pr", "diff", str(pr["number"]), "--repo", REPO)):
        return verdict("manual", "moves talosctl or kubectl")
    if area == "cluster":
        outcome, reason = konflate(pr["number"], view["headRefOid"])
        if outcome != "merge":
            return verdict(outcome, reason)  # a wait here leaves the label alone

    # Timing and CI: decide when it can merge.
    age = now - parse_time(view["commits"][-1]["committedDate"])
    if age < timedelta(days=min_days):
        left = timedelta(days=min_days) - age
        return verdict("wait", f"head commit too young, {left.days}d {left.seconds // 3600}h left", False)
    if area in LIMITED_AREAS and update == "minor" and minors_merged_today(now) >= MINORS_PER_DAY:
        return verdict("wait", f"daily limit: {MINORS_PER_DAY} minors merged today", False)
    blocked = ci(pr["number"], view)
    if blocked:
        return verdict(blocked[0], blocked[1], blocked[0] == "manual")
    return verdict("merge", "all checks passed")


def sync_review_label(pr: dict, verdict: Verdict) -> None:
    """needs-review is on exactly the PRs this script leaves to a human."""
    has = any(label["name"] == REVIEW_LABEL for label in pr["labels"])
    if verdict.review is None or verdict.review == has:
        return
    flag = "--add-label" if verdict.review else "--remove-label"
    gh("pr", "edit", str(pr["number"]), "--repo", REPO, flag, REVIEW_LABEL)


def wait_for_main_to_settle() -> bool:
    """Sleep until main's newest commit is SETTLE old. False if it never is."""
    deadline = datetime.now(timezone.utc) + MAX_WAIT
    while True:
        last = parse_time(gh("api", f"repos/{REPO}/commits/main", "--jq", ".commit.committer.date").strip())
        now = datetime.now(timezone.utc)
        left = last + SETTLE - now
        if left <= timedelta(0):
            return True
        if now + left > deadline:
            return False
        print(f"main changed {(now - last).seconds // 60}m ago, waiting {left.seconds}s for Flux")
        time.sleep(left.total_seconds() + 5)


def report(rows: list[tuple[dict, Verdict]], merged: str) -> None:
    lines = [
        f"**{merged}**",
        "",
        "| PR | Area | Type | Verdict | Reason |",
        "|---|---|---|---|---|",
    ]
    order = {"merge": 0, "wait": 1, "manual": 2, "hold": 3}
    for pr, v in sorted(rows, key=lambda row: (order[row[1].outcome], row[0]["number"])):
        title = pr["title"].replace("|", "/")[:70]
        lines.append(f"| #{pr['number']} {title} | {v.area} | {v.update} | {v.outcome} | {v.reason.replace('|', '/')} |")
    text = "\n".join(lines) + "\n"
    print(text)
    if summary := os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(summary, "a", encoding="utf-8") as fh:
            fh.write(text)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--dry-run", action="store_true")
    dry_run = parser.parse_args().dry_run

    if quiet_window(datetime.now(timezone.utc)) and not dry_run:
        print("Quiet window (Sunday, or 23:00-02:00 Europe/Paris): no merges.")
        return 0
    if not dry_run and not wait_for_main_to_settle():
        print("main kept changing; the next push or schedule tries again.")
        return 0

    now = datetime.now(timezone.utc)
    prs = gh_json(
        "pr", "list", "--repo", REPO, "--app", BOT, "--state", "open", "--limit", "200",
        "--json", "number,title,headRefName,labels,isDraft",
    )
    rows: list[tuple[dict, Verdict]] = []
    views: dict[int, dict] = {}
    for pr in sorted(prs, key=lambda p: p["number"]):
        try:
            verdict, view = judge(pr, now)
        except subprocess.CalledProcessError as error:
            verdict, view = Verdict("wait", f"gh failed: {error.stderr.strip()[:120]}"), None
        rows.append((pr, verdict))
        if view:
            views[pr["number"]] = view
        if not dry_run:
            try:
                sync_review_label(pr, verdict)
            except subprocess.CalledProcessError as error:
                print(f"::warning::#{pr['number']}: could not update {REVIEW_LABEL}: {error.stderr.strip()}")

    ready = [pr for pr, v in rows if v.outcome == "merge"]  # oldest first
    if not ready:
        report(rows, "Nothing to merge.")
        return 0
    if dry_run:
        pr = ready[0]
        report(rows, f"Dry run: would merge #{pr['number']} at {views[pr['number']]['headRefOid'][:7]}.")
        return 0

    # A PR that GitHub refuses to merge must not hold up the rest: try the
    # next one, and fail the run afterwards so the refusal is seen.
    failed: list[str] = []
    for pr in ready:
        if quiet_window(datetime.now(timezone.utc)):
            report(rows, "Quiet window started during the run: no merge.")
            return 1 if failed else 0
        head = views[pr["number"]]["headRefOid"]
        # --match-head-commit: GitHub refuses the merge if Renovate pushed since the check.
        result = subprocess.run(
            ["gh", "pr", "merge", str(pr["number"]), "--repo", REPO, "--squash", "--match-head-commit", head],
            capture_output=True, text=True,
        )
        if result.returncode == 0:
            report(rows, " ".join([f"Merged #{pr['number']} at {head[:7]}.", *failed]))
            return 1 if failed else 0
        failed.append(f"Merging #{pr['number']} failed: {result.stderr.strip()}")
        print(f"::error::{failed[-1]}")
    report(rows, " ".join(failed))
    return 1


if __name__ == "__main__":
    sys.exit(main())
