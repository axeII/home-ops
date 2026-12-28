#!/usr/bin/env python3
"""Take one node, or all of pve, out of service and put it back.

    just node-prepare k8s-2     move everything off one node
    just node-off k8s-2         shut it down (--reboot restarts it instead)
    just node-return k8s-2      put it back

    just pve-prepare            also stop every app that uses db.internal or the NAS
    just pve-off                shut down k8s-0, db.internal and the NAS, in that order
    just pve-return             start them again and bring everything back

    just maintenance-status     what is changed right now; changes nothing

Every command prints its plan and asks first. --yes skips the question, --dry-run
prints the commands without running them. Each one is safe to run again after it
stopped halfway: what was changed is kept in ConfigMap default/maintenance-state,
and only that is undone.
"""

from __future__ import annotations

import argparse
import json
import shlex
import socket
import subprocess
import sys
import time

PVE = "root@192.168.69.80"
NAS = "truenas_admin@192.168.69.69"
PVE_NODE = "k8s-0"
VM_NAS, VM_NODE, CT_DB = "101", "102", "100"
DB_HOST, NAS_HOST = "db.internal", "nas.internal"

STATE_NS, STATE_NAME = "default", "maintenance-state"
# Flux strips fields set by a manager whose name starts with "kubectl".
MANAGER = "maintenance"
PAUSE = "autoscaling.keda.sh/paused-replicas"
CEPH_PODS = "app in (rook-ceph-osd,rook-ceph-mon)"
NOT_CEPH_PODS = "app notin (rook-ceph-osd,rook-ceph-mon)"
# KEDA polls every 30 s, so three polls pass before an app counts as staying off.
HOLD_SECONDS = 90
BATCH = 4
# How long a disk test can run after TrueNAS starts it. TrueNAS doesn't track the end.
DISK_TESTS = {"LONG": 24 * 3600, "SHORT": 600}

DRY_RUN = False


class Stop(Exception):
    """A check failed; the message says what to do."""


# ─── Running commands ────────────────────────────────────────────────────────


def say(text: str = "") -> None:
    print(text, flush=True)


def step(text: str) -> None:
    say(f"\n== {text}")


def run(cmd: list[str], check: bool = True, timeout: int = 60, tries: int = 1, stdin: str | None = None) -> str:
    """Run a command that only reads and return its output."""
    error = ""
    for attempt in range(tries):
        if attempt:
            time.sleep(5)
        try:
            done = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, input=stdin)
        except subprocess.TimeoutExpired:
            error = f"no answer after {timeout} s"
            continue
        except FileNotFoundError as error_:
            raise Stop(f"{cmd[0]} is not installed; run `just tools`") from error_
        if done.returncode == 0:
            return done.stdout
        error = done.stderr.strip()
    if check:
        raise Stop(f"`{shlex.join(cmd)}` failed: {error}")
    return ""


def change(cmd: list[str], check: bool = True, timeout: int = 120, stdin: str | None = None) -> bool:
    """Run a command that changes something, printing it first."""
    say(f"  $ {shlex.join(cmd)}")
    if DRY_RUN:
        return True
    try:
        done = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, input=stdin)
    except subprocess.TimeoutExpired as error:
        if check:
            raise Stop(f"no answer after {timeout} s") from error
        return False
    if done.returncode != 0:
        message = done.stderr.strip()
        if check:
            raise Stop(message)
        say(f"    {message}")
    return done.returncode == 0


def kube(*args: str) -> dict:
    # The API address moves to another node when its holder goes down.
    return json.loads(run(["kubectl", *args, "-o", "json", "--request-timeout=20s"], tries=6))


def items(*args: str) -> list[dict]:
    return kube("get", *args)["items"]


def ceph(*args: str, tries: int = 3) -> str:
    return run(["kubectl", "-n", "rook-ceph", "exec", "deploy/rook-ceph-tools", "--", "ceph", *args], tries=tries)


def pve(command: str, check: bool = True, timeout: int = 60) -> str:
    return run(["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8", PVE, command], check=check, timeout=timeout)


def wait(what: str, ready, minutes: float, every: int = 5) -> None:
    """Poll until ready() returns nothing. It returns the reason to keep waiting."""
    if DRY_RUN:
        say(f"  (would wait up to {minutes:g} min for: {what})")
        return
    say(f"  waiting for: {what}")
    deadline = time.time() + minutes * 60
    last = None
    while True:
        try:
            reason = ready()
        except Stop as error:
            reason = str(error).splitlines()[0][:160]
        if not reason:
            say("    done")
            return
        if reason != last:
            say(f"    {time.strftime('%H:%M:%S')} {reason}")
            last = reason
        if time.time() > deadline:
            raise Stop(f"gave up after {minutes:g} min waiting for {what}: {reason}")
        time.sleep(every)


def confirm(assume_yes: bool) -> None:
    if DRY_RUN:
        say("\nDry run: the commands below are printed, not run.")
        return
    if assume_yes:
        return
    if not sys.stdin.isatty():
        raise Stop("nothing changed. Show this plan to the user; run it again with --yes once they agree")
    if input("\nGo ahead? [y/N] ").strip().lower() not in ("y", "yes"):
        raise Stop("nothing changed")


# ─── State: what this script changed ─────────────────────────────────────────


def load_state() -> dict | None:
    found = run(["kubectl", "-n", STATE_NS, "get", "configmap", STATE_NAME, "--ignore-not-found",
                 "-o", "json", "--request-timeout=20s"], tries=6)
    return json.loads(json.loads(found)["data"]["state"]) if found.strip() else None


def save_state(state: dict) -> None:
    """Called before each change, so a run that dies halfway can still be undone."""
    if DRY_RUN:
        return
    manifest = {"apiVersion": "v1", "kind": "ConfigMap",
                "metadata": {"name": STATE_NAME, "namespace": STATE_NS},
                "data": {"state": json.dumps(state, indent=2)}}
    run(["kubectl", "apply", "--server-side", "--force-conflicts", f"--field-manager={MANAGER}", "-f", "-"],
        stdin=json.dumps(manifest), tries=6)


def open_state(scope: str, node: str) -> dict:
    state = load_state()
    if state is None:
        return {"scope": scope, "node": node, "started": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                "prepared": False}
    if (state["scope"], state["node"]) != (scope, node):
        raise Stop(f"{state['scope']} maintenance of {state['node']} is already open since {state['started']}; "
                   f"finish it with `just {state['scope']}-return` first")
    say(f"Continuing the {scope} maintenance of {node} that started {state['started']}.")
    return state


def need_state(scope: str, node: str) -> dict:
    state = load_state()
    if state is None or (state["scope"], state["node"]) != (scope, node):
        raise Stop(f"no {scope} maintenance of {node} is open; `just maintenance-status` shows what is")
    return state


# ─── Reading the cluster ─────────────────────────────────────────────────────


def ready_condition(obj: dict) -> bool:
    return any(c["type"] == "Ready" and c["status"] == "True" for c in obj.get("status", {}).get("conditions", []))


def nodes() -> dict[str, dict]:
    return {n["metadata"]["name"]: n for n in items("nodes")}


def node_ip(node: dict) -> str:
    return next(a["address"] for a in node["status"]["addresses"] if a["type"] == "InternalIP")


def etcd_problem(ips: list[str]) -> str:
    """Ask every member itself, so one dead endpoint can't hide the others."""
    down = [ip for ip in ips if ip not in run(["talosctl", "-n", ip, "-e", ip, "etcd", "status"], check=False, timeout=20)]
    return f"etcd does not answer on {', '.join(down)}" if down else ""


def pgs_problem(status: dict) -> str:
    """Every monitor and OSD is back and every placement group has all its copies."""
    monitors, osds = status["monmap"]["num_mons"], status["osdmap"]
    quorum = len(status["quorum_names"])
    if quorum != monitors:
        return f"{quorum} of {monitors} Ceph monitors are in quorum"
    if osds["num_up_osds"] != osds["num_osds"]:
        return f"{osds['num_up_osds']} of {osds['num_osds']} OSDs are up"
    waiting = [f"{pg['count']} {pg['state_name']}" for pg in status["pgmap"].get("pgs_by_state", [])
               if not pg["state_name"].startswith("active+clean")]
    return f"placement groups: {', '.join(waiting)}" if waiting else ""


def ceph_status() -> dict:
    return json.loads(ceph("status", "-f", "json"))


def ceph_healthy_problem() -> str:
    status = ceph_status()
    problem = pgs_problem(status)
    if not problem and status["health"]["status"] != "HEALTH_OK":
        problem = f"Ceph reports {status['health']['status']}: {', '.join(status['health']['checks'])}"
    return problem


def noout_is_set() -> bool:
    return "noout" in json.loads(ceph("osd", "dump", "-f", "json"))["flags"]


def attached_volumes(node: str) -> int:
    return sum(v["spec"]["nodeName"] == node for v in items("volumeattachments"))


def quantity(text: str) -> float:
    """A Kubernetes memory quantity in bytes."""
    for suffix, factor in (("Ki", 2**10), ("Mi", 2**20), ("Gi", 2**30), ("k", 1e3), ("M", 1e6), ("G", 1e9), ("m", 1e-3)):
        if text.endswith(suffix):
            return float(text[: -len(suffix)]) * factor
    return float(text)


def pod_memory(pod: dict) -> float:
    return sum(quantity(c.get("resources", {}).get("requests", {}).get("memory", "0")) for c in pod["spec"]["containers"])


def capacity_warning(node: str, stopping: set[tuple[str, str]]) -> str:
    """Whether the other nodes have memory left for the pods that have to move."""
    free = {name: quantity(n["status"]["allocatable"]["memory"]) for name, n in nodes().items() if name != node}
    moving = 0.0
    for pod in items("pods", "-A"):
        if pod["status"]["phase"] not in ("Running", "Pending"):
            continue
        owner = (pod["metadata"].get("ownerReferences") or [{}])[0]
        if (pod["metadata"]["namespace"], owner.get("name", "").rsplit("-", 1)[0]) in stopping:
            continue
        where = pod["spec"].get("nodeName")
        if where in free:
            free[where] -= pod_memory(pod)
        elif where == node and owner.get("kind") != "DaemonSet" \
                and pod["metadata"].get("labels", {}).get("app") not in ("rook-ceph-osd", "rook-ceph-mon"):
            moving += pod_memory(pod)
    gib = 2**30
    text = f"{moving / gib:.1f} GiB of reservations move off {node}; the other nodes have {sum(free.values()) / gib:.1f} GiB free"
    return f"{text}. Some pods may stay Pending" if moving > 0.9 * sum(free.values()) else text


def running_backups() -> list[str]:
    return [f"{j['metadata']['namespace']}/{j['metadata']['name']}" for j in items("jobs", "-A")
            if j.get("status", {}).get("active")
            and j["metadata"]["name"].startswith(("volsync-", "kopia-maint", "postgres-backup"))]


def nas_jobs() -> list[str]:
    """What the NAS runs on its own and a shutdown would interrupt."""
    calls = ["pool.query", "cronjob.query",
             """core.get_jobs '[["method","in",["rsynctask.run","cronjob.run"]]]'"""]
    answer = run(["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8", NAS,
                  " && ".join(f"midclt call {c}" for c in calls)], tries=3)
    pools, crons, jobs = (json.loads(line) for line in answer.splitlines())

    found = []
    for pool in pools:
        scan = pool["scan"] or {}
        if scan.get("state") == "SCANNING" and not scan.get("pause"):
            found.append(f"{scan['function'].lower()} of {pool['name']}, {scan['percentage']:.0f}% done")
    commands = {c["id"]: c["command"] for c in crons}
    for job in jobs:
        if job["method"] == "rsynctask.run":
            if job["state"] in ("RUNNING", "WAITING"):
                found.append(f"rsync task {job['arguments'][0]}")
            continue
        started = (job["time_started"] or {}).get("$date", 0) / 1000
        for kind, seconds in DISK_TESTS.items():
            if f"disk.smart_test {kind}" in commands.get(job["arguments"][0], "") and time.time() - started < seconds:
                found.append(f"{kind.lower()} disk test, started {time.strftime('%a %H:%M', time.localtime(started))}, "
                             f"can take up to {f'{seconds // 3600} h' if seconds >= 3600 else f'{seconds // 60} min'}")
    return found


def check_nas_idle(ignore: bool) -> None:
    try:
        jobs = nas_jobs()
    except (Stop, ValueError) as error:
        # A NAS that hangs must still be possible to turn off.
        jobs = [f"it doesn't say what it runs: {error}"]
    if not jobs:
        say("  the NAS runs no scrub, rsync or disk test")
    elif ignore:
        say(f"  ignored, the NAS may be busy: {'; '.join(jobs)}")
    else:
        raise Stop("the NAS may be busy:\n  - " + "\n  - ".join(jobs)
                   + "\nWait until it is done, or add --ignore-nas-jobs to interrupt it")


def upgrades_running() -> list[str]:
    return [f"{u['kind']} {u['metadata']['name']} is {u['status'].get('phase')}"
            for u in items("talosupgrades,kubernetesupgrades", "-A")
            if u.get("status", {}).get("phase") not in (None, "Completed", "Failed")]


def flux_owner(obj: dict) -> tuple[str | None, str | None]:
    """The HR and ks, as namespace/name, that would put an object back."""
    def label(o: dict, kind: str) -> str | None:
        labels = o["metadata"].get("labels", {})
        name = labels.get(f"{kind}.toolkit.fluxcd.io/name")
        return f"{labels[f'{kind}.toolkit.fluxcd.io/namespace']}/{name}" if name else None

    hr = label(obj, "helm")
    if not hr:
        return None, label(obj, "kustomize")
    namespace, name = hr.split("/")
    return hr, label(kube("-n", namespace, "get", "helmrelease", name), "kustomize")


def pod_spec(workload: dict) -> dict:
    spec = workload["spec"]
    return (spec["jobTemplate"]["spec"] if workload["kind"] == "CronJob" else spec)["template"]["spec"]


def uses(spec: dict, db_secrets: set[str]) -> list[str]:
    """Which of db.internal and the NAS a pod needs."""
    found = []
    text = json.dumps(spec)
    secrets = {ref for c in spec.get("containers", []) + spec.get("initContainers", [])
               for ref in [e.get("secretRef", {}).get("name") for e in c.get("envFrom", [])]
               + [e.get("valueFrom", {}).get("secretKeyRef", {}).get("name") for e in c.get("env", [])]}
    secrets |= {v.get("secret", {}).get("secretName") for v in spec.get("volumes", [])}
    if DB_HOST in text or secrets & db_secrets:
        found.append("db")
    if any("nfs" in v for v in spec.get("volumes", [])):
        found.append("nas")
    return found


def find_apps() -> tuple[list[dict], list[dict]]:
    """Every running app and every CronJob that uses db.internal or the NAS, and
    every CronJob that calls one of those apps, because its runs would fail.

    Read from the live cluster, so a new app is covered without editing a list. An
    ExternalSecret's template shows the database host without reading any secret.
    """
    db_secrets: dict[str, set[str]] = {}
    for es in items("externalsecrets", "-A"):
        target = es["spec"].get("target", {})
        if DB_HOST in json.dumps(target.get("template", {})):
            db_secrets.setdefault(es["metadata"]["namespace"], set()).add(target.get("name") or es["metadata"]["name"])
    scalers = {(s["metadata"]["namespace"], s["spec"]["scaleTargetRef"]["name"]): s["metadata"]["name"]
               for s in items("scaledobjects", "-A")}

    apps, cronjobs, others = [], [], []
    for w in items("deployments,statefulsets,daemonsets,cronjobs", "-A"):
        meta = w["metadata"]
        namespace, name = meta["namespace"], meta["name"]
        kopia = any(o["kind"] == "KopiaMaintenance" for o in meta.get("ownerReferences", []))
        needs = uses(pod_spec(w), db_secrets.get(namespace, set())) + (["backup"] if kopia else [])
        if not needs:
            if w["kind"] == "CronJob" and not w["spec"].get("suspend"):
                others.append(w)
            continue
        if w["kind"] == "CronJob":
            if not w["spec"].get("suspend"):
                cronjobs.append({"namespace": namespace, "name": name, "uses": needs})
        elif w["kind"] == "DaemonSet":
            raise Stop(f"DaemonSet {namespace}/{name} uses {' and '.join(needs)}; this script can't stop a DaemonSet")
        elif w["spec"].get("replicas", 1) > 0:
            hr, ks = flux_owner(w)
            apps.append({"kind": w["kind"].lower(), "namespace": namespace, "name": name, "uses": needs,
                         "replicas": w["spec"].get("replicas", 1), "hr": hr, "ks": ks,
                         "scaler": scalers.get((namespace, name)), "nfs": sorted(
                             v["nfs"]["path"] for v in pod_spec(w).get("volumes", []) if "nfs" in v)})
    for w in others:
        text = json.dumps(pod_spec(w))
        if calls := [a["name"] for a in apps if f"//{a['name']}.{a['namespace']}.svc" in text]:
            cronjobs.append({"namespace": w["metadata"]["namespace"], "name": w["metadata"]["name"], "uses": calls})
    return apps, cronjobs


def still_running(state: dict) -> str:
    """Why the stopped apps can't be trusted to stay off, or nothing."""
    live = {(w["kind"].lower(), w["metadata"]["namespace"], w["metadata"]["name"]): w
            for w in items("deployments,statefulsets", "-A")}
    back = [f"{a['namespace']}/{a['name']}" for a in state["apps"]
            if (w := live.get((a["kind"], a["namespace"], a["name"])))
            and (w["spec"]["replicas"] or w.get("status", {}).get("replicas"))]
    if back:
        return f"still running: {', '.join(back)}"
    pods = [f"{p['metadata']['namespace']}/{p['metadata']['name']}" for p in items("pods", "-A")
            if p["status"]["phase"] in ("Running", "Pending") and any("nfs" in v for v in p["spec"].get("volumes", []))]
    return f"pods still mount the NAS: {', '.join(pods)}" if pods else ""


def db_clients() -> str:
    query = ("select string_agg(distinct datname, ', ') from pg_stat_activity "
             "where backend_type = 'client backend' and client_addr is not null")
    names = pve(f"pct exec {CT_DB} -- su postgres -c \"psql -At -c \\\"{query}\\\"\"").strip()
    return f"databases with open connections: {names}" if names else ""


def port_problem(host: str, port: int) -> str:
    try:
        with socket.create_connection((host, port), timeout=5):
            return ""
    except OSError as error:
        return f"{host}:{port} does not answer ({error})"


# ─── Flux and scaling ────────────────────────────────────────────────────────


def flux(action: str, kind: str, refs: list[str]) -> None:
    by_namespace: dict[str, list[str]] = {}
    for ref in refs:
        namespace, name = ref.split("/")
        by_namespace.setdefault(namespace, []).append(name)
    for namespace, names in sorted(by_namespace.items()):
        # resume waits for each reconcile. A slow one is no reason to stop; the final check decides.
        change(["flux", "-n", namespace, action, kind, *names, "--timeout=5m"], check=action == "suspend", timeout=400)


def suspend_flux(state: dict, hrs: list[str], kss: list[str]) -> None:
    """Suspend what isn't suspended yet and remember it, ks first so it can't put the HR back."""
    for key, kind, refs in (("ks", "kustomization", kss), ("hr", "helmrelease", hrs)):
        live = {f"{o['metadata']['namespace']}/{o['metadata']['name']}" for o in
                items(f"{kind}s.{'kustomize' if key == 'ks' else 'helm'}.toolkit.fluxcd.io", "-A")
                if not o["spec"].get("suspend")}
        new = sorted(set(refs) & live)
        if new:
            state[key] = sorted(set(state.get(key, [])) | set(new))
            save_state(state)
            flux("suspend", kind, new)


def resume_flux(state: dict, only: list[str] | None = None) -> None:
    """Resume what this script suspended, and forget an object only once it really resumed."""
    for key, kind in (("hr", "helmrelease"), ("ks", "kustomization")):
        refs = [r for r in state.get(key, []) if only is None or r in only]
        if not refs:
            continue
        flux("resume", kind, refs)
        if DRY_RUN:
            continue
        still = {f"{o['metadata']['namespace']}/{o['metadata']['name']}" for o in
                 items(f"{kind}s.{'kustomize' if key == 'ks' else 'helm'}.toolkit.fluxcd.io", "-A") if o["spec"].get("suspend")}
        state[key] = [r for r in state[key] if r not in refs or r in still]
        save_state(state)
        if stuck := sorted(still & set(refs)):
            raise Stop(f"still suspended: {', '.join(stuck)}. Run the same command again")


def scale(kind: str, namespace: str, name: str, replicas: int) -> None:
    change(["kubectl", "-n", namespace, "scale", kind, name, f"--replicas={replicas}"])


def annotate_pause(app: dict, value: str | None) -> None:
    setting = f"{PAUSE}={value}" if value is not None else f"{PAUSE}-"
    change(["kubectl", "-n", app["namespace"], "annotate", "scaledobject", app["scaler"], setting,
            "--overwrite", f"--field-manager={MANAGER}"])


# ─── One node ────────────────────────────────────────────────────────────────

ROOK_HR, ROOK_KS = "rook-ceph/rook-ceph-operator", "rook-ceph/rook-ceph"


def check_before(node: str, state: dict) -> dict[str, dict]:
    """Refuse to start unless the cluster can lose this node."""
    step("Checks")
    found = nodes()
    if node not in found:
        raise Stop(f"no node named {node}; there are {', '.join(sorted(found))}")
    if state["prepared"] or state.get("noout"):
        say("  skipped: this maintenance is already under way")
        return found
    problems = [f"{name} is not Ready" for name, n in found.items() if not ready_condition(n)]
    problems += [f"{name} is cordoned" for name, n in found.items() if n["spec"].get("unschedulable")]
    problems += [p for p in (etcd_problem([node_ip(n) for n in found.values()]), ceph_healthy_problem()) if p]
    if noout_is_set():
        problems.append("Ceph noout is already set by someone else")
    problems += upgrades_running()
    problems += [f"backup {job} is running, wait for it" for job in running_backups()]
    if problems:
        raise Stop("not safe to start:\n  - " + "\n  - ".join(problems))
    say(f"  {len(found)} nodes Ready, etcd answers on all, Ceph is healthy, no backup or upgrade is running")
    return found


def node_plan(node: str) -> None:
    say(f"  - Ceph: set noout and suspend Rook, so nothing is rebuilt while {node} is away")
    say(f"  - {node}: cordon it, move its pods, wait until its volumes are detached")
    if node == PVE_NODE:
        say(f"  - Jellyfin and gpu-probe need the GPU in {node}, so they wait until it is back")


def take_out(node: str, state: dict) -> None:
    step("Ceph: no rebuilding while the node is away")
    state["noout"] = True
    save_state(state)
    change(["kubectl", "-n", "rook-ceph", "exec", "deploy/rook-ceph-tools", "--", "ceph", "osd", "set", "noout"])
    suspend_flux(state, [ROOK_HR], [ROOK_KS])
    state["rook"] = True
    save_state(state)
    scale("deployment", "rook-ceph", "rook-ceph-operator", 0)

    step(f"Move everything off {node}")
    change(["kubectl", "cordon", node])
    drain = ["kubectl", "drain", node, "--ignore-daemonsets", "--delete-emptydir-data"]
    # Apps go first: their volumes can only be unmounted while the storage pods still run.
    change([*drain, f"--pod-selector={NOT_CEPH_PODS}", "--timeout=300s"], timeout=330)
    # When the storage driver's leader lived here, a new one takes over after its 137 s lease.
    wait(f"all volumes detached from {node}",
         lambda: f"{n} still attached" if (n := attached_volumes(node)) else "", 8)
    change([*drain, f"--pod-selector={CEPH_PODS}", "--timeout=180s"], timeout=210)
    state["prepared"] = True
    save_state(state)


def put_back(node: str, state: dict) -> None:
    step(f"Wait for {node}")
    wait(f"{node} Ready", lambda: "" if ready_condition(nodes()[node]) else "not Ready yet", 15)
    wait("etcd on every node", lambda: etcd_problem([node_ip(n) for n in nodes().values()]), 10)
    state["prepared"] = False
    save_state(state)
    change(["kubectl", "uncordon", node])

    step("Ceph: back to normal")
    resume_flux(state, [ROOK_HR, ROOK_KS])
    if state.get("rook"):
        scale("deployment", "rook-ceph", "rook-ceph-operator", 1)
        state["rook"] = False
        save_state(state)
    wait("all Ceph data back in sync", lambda: pgs_problem(ceph_status()), 30)
    if state.get("noout"):
        change(["kubectl", "-n", "rook-ceph", "exec", "deploy/rook-ceph-tools", "--", "ceph", "osd", "unset", "noout"])
        state["noout"] = False
        save_state(state)
    wait("Ceph healthy", ceph_healthy_problem, 15)
    if node == PVE_NODE:
        wait("the GPU is offered to pods again",
             lambda: "" if int(nodes()[node]["status"]["allocatable"].get("gpu.intel.com/i915", "0")) else "no GPU yet", 10)


def leftovers() -> str:
    """Pods that are not Ready and Flux objects that are suspended or not Ready."""
    bad = []
    for p in items("pods", "-A"):
        phase = p["status"]["phase"]
        # A crash-looping pod still has the phase Running.
        if phase != "Succeeded" and not (phase == "Running" and ready_condition(p)):
            bad.append(f"{p['metadata']['namespace']}/{p['metadata']['name']} is {phase}{', not Ready' * (phase == 'Running')}")
    for kind in ("kustomizations.kustomize.toolkit.fluxcd.io", "helmreleases.helm.toolkit.fluxcd.io"):
        for o in items(kind, "-A"):
            ref = f"{o['kind']} {o['metadata']['namespace']}/{o['metadata']['name']}"
            if o["spec"].get("suspend"):
                bad.append(f"{ref} is suspended")
            elif not ready_condition(o):
                bad.append(f"{ref} is not Ready")
    return "; ".join(bad)


def close_state() -> None:
    step("Final check")
    try:
        wait("every pod Ready, nothing suspended, Flux Ready", leftovers, 3)
    except Stop as error:
        # Everything this script changed is undone by now, so this is for a person to look at.
        say(f"  LOOK AT THIS: {error}")
    change(["kubectl", "-n", STATE_NS, "delete", "configmap", STATE_NAME, "--ignore-not-found"])


def node_prepare(node: str, yes: bool) -> None:
    state = open_state("node", node)
    check_before(node, state)
    say(f"  {capacity_warning(node, set())}")
    step(f"Plan: take {node} out")
    node_plan(node)
    confirm(yes)
    take_out(node, state)
    say(f"\n{node} is empty. Next: `just node-off {node}`, then `just node-return {node}` once it is running again.")


def node_off(node: str, yes: bool, reboot: bool) -> None:
    state = need_state("node", node)
    ip = node_ip(nodes()[node])
    guard_off(node, state)
    step(f"Plan: {'reboot' if reboot else 'shut down'} {node} ({ip})")
    confirm(yes)
    shut_node(node, ip, reboot)
    if reboot:
        say(f"\n{node} is restarting. Next: `just node-return {node}`.")
        return
    if node != PVE_NODE:
        say(f"\nBefore you unplug or open {node}, check that its power light is off.")
    say(f"Next: start it again when you are done, then `just node-return {node}`.")


def guard_off(node: str, state: dict) -> None:
    if not state["prepared"]:
        raise Stop(f"{node} is not prepared yet; run `just {state['scope']}-prepare` again, it continues where it stopped")
    others = {name: n for name, n in nodes().items() if name != node}
    problems = [f"{name} is not Ready" for name, n in others.items() if not ready_condition(n)]
    problems += [p for p in (etcd_problem([node_ip(n) for n in others.values()]),) if p]
    if attached := attached_volumes(node):
        problems.append(f"{attached} volumes are still attached to {node}")
    if not noout_is_set():
        problems.append("Ceph noout is not set")
    if problems:
        raise Stop("not safe to turn off:\n  - " + "\n  - ".join(problems))


def shut_node(node: str, ip: str, reboot: bool = False) -> None:
    if not ready_condition(nodes()[node]) and port_problem(ip, 50000):
        say(f"  {node} is already off")
        return
    talos = ["talosctl", "-n", ip, "-e", ip]
    boot = nodes()[node]["status"]["nodeInfo"]["bootID"]
    change([*talos, "etcd", "forfeit-leadership"], check=False)
    # A kexec reboot skips the firmware and leaves the GPU in k8s-0 unusable.
    change([*talos, "reboot", "--mode=powercycle", "--wait=false"] if reboot else [*talos, "shutdown", "--wait=false"])

    def running() -> str:
        # A fast reboot can finish before Kubernetes notices the node was away.
        n = nodes()[node]
        return "still running" if ready_condition(n) and n["status"]["nodeInfo"]["bootID"] == boot else ""

    wait(f"{node} gone", running, 10)
    if reboot:
        return
    # Kubernetes loses the node seconds before the machine is off.
    if node == PVE_NODE:
        wait(f"the {node} VM stopped", lambda: "" if guests()[VM_NODE] == "stopped" else "still running", 10)
    else:
        wait(f"{node} silent on the network", lambda: "" if port_problem(ip, 50000) else "still shutting down", 5)


def node_return(node: str, yes: bool) -> None:
    state = need_state("node", node)
    step(f"Plan: put {node} back")
    say("  - wait for the node and etcd, uncordon it")
    say("  - resume Rook, wait until Ceph is in sync, unset noout")
    confirm(yes)
    if node == PVE_NODE:
        start_guests([VM_NODE])
    put_back(node, state)
    close_state()
    say(f"\n{node} is back in service.")


# ─── All of pve ──────────────────────────────────────────────────────────────

VOLSYNC_HR = VOLSYNC_KS = "volsync-system/volsync"


def pve_prepare(yes: bool, ignore_nas_jobs: bool) -> None:
    state = open_state("pve", PVE_NODE)
    check_before(PVE_NODE, state)
    if guests()[VM_NAS] == "running":
        check_nas_idle(ignore_nas_jobs)
    # Added to what is already saved: a half-finished return may have started some apps again.
    live_apps, live_cronjobs = find_apps()
    for key, found in (("apps", live_apps), ("cronjobs", live_cronjobs)):
        saved = state.setdefault(key, [])
        known = {(a.get("kind"), a["namespace"], a["name"]) for a in saved}
        saved += [a for a in found if (a.get("kind"), a["namespace"], a["name"]) not in known]
    apps, cronjobs = state["apps"], state["cronjobs"]
    say(f"  {capacity_warning(PVE_NODE, {(a['namespace'], a['name']) for a in apps})}")

    step("Plan: take pve out, with db.internal, the NAS and k8s-0 on it")
    say("  - suspend VolSync and these CronJobs: " + ", ".join(c["name"] for c in cronjobs))
    say(f"  - stop {len(apps)} apps and keep them at 0:")
    for a in apps:
        say(f"      {a['namespace'] + '/' + a['name']:<34} {' + '.join(a['uses']):<9} {'KEDA paused' if a['scaler'] else ''}")
    node_plan(PVE_NODE)
    confirm(yes)

    step("Suspend backups")
    suspend_flux(state, [VOLSYNC_HR], [VOLSYNC_KS])
    state["volsync"] = True
    save_state(state)
    scale("deployment", "volsync-system", "volsync", 0)
    for c in cronjobs:
        change(["kubectl", "-n", c["namespace"], "patch", "cronjob", c["name"], "--type=merge",
                f"--field-manager={MANAGER}", "-p", '{"spec":{"suspend":true}}'])

    step("Stop the apps")
    # Both would put an app back: Flux on its next reconcile, KEDA on its next poll.
    suspend_flux(state, [a["hr"] for a in apps if a["hr"]], [a["ks"] for a in apps if a["ks"]])
    for a in apps:
        if a["scaler"]:
            annotate_pause(a, "0")
        scale(a["kind"], a["namespace"], a["name"], 0)
    wait("every app stopped", lambda: still_running(state), 8)
    if not DRY_RUN:
        say(f"  checking for {HOLD_SECONDS} s that nothing starts them again")
        time.sleep(HOLD_SECONDS)
        if problem := still_running(state) or db_clients():
            raise Stop(f"{problem}. Something started again after it was stopped; find out what before turning anything off")
        say("    all apps stayed at 0, no database connection is open")

    take_out(PVE_NODE, state)
    say("\npve can go down. Next: `just pve-off`, then `just pve-return` once pve is running again.")


def guests() -> dict[str, str]:
    """Status by ID, for the guests this script knows."""
    return {i: pve(f"{tool} status {i}").split()[-1] for tool, i in (("qm", VM_NODE), ("pct", CT_DB), ("qm", VM_NAS))}


def start_guests(wanted: list[str]) -> None:
    wait("pve answers", lambda: "" if pve("echo up", check=False).strip() == "up" else "no answer yet", 15)
    for guest in wanted:
        if guests()[guest] != "running":
            change(["ssh", "-o", "BatchMode=yes", PVE, f"{'pct' if guest == CT_DB else 'qm'} start {guest}"], check=False)


def pve_off(yes: bool, ignore_nas_jobs: bool) -> None:
    state = need_state("pve", PVE_NODE)
    guard_off(PVE_NODE, state)
    before = guests()
    if problem := still_running(state) or (db_clients() if before[CT_DB] == "running" else ""):
        raise Stop(f"not safe to turn off: {problem}")
    if before[VM_NAS] == "running":
        check_nas_idle(ignore_nas_jobs)
    step("Plan: shut down k8s-0, then db.internal, then the NAS")
    say("  pve itself stays on, so memory settings can be changed now")
    confirm(yes)
    if before[VM_NODE] == "running":
        shut_node(PVE_NODE, node_ip(nodes()[PVE_NODE]))
    # The default timeout could cut the NAS off while it exports its pool.
    for tool, guest in (("pct", CT_DB), ("qm", VM_NAS)):
        if before[guest] == "stopped":
            continue
        change(["ssh", "-o", "BatchMode=yes", PVE, f"{tool} shutdown {guest} --timeout 600"], timeout=660)
    say(f"\nAll three are off. To turn off pve as well: ssh {PVE} poweroff")
    say("They start by themselves with pve. Next: `just pve-return`.")


def nas_check(state: dict) -> None:
    """Mount every share the apps use and require files in it.

    A locked or missing pool can leave empty folders behind, and an app that sees an
    empty library may drop its entries.
    """
    paths = sorted({p for a in state["apps"] for p in a["nfs"]})
    if not paths:
        return
    pod = {"apiVersion": "v1", "kind": "Pod", "metadata": {"name": "maintenance-nas-check", "namespace": STATE_NS},
           "spec": {"restartPolicy": "Never", "automountServiceAccountToken": False,
                    # The user most of the apps run as.
                    "securityContext": {"runAsUser": 1000, "runAsGroup": 1000}, "containers": [{
               "name": "check", "image": "docker.io/library/busybox:1.37",
               "command": ["sh", "-c", 'for d in /nas/*; do ls -A "$d" >/tmp/ls || exit 2; [ -s /tmp/ls ] || exit 1; done'],
               "resources": {"requests": {"cpu": "10m", "memory": "16Mi"}, "limits": {"memory": "64Mi"}},
               "volumeMounts": [{"name": f"share-{i}", "mountPath": f"/nas/{i}", "readOnly": True} for i in range(len(paths))]}],
               "volumes": [{"name": f"share-{i}", "nfs": {"server": NAS_HOST, "path": p, "readOnly": True}}
                           for i, p in enumerate(paths)]}}
    delete = ["kubectl", "-n", STATE_NS, "delete", "pod", "maintenance-nas-check", "--ignore-not-found", "--wait=true"]
    say(f"  shares to check: {', '.join(paths)}")
    change(delete)
    change(["kubectl", "apply", "-f", "-"], stdin=json.dumps(pod))

    def result() -> str:
        phase = kube("-n", STATE_NS, "get", "pod", "maintenance-nas-check")["status"]["phase"]
        return "" if phase in ("Succeeded", "Failed") else f"check pod is {phase}"

    try:
        wait("every share mounts and has files", result, 5)
        if not DRY_RUN:
            ended = kube("-n", STATE_NS, "get", "pod", "maintenance-nas-check")["status"]
            if ended["phase"] == "Failed":
                code = ended["containerStatuses"][0]["state"]["terminated"]["exitCode"]
                raise Stop("a NAS share is empty; check in TrueNAS that the pool is unlocked before starting any app"
                           if code == 1 else "a NAS share can't be read by user 1000; check its permissions in TrueNAS")
    finally:
        change(delete, check=False)


def start_apps(state: dict) -> None:
    """Start in small batches, so the small nodes don't start everything at once."""
    apps = list(state["apps"])
    failed = []
    for i in range(0, len(apps), BATCH):
        batch = apps[i:i + BATCH]
        for a in batch:
            if a["scaler"]:
                annotate_pause(a, None)
            scale(a["kind"], a["namespace"], a["name"], a["replicas"])

        def starting(batch: list[dict] = batch) -> str:
            waiting = [a["name"] for a in batch if kube("-n", a["namespace"], "get", a["kind"], a["name"])
                       .get("status", {}).get("readyReplicas", 0) < a["replicas"]]
            return f"not ready yet: {', '.join(waiting)}" if waiting else ""

        try:
            wait(", ".join(a["name"] for a in batch), starting, 8)
        except Stop as error:
            say(f"    {error}")
            failed += batch
            continue
        state["apps"] = [a for a in state["apps"] if a not in batch]
        save_state(state)
    if failed:
        raise Stop(f"these did not become ready: {', '.join(a['namespace'] + '/' + a['name'] for a in failed)}. "
                   "Fix them, then run `just pve-return` again")


def pve_return(yes: bool) -> None:
    state = need_state("pve", PVE_NODE)
    step("Plan: bring pve back")
    say("  - start the NAS, db.internal and k8s-0 if they are off, and check that every NAS share has files")
    say("  - put k8s-0 back into the cluster and wait until Ceph is in sync")
    say(f"  - start {len(state['apps'])} apps, {BATCH} at a time, then the backups")
    confirm(yes)

    step("NAS and database")
    start_guests([VM_NAS, CT_DB, VM_NODE])
    wait("the NAS serves NFS", lambda: port_problem(NAS_HOST, 2049), 15)
    wait("db.internal accepts connections", lambda: port_problem(DB_HOST, 5432), 10)
    if state["apps"]:
        nas_check(state)

    put_back(PVE_NODE, state)

    step("Start the apps")
    resume_flux(state)
    start_apps(state)

    step("Backups")
    if state.get("volsync"):
        scale("deployment", "volsync-system", "volsync", 1)
        state["volsync"] = False
        save_state(state)
    for c in list(state["cronjobs"]):
        change(["kubectl", "-n", c["namespace"], "patch", "cronjob", c["name"], "--type=merge",
                f"--field-manager={MANAGER}", "-p", '{"spec":{"suspend":false}}'])
        state["cronjobs"].remove(c)
        save_state(state)
    close_state()
    say("\npve and everything on it is back in service.")


# ─── Status and command line ─────────────────────────────────────────────────


def status() -> None:
    state = load_state()
    if state is None:
        say("No maintenance is open.")
    else:
        say(f"Open: {state['scope']} maintenance of {state['node']} since {state['started']}, "
            f"{'prepared' if state['prepared'] else 'NOT fully prepared'}.")
        for key, label in (("apps", "apps held at 0"), ("cronjobs", "CronJobs suspended")):
            if state.get(key):
                say(f"  {label}: {', '.join(a['namespace'] + '/' + a['name'] for a in state[key])}")
        for key in ("ks", "hr"):
            if state.get(key):
                say(f"  {key} suspended: {', '.join(state[key])}")
    say("\nCluster now:")
    for name, n in sorted(nodes().items()):
        ready = "Ready" if ready_condition(n) else "NOT Ready"
        cordoned = ", cordoned" if n["spec"].get("unschedulable") else ""
        say(f"  {name}: {ready}{cordoned}, {attached_volumes(name)} volumes attached")
    say(f"  Ceph: {ceph_healthy_problem() or 'healthy'}{', noout set' if noout_is_set() else ''}")
    if state and state.get("apps"):
        say(f"  Stopped apps: {still_running(state) or 'all still at 0'}")


def main() -> int:
    global DRY_RUN
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("node-prepare", "node-off", "node-return", "pve-prepare", "pve-off", "pve-return", "status"):
        sub = commands.add_parser(name)
        if name.startswith("node-"):
            sub.add_argument("node")
        if name == "node-off":
            sub.add_argument("--reboot", action="store_true", help="restart the node instead of leaving it off")
        if name in ("pve-prepare", "pve-off"):
            sub.add_argument("--ignore-nas-jobs", action="store_true",
                             help="go on while the NAS runs a scrub, rsync or disk test")
        if name != "status":
            sub.add_argument("--yes", action="store_true", help="skip the question")
            sub.add_argument("--dry-run", action="store_true", help="print the commands, run none")
    args = parser.parse_args()
    DRY_RUN = getattr(args, "dry_run", False)
    try:
        if args.command == "status":
            status()
        elif args.command == "node-off":
            node_off(args.node, args.yes, args.reboot)
        elif args.command.startswith("node-"):
            {"node-prepare": node_prepare, "node-return": node_return}[args.command](args.node, args.yes)
        elif args.command == "pve-return":
            pve_return(args.yes)
        else:
            {"pve-prepare": pve_prepare, "pve-off": pve_off}[args.command](args.yes, args.ignore_nas_jobs)
    except Stop as error:
        print(f"\nSTOPPED: {error}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\nSTOPPED by you. Run the same command again to continue, or the -return command to undo.", file=sys.stderr)
        return 130
    return 0


if __name__ == "__main__":
    sys.exit(main())
