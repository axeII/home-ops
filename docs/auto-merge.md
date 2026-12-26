# Auto-merge policy

`.github/workflows/auto-merge.yaml` runs `.github/scripts/auto-merge.py`, which merges at most one
Renovate PR per run. The merge pushes to `main`, and that push starts the next run, so the queue
drains one PR at a time. Each run first waits until `main` has been still for 10 minutes, so Flux
reconciles one change before the next lands. The hourly schedule only restarts the chain: GitHub
fires this repo's hourly schedules just 1–4 times a day.

## Rules

The script judges every open `bot-akira` PR from facts, not from labels other workflows set: the
files it changes, the version bump in its diff, the age of the head commit, CI, and for cluster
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

The update type is the larger of Renovate's `type/*` label and the version change in the diff.
Renovate sets the label when it opens a PR and keeps it when it later pushes a bigger release into
the same PR, so the label alone can call a minor a patch.

Core components (a title or branch matching `cilium|flux|dragonfly`) merge patches and digests like
any other app. Their minors are manual. This is not checked for tools, so the flux2 CLI merges like
any other tool.

Always manual, whatever the table says:

- anything touching `talos/**` or the tuppr CRs (`talos-upgrade.yaml`, `kubernetes-upgrade.yaml`),
- anything matching `ceph|rook|talos` in its title, branch or files, even a patch. Most apps keep
  their data on Ceph, so a stuck Ceph upgrade stops them all at once. The patch from v20.2.2 to
  v20.2.4 did get stuck, with the OSDs unable to follow the mons,
- a new Minecraft version (`minecraft-release`, `minecraft-snapshot`), which has to wait for its
  mods. The `itzg/minecraft-server` image is a normal app,
- the Dragonfly operator, because its CRD in `kubernetes/apps/database/dragonfly/app/crd.yaml` has to
  be copied by hand for each version. The Dragonfly server is a core component like the others,
- a tools PR that moves `talosctl` or `kubectl`, which travel with the cluster in the talos and
  kubernetes Renovate groups,
- a cluster PR that konflate does not call **routine** (its diff changes more than image tags and
  chart versions), or that has a caution or a render failure. See the exception for patches under
  [Merge conditions](#merge-conditions),
- a PR whose CI failed,
- a PR that mixes areas, has no `type/*` label, or shows no version change in its diff.

The script puts `needs-review` on exactly these PRs and takes it off once they qualify again, so a
`needs-review` added by hand does not stop a merge. To stop one, label the PR `hold` or
`do not merge`: the script skips it and leaves its labels alone.

Ages count from the head commit, not from when the PR opened, so a newer release that Renovate
pushes into an old PR waits its own time. A Renovate rebase also restarts the clock.

## Summaries on manual PRs

After every auto-merge run, `.github/workflows/pr-summary.yaml` comments on the open PRs with
`needs-review`. The first line says how many changes to check, or that nothing was found. Below it is
each change with the version that brought it, where this repo uses it and what to do. Changes with no
use in this repo and new features are folded away.

Mistral Large 4 writes the text from the release notes in the PR body, the git diff and the changed
manifests. The script does the rest: it searches this repo for each setting a breaking change names,
checks that the quoted release notes exist, and picks the first line from that.

- **Kubernetes:** its release notes are only links, so the script reads the official changelog.
- **Only links:** for any other update, the comment says the breaking changes are unknown.
- **No release notes:** no comment.

The comment is rewritten when the update, its release notes or the prompt change. If Mistral does not
answer then, the old summary is replaced by a note that it is outdated, and the next run tries again.

Auto-merge never reads the summary, and the workflow runs on `main`, so it adds no check to the PR
and cannot block a merge. It needs the repository secret `MISTRAL_API_KEY`. To see a summary without
posting it, start the workflow by hand with `dryRun`, or run this with that variable exported:

```sh
python3 .github/scripts/pr-summary.py --dry-run 4566
```

## Merge conditions

- **CI:** the latest run of every check on the head commit succeeded, was skipped, or was neutral,
  and so did the newest run of every workflow, not counting runs `cancel-in-progress` cancelled.
  Workflow runs are read because a workflow that fails to start leaves no check behind. GitHub's
  merge state must be `CLEAN` or `HAS_HOOKS`. A failed check makes the PR manual; a pending one
  makes it wait.
- **Konflate:** the summary at `konflate.juno.moe/api/prs/<n>/summary` must be rendered from the
  PR's head commit. Konflate re-renders a PR within 30 minutes of a push, so a fresh push waits a
  run or two. When konflate cannot be reached, cluster PRs wait.
- **Konflate exception for patches and digests:** konflate raises `privileged` and `replicas-zero`
  for what a workload already is, so every Cilium bump and every bump of a sleeping game server has
  one. It also calls a Flux distribution bump structural, because the generated ConfigMap gets a new
  name. A patch or digest with nothing else against it still merges when every changed line in
  konflate's full diff moves an image, chart or version by a patch or digest. A changed image
  repository, an added or removed resource, or anything the script does not recognise stops it.
- **Daily minor limit:** at most 3 cluster and vm minors merge per day (Europe/Paris), counting
  ones merged by hand. Spreading them over the week keeps each day's changes few enough to tell
  which one broke something. Renovate opens about 11 a week, so the limit keeps up. Patches,
  tools and actions have no limit.
- **Quiet window:** no merges on Sunday (Talos/Kubernetes upgrade 02:00–06:00 Europe/Paris, then
  recovery), or 23:00–02:00 Europe/Paris on any night, while backups run. Checked at the start of
  the run and again just before the merge. Renovate's branch automerge of Grafana dashboards
  (`.renovate/grafanaDashboards.json5`) keeps the same hours.
- **Backups:** VolSync daily at 23:00 UTC, Kopia maintenance Monday to Saturday at 01:30 UTC,
  `pgbackup` Thursday 23:00 Europe/Paris. VolSync and Kopia only take UTC. VolSync therefore runs at
  00:00 Paris in winter and 01:00 in summer, so on Sundays it finishes before the upgrade starts at
  02:00. Kopia maintenance runs at 02:30 or 03:30 Paris, inside that upgrade window, so it skips
  Sunday. On the other days it runs after the quiet window ends.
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
