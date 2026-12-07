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


def pod_view(pod: dict, now: datetime) -> dict:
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
    if meta.get("deletionTimestamp"):
        display = "Terminating"
    elif waiting:
        display = waiting
    else:
        display = phase

    recent_restart = bool(
        last_restart and (now - last_restart).total_seconds() < RECENT_RESTART_SECONDS
    )
    return {
        "name": meta.get("name"),
        "namespace": meta.get("namespace"),
        "uid": meta.get("uid"),
        "phase": phase,
        "status": display,
        "ready": f"{ready}/{len(containers)}",
        "is_ready": phase == "Succeeded" or (bool(containers) and ready == len(containers)),
        "restarts": restarts,
        "last_restart": iso(last_restart),
        "restarting": waiting in BAD_WAITING or recent_restart,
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
