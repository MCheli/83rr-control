"""Pure transforms from raw source JSON to what the API returns.

Nothing here does I/O, so the tests feed it fixture dicts directly.
"""

import re
from datetime import UTC, datetime
from typing import Any

# Waiting reasons that mean a pod is stuck in a restart or pull loop.
BAD_WAITING = {
    "CrashLoopBackOff",
    "ImagePullBackOff",
    "ErrImagePull",
    "CreateContainerConfigError",
    "CreateContainerError",
    "RunContainerError",
    "InvalidImageName",
}
RECENT_RESTART_SECONDS = 3600
# A node reboot restarts every container once, and pods whose dependencies come up later back
# off a few times. Restarts up to this long after boot are the boot, not a problem, as long as
# the pod is ready again (after the Dec 9 2026 kernel-update reboot every pod showed red).
BOOT_SETTLE_SECONDS = 15 * 60
BOOT_SHUTDOWN_SECONDS = 30 * 60
WORKLOAD_KINDS = {"Deployment", "StatefulSet", "DaemonSet", "Pod", "Job", "CronJob", "Cluster"}


def parse_time(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def iso(value: datetime | None) -> str | None:
    return value.astimezone(UTC).isoformat().replace("+00:00", "Z") if value else None


def short_image(image: str) -> str:
    """`ghcr.io/mcheli/app:latest@sha256:abcdef…` -> `latest@abcdef1`."""
    digest = ""
    if "@" in image:
        image, digest = image.split("@", 1)
        digest = digest.split(":", 1)[-1][:7]
    name = image.rsplit("/", 1)[-1]
    tag = name.split(":", 1)[1] if ":" in name else ""
    if tag and digest:
        return f"{tag}@{digest}"
    return tag or (f"@{digest}" if digest else "latest")


def image_repo(image: str) -> str:
    image = image.split("@", 1)[0]
    head, _, last = image.rpartition("/")
    return f"{head}/{last.split(':', 1)[0]}" if head else last.split(":", 1)[0]


# ---------------------------------------------------------------- pods/nodes


def _owner(meta: dict) -> str | None:
    refs = meta.get("ownerReferences") or []
    if not refs:
        return None
    ref = refs[0]
    kind, name = ref.get("kind", ""), ref.get("name", "")
    template_hash = (meta.get("labels") or {}).get("pod-template-hash")
    if kind == "ReplicaSet" and template_hash and name.endswith(f"-{template_hash}"):
        return f"Deployment/{name[: -len(template_hash) - 1]}"
    return f"{kind}/{name}"


AGENT_RUNNER_LABEL = ("app.kubernetes.io/name", "agent-runner")


def is_agent_run(meta: dict) -> bool:
    """A session-dispatch k3s session run: a Job's pod labelled app.kubernetes.io/name=agent-runner
    (namespace `agents`). Its end, success or failure, is the run's result, not a broken service."""
    key, value = AGENT_RUNNER_LABEL
    refs = meta.get("ownerReferences") or []
    labelled = (meta.get("labels") or {}).get(key) == value
    return labelled and any(r.get("kind") == "Job" for r in refs)


def boot_restart(last_restart: datetime | None, boot_at: datetime | None) -> bool:
    """True when the pod's last restart was the node booting (within the settle window)."""
    if not last_restart or not boot_at:
        return False
    # Containers stopped by the shutdown can carry a finish time a little before the boot.
    return -BOOT_SHUTDOWN_SECONDS <= (last_restart - boot_at).total_seconds() <= BOOT_SETTLE_SECONDS


def pod_view(pod: dict, now: datetime, boot_at: datetime | None = None) -> dict:
    """boot_at: when the node last booted (None if unknown: every recent restart then counts)."""
    meta = pod.get("metadata", {})
    spec = pod.get("spec", {})
    status = pod.get("status", {})
    statuses = status.get("containerStatuses") or []
    containers = spec.get("containers") or []

    restarts = sum(int(c.get("restartCount", 0)) for c in statuses)
    ready = sum(1 for c in statuses if c.get("ready"))
    waiting = next(
        (
            c["state"]["waiting"].get("reason")
            for c in statuses
            if (c.get("state") or {}).get("waiting")
        ),
        None,
    )
    last_restart = max(
        (
            t
            for t in (
                parse_time(((c.get("lastState") or {}).get("terminated") or {}).get("finishedAt"))
                for c in statuses
            )
            if t
        ),
        default=None,
    )
    created = parse_time(meta.get("creationTimestamp"))
    phase = status.get("phase", "Unknown")
    # A failed agent run is a finished run (its result is in session-dispatch), not a failing pod.
    finished_run = phase == "Failed" and is_agent_run(meta)
    if finished_run:
        display = "Finished"
    elif meta.get("deletionTimestamp"):
        display = "Terminating"
    elif waiting:
        display = waiting
    else:
        display = phase

    recent_restart = bool(
        last_restart and (now - last_restart).total_seconds() < RECENT_RESTART_SECONDS
    )
    all_ready = bool(containers) and ready == len(containers)
    is_ready = phase == "Succeeded" or finished_run or all_ready
    after_boot = boot_restart(last_restart, boot_at)
    # Restarting = stuck in a back-off now, or restarted in the last hour, unless that restart
    # was the node booting and the pod has come back ready. The raw count stays in "restarts".
    restarting = waiting in BAD_WAITING or (recent_restart and not (after_boot and is_ready))
    return {
        "name": meta.get("name"),
        "namespace": meta.get("namespace"),
        "uid": meta.get("uid"),
        "phase": phase,
        "status": display,
        "finished_run": finished_run,
        "ready": f"{ready}/{len(containers)}",
        "is_ready": is_ready,
        "restarts": restarts,
        "last_restart": iso(last_restart),
        "boot_restart": after_boot,
        "restarting": restarting,
        "age_seconds": int((now - created).total_seconds()) if created else None,
        "created": iso(created),
        "images": [c.get("image", "") for c in containers],
        "owner": _owner(meta),
        "node": spec.get("nodeName"),
        "cpu_cores": None,
        "memory_bytes": None,
    }


def node_view(node: dict) -> dict:
    meta = node.get("metadata", {})
    status = node.get("status", {})
    conditions = [
        {
            "type": c.get("type"),
            "status": c.get("status"),
            "reason": c.get("reason"),
            "message": c.get("message"),
        }
        for c in status.get("conditions") or []
    ]
    ready = next((c["status"] == "True" for c in conditions if c["type"] == "Ready"), False)
    # Any pressure condition (MemoryPressure, DiskPressure, PIDPressure) that is True.
    problems = [c["type"] for c in conditions if c["type"] != "Ready" and c["status"] == "True"]
    info = status.get("nodeInfo") or {}
    return {
        "name": meta.get("name"),
        "ready": ready,
        "problems": problems,
        "conditions": conditions,
        "capacity": status.get("capacity") or {},
        "allocatable": status.get("allocatable") or {},
        "kubelet_version": info.get("kubeletVersion"),
        "os_image": info.get("osImage"),
        "kernel": info.get("kernelVersion"),
    }


def event_view(event: dict) -> dict:
    meta = event.get("metadata", {})
    obj = event.get("involvedObject") or event.get("regarding") or {}
    last = (
        parse_time(event.get("lastTimestamp"))
        or parse_time(event.get("eventTime"))
        or parse_time((event.get("series") or {}).get("lastObservedTime"))
        or parse_time(meta.get("creationTimestamp"))
    )
    return {
        "namespace": meta.get("namespace") or obj.get("namespace"),
        "object": f"{obj.get('kind', '')}/{obj.get('name', '')}",
        "reason": event.get("reason"),
        "message": (event.get("message") or event.get("note") or "")[:500],
        "count": event.get("count") or (event.get("series") or {}).get("count") or 1,
        "last_seen": iso(last),
    }


def events_view(events: list[dict], limit: int = 50) -> list[dict]:
    views = [event_view(e) for e in events]
    views.sort(key=lambda e: e["last_seen"] or "", reverse=True)
    return views[:limit]


# ---------------------------------------------------------------- Argo CD


def _history_entry(app_name: str, entry: dict) -> dict:
    source = entry.get("source") or {}
    sources = entry.get("sources") or ([source] if source else [])
    images = []
    for src in sources:
        images.extend((src.get("kustomize") or {}).get("images") or [])
    revision = entry.get("revision") or next(iter(entry.get("revisions") or []), None)
    initiated = entry.get("initiatedBy") or {}
    return {
        "app": app_name,
        "id": entry.get("id"),
        "revision": revision,
        "revision_short": (revision or "")[:7] or None,
        "deployed_at": entry.get("deployedAt"),
        "started_at": entry.get("deployStartedAt"),
        "images": images,
        "initiated_by": "automated" if initiated.get("automated") else initiated.get("username"),
    }


def app_workload_namespaces(app: dict) -> set[str]:
    resources = (app.get("status") or {}).get("resources") or []
    namespaces = {
        r["namespace"] for r in resources if r.get("namespace") and r.get("kind") in WORKLOAD_KINDS
    }
    if not resources:
        dest = (app.get("spec") or {}).get("destination", {}).get("namespace")
        if dest:
            namespaces.add(dest)
    return namespaces


def app_view(app: dict, pods: list[dict] | None) -> dict:
    meta = app.get("metadata", {})
    spec = app.get("spec") or {}
    status = app.get("status") or {}
    name = meta.get("name")
    sync = status.get("sync") or {}
    health = status.get("health") or {}
    op = status.get("operationState") or {}
    history = [_history_entry(name, h) for h in status.get("history") or []]
    history.sort(key=lambda h: h["deployed_at"] or "", reverse=True)
    images = (status.get("summary") or {}).get("images") or []
    source = spec.get("source") or next(iter(spec.get("sources") or []), {})

    namespaces = sorted(app_workload_namespaces(app))
    app_pods = None
    if pods is not None:
        app_pods = [p for p in pods if p["namespace"] in namespaces]

    last_deployed = (
        history[0]["deployed_at"] if history else op.get("finishedAt") or op.get("startedAt")
    )
    revision = sync.get("revision") or next(iter(sync.get("revisions") or []), None)
    return {
        "name": name,
        "project": spec.get("project"),
        "namespace": (spec.get("destination") or {}).get("namespace"),
        "namespaces": namespaces,
        "repo": source.get("repoURL"),
        "path": source.get("path") or source.get("chart"),
        "target_revision": source.get("targetRevision"),
        "sync": sync.get("status", "Unknown"),
        "revision": revision,
        "revision_short": (revision or "")[:7] or None,
        "health": health.get("status", "Unknown"),
        "health_message": health.get("message"),
        "operation": {
            "phase": op.get("phase"),
            "message": (op.get("message") or "")[:500] or None,
            "started_at": op.get("startedAt"),
            "finished_at": op.get("finishedAt"),
        }
        if op
        else None,
        "images": images,
        "image_tags": [short_image(i) for i in images],
        "last_deployed": last_deployed,
        "reconciled_at": status.get("reconciledAt"),
        "history": history[:10],
        "pods": app_pods,
        "pod_count": len(app_pods) if app_pods is not None else None,
        "pods_ready": sum(1 for p in app_pods if p["is_ready"]) if app_pods is not None else None,
        "restarts": sum(p["restarts"] for p in app_pods) if app_pods is not None else None,
    }


def deploys_view(apps: list[dict], limit: int = 100) -> list[dict]:
    entries: list[dict[str, Any]] = []
    for app in apps:
        name = app.get("metadata", {}).get("name")
        history = (app.get("status") or {}).get("history") or []
        entries.extend(_history_entry(name, h) for h in history)
    entries.sort(key=lambda h: h["deployed_at"] or "", reverse=True)
    return entries[:limit]


# ---------------------------------------------------------------- map

ARGOCD_APP_URL = "https://argocd.ops.markcheli.com/applications/argocd/{}"
APP_LABELS = (
    "app.kubernetes.io/instance",
    "argocd.argoproj.io/instance",
    "app.kubernetes.io/name",
    "app",
)
_QUANTITY = {
    "Ki": 1024, "Mi": 1024**2, "Gi": 1024**3, "Ti": 1024**4,
    "k": 1e3, "K": 1e3, "M": 1e6, "G": 1e9, "T": 1e12, "m": 1e-3,
}


def parse_quantity(value: str | int | float | None) -> float | None:
    """Kubernetes quantity (`512Mi`, `250m`, `2`) -> float, or None."""
    if value is None:
        return None
    text = str(value).strip()
    for suffix in sorted(_QUANTITY, key=len, reverse=True):
        if text.endswith(suffix):
            try:
                return float(text[: -len(suffix)]) * _QUANTITY[suffix]
            except ValueError:
                return None
    try:
        return float(text)
    except ValueError:
        return None


def _sum_limits(containers: list[dict], resource: str) -> float | None:
    """Pod limit for a resource; None unless every container sets one."""
    values = [
        parse_quantity(((c.get("resources") or {}).get("limits") or {}).get(resource))
        for c in containers
    ]
    if not values or any(v is None for v in values):
        return None
    return sum(values)


class AppIndex:
    """Finds the Argo CD application a pod belongs to.

    First by the workload (namespace, kind, name) in the app's resource list,
    then by namespace when only one app deploys workloads there.
    """

    def __init__(self, apps: list[dict]) -> None:
        self.by_workload: dict[tuple[str, str, str], str] = {}
        by_ns: dict[str, set[str]] = {}
        self.info: dict[str, dict] = {}
        for app in apps:
            name = app.get("metadata", {}).get("name")
            status = app.get("status") or {}
            history = sorted(
                (h.get("deployedAt") for h in status.get("history") or [] if h.get("deployedAt")),
                reverse=True,
            )
            op = status.get("operationState") or {}
            self.info[name] = {
                "sync": (status.get("sync") or {}).get("status", "Unknown"),
                "health": (status.get("health") or {}).get("status", "Unknown"),
                "last_deployed": history[0] if history else op.get("finishedAt"),
            }
            for r in status.get("resources") or []:
                if r.get("kind") in WORKLOAD_KINDS and r.get("namespace"):
                    self.by_workload[(r["namespace"], r["kind"], r.get("name", ""))] = name
            for ns in app_workload_namespaces(app):
                by_ns.setdefault(ns, set()).add(name)
        self.by_namespace = {
            ns: next(iter(names)) for ns, names in by_ns.items() if len(names) == 1
        }

    def find(self, namespace: str, owner: str | None) -> str | None:
        if owner and "/" in owner:
            kind, name = owner.split("/", 1)
            app = self.by_workload.get((namespace, kind, name))
            if app:
                return app
        return self.by_namespace.get(namespace)


def _health(view: dict) -> str:
    """ok / warn / bad / done: one word for the tile colour in the health view."""
    if view["phase"] == "Succeeded" or view.get("finished_run"):
        return "done"
    if view["phase"] == "Failed" or view["restarting"] or view["status"] in BAD_WAITING:
        return "bad"
    if not view["is_ready"] or view["status"] in ("Pending", "Terminating", "Unknown"):
        return "warn"
    return "ok"


def _container_views(spec: dict, status: dict) -> list[dict]:
    statuses = {c.get("name"): c for c in status.get("containerStatuses") or []}
    out = []
    for c in spec.get("containers") or []:
        st = statuses.get(c.get("name")) or {}
        state = st.get("state") or {}
        state_name = next(iter(state), None)
        out.append(
            {
                "name": c.get("name"),
                "image": c.get("image", ""),
                "ready": bool(st.get("ready")),
                "restarts": int(st.get("restartCount", 0)),
                "state": state_name,
                "reason": (state.get(state_name) or {}).get("reason") if state_name else None,
                "memory_limit_bytes": parse_quantity(
                    ((c.get("resources") or {}).get("limits") or {}).get("memory")
                ),
            }
        )
    return out


def map_pod_view(
    pod: dict,
    now: datetime,
    apps: AppIndex,
    rs_created: "RsIndex",
    usage: dict[str, dict],
    network: dict[tuple[str, str], dict],
    boot_at: datetime | None = None,
) -> dict:
    """One map tile: identity, health, deploy age and live usage of a pod."""
    view = pod_view(pod, now, boot_at)
    meta = pod.get("metadata", {})
    spec = pod.get("spec", {})
    status = pod.get("status", {})
    labels = meta.get("labels") or {}
    namespace = view["namespace"]

    app = apps.find(namespace, view["owner"])
    app_source = "argocd" if app else None
    if not app:
        app = next((labels[k] for k in APP_LABELS if labels.get(k)), None)
        app_source = "label" if app else "namespace"
        app = app or namespace

    # When the running revision was rolled out: the ReplicaSet behind a
    # Deployment is created once per rollout; other pods are recreated on one.
    deployed_at, revision, deploy_source = None, None, "pod"
    ref = next(iter(meta.get("ownerReferences") or []), {})
    if ref.get("kind") == "ReplicaSet":
        deployed_at, revision = rs_created.get((namespace, ref.get("name", "")), (None, None))
        if deployed_at:
            deploy_source = "replicaset"
    if not deployed_at:
        deployed_at = parse_time(meta.get("creationTimestamp"))

    u = usage.get(view["uid"]) or {}
    n = network.get((namespace, view["name"])) or {}
    containers = spec.get("containers") or []
    argo = apps.info.get(app) if app_source == "argocd" else None
    return {
        "uid": view["uid"],
        "name": view["name"],
        "namespace": namespace,
        "app": app,
        "app_source": app_source,
        "argocd_url": ARGOCD_APP_URL.format(app) if app_source == "argocd" else None,
        "argocd": argo,
        "phase": view["phase"],
        "status": view["status"],
        "ready": view["ready"],
        "is_ready": view["is_ready"],
        "health": _health(view),
        "restarts": view["restarts"],
        "last_restart": view["last_restart"],
        "boot_restart": view["boot_restart"],
        "restarting": view["restarting"],
        "created": view["created"],
        "age_seconds": view["age_seconds"],
        "deployed_at": iso(deployed_at),
        "deploy_age_seconds": int((now - deployed_at).total_seconds()) if deployed_at else None,
        "deploy_source": deploy_source,
        "revision": revision,
        "owner": view["owner"],
        "node": view["node"],
        "host_network": bool(spec.get("hostNetwork")),
        "images": view["images"],
        "containers": _container_views(spec, status),
        "memory_bytes": u.get("memory_bytes"),
        "memory_limit_bytes": _sum_limits(containers, "memory"),
        "cpu_cores": u.get("cpu_cores"),
        "cpu_limit_cores": _sum_limits(containers, "cpu"),
        "net_rx_bytes_per_s": n.get("rx"),
        "net_tx_bytes_per_s": n.get("tx"),
    }


RsIndex = dict[tuple[str, str], tuple[datetime | None, str | None]]


def replicaset_index(replicasets: list[dict]) -> RsIndex:
    """(namespace, name) -> (creation time, Deployment revision) for each ReplicaSet."""
    out: RsIndex = {}
    for rs in replicasets:
        meta = rs.get("metadata", {})
        revision = (meta.get("annotations") or {}).get("deployment.kubernetes.io/revision")
        out[(meta.get("namespace", ""), meta.get("name", ""))] = (
            parse_time(meta.get("creationTimestamp")),
            revision,
        )
    return out


# ---------------------------------------------------------------- Prometheus

POD_SLICE_RE = re.compile(r"pod([0-9a-f_]{36})\.slice$")


def pod_uid_from_cgroup(cgroup_id: str) -> str | None:
    """cAdvisor's pod-level cgroup id -> pod UID (underscores back to dashes)."""
    m = POD_SLICE_RE.search(cgroup_id or "")
    return m.group(1).replace("_", "-") if m else None


# ---------------------------------------------------------------- ntfy


def alert_view(msg: dict) -> dict:
    ts = msg.get("time")
    return {
        "id": msg.get("id"),
        "time": iso(datetime.fromtimestamp(ts, tz=UTC)) if ts else None,
        "epoch": ts,
        "title": msg.get("title"),
        "message": (msg.get("message") or "")[:600],
        "priority": msg.get("priority", 3),
        "tags": msg.get("tags") or [],
        "click": msg.get("click"),
    }
