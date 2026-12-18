# Auto-merge policy

`.github/workflows/auto-merge.yaml` runs `.github/scripts/auto-merge.py`, which merges at most one
Renovate PR per run. The merge pushes to `main`, and that push starts the next run, so the queue
drains one PR at a time. Each run first waits until `main` has been still for 10 minutes, so Flux
reconciles one change before the next lands. The hourly schedule only restarts the chain: GitHub
fires this repo's hourly schedules just 1–4 times a day.

## Rules

The script judges every open `bot-akira` PR from facts, not from labels other workflows set: the
files it changes, Renovate's own `type/*` label, the age of the head commit, CI, and for cluster
changes konflate's render.

| Area | Changed files | Patch / digest | Minor | Major |
| --- | --- | --- | --- | --- |
| **cluster** | `kubernetes/**`, optionally with `bootstrap/**` | 2 days | 3 days, at most 3 a day | manual |
| **vm** | `vm/**` (docker compose on the observability VM) | 2 days | 3 days, at most 3 a day | manual |
| **tools** | `mise.toml` only | 1 day | 1 day | manual |
| **actions** | `.github/**` only | 2 days | 2 days | 2 days, `renovate/github-action` only |

The Labeler marks the same areas on every PR as `area/kubernetes`, `area/vm`, `area/tools` and
`area/github` (see `.github/labeler.yaml`), plus `area/talos` and `area/docs`. They are there for
reading the PR list; the script does not use them. Running the Labeler workflow by hand relabels
every open PR.

Always manual, whatever the table says:

- anything touching `talos/**` or the tuppr CRs (`talos-upgrade.yaml`, `kubernetes-upgrade.yaml`),
- a title or branch matching `ceph|cilium|flux|dragonfly|talos` (not checked for tools, so the
  flux2 CLI merges like any other tool),
- a tools PR that moves `talosctl` or `kubectl`, which travel with the cluster in the talos and
  kubernetes Renovate groups,
- a cluster PR that konflate does not call **routine** (its diff changes more than image tags and
  chart versions), or that has a caution or a render failure,
- a PR whose CI failed,
- a PR that mixes areas, or has no `type/*` label.

The script puts `needs-review` on exactly these PRs and takes it off once they qualify again, so a
`needs-review` added by hand does not stop a merge. To stop one, label the PR `hold` or
`do not merge`: the script skips it and leaves its labels alone.

Ages count from the head commit, not from when the PR opened, so a newer release that Renovate
pushes into an old PR waits its own time. A Renovate rebase also restarts the clock.

## Merge conditions

- **CI:** the latest run of every check on the head commit succeeded, was skipped, or was neutral,
  and so did the newest run of every workflow, not counting runs `cancel-in-progress` cancelled.
  Workflow runs are read because a workflow that fails to start leaves no check behind. GitHub's
  merge state must be `CLEAN` or `HAS_HOOKS`. A failed check makes the PR manual; a pending one
  makes it wait.
- **Konflate:** the summary at `konflate.juno.moe/api/prs/<n>/summary` must be rendered from the
  PR's head commit. Konflate re-renders a PR within 30 minutes of a push, so a fresh push waits a
  run or two. When konflate cannot be reached, cluster PRs wait.
- **Daily minor limit:** at most 3 cluster and vm minors merge per day (Europe/Paris), counting
  ones merged by hand. Spreading them over the week keeps each day's changes few enough to tell
  which one broke something. Renovate opens about 11 a week, so the limit keeps up. Patches,
  tools and actions have no limit.
- **Quiet window:** no merges on Sunday (Talos/Kubernetes upgrade 02:00–06:00 Europe/Paris, then
  recovery), or 23:00–02:00 Europe/Paris on any night, while backups run. Checked at the start of
  the run and again just before the merge. Renovate's branch automerge of Grafana dashboards
  (`.renovate/grafanaDashboards.json5`) keeps the same hours.
- **Backups:** VolSync daily at 23:00 UTC, Kopia maintenance at 23:30 UTC, `pgbackup` Thursday
  23:00 Europe/Paris. VolSync and Kopia only take UTC, which puts them at 00:00–01:30 Paris in both
  winter and summer, so on Sundays they finish before the upgrade starts at 02:00.
- The merge passes `--match-head-commit`, so if Renovate pushes after the check, GitHub refuses the
  merge instead of merging an unchecked commit. A refused merge fails the run, but the run first
  tries the next eligible PR, so one stuck PR does not hold up the queue.

## Seeing why a PR waits

Every run writes a table of all open bot PRs with their verdict and reason to the run summary. To
get the same table locally without merging anything or changing labels:

```sh
python3 .github/scripts/auto-merge.py --dry-run
```

The workflow's **Run workflow** button has the same `dryRun` switch.
