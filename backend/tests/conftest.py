import json
import time
from datetime import datetime, timezone

import httpx
import pytest
from fastapi.testclient import TestClient

from app.cache import SourceCache
from app.config import Settings
from app.dashboard import Dashboard
from app.main import create_app
from app.sources import NtfySource, PrometheusSource

NOW = datetime(2026, 12, 7, 20, 0, 0, tzinfo=timezone.utc)
POD_UID = "71e68d1d-fb47-4645-aba4-1367517b1142"


def application(name="ntfy", sync="Synced", health="Healthy", namespace=None):
    namespace = namespace or name
    return {
        "metadata": {"name": name, "namespace": "argocd"},
        "spec": {
            "project": "homelab",
            "source": {
                "repoURL": "git@github.com:MCheli/homelab-k8s.git",
                "path": f"apps/{name}",
                "targetRevision": "main",
            },
            "destination": {"namespace": namespace},
        },
        "status": {
            "sync": {"status": sync, "revision": "abcdef1234567890"},
            "health": {"status": health},
            "summary": {"images": [f"ghcr.io/mcheli/{name}@sha256:0123456789abcdef"]},
            "resources": [
                {"kind": "Deployment", "namespace": namespace, "name": name},
                {"kind": "Service", "namespace": namespace, "name": name},
            ],
            "operationState": {
                "phase": "Succeeded",
                "message": "successfully synced",
                "startedAt": "2026-12-07T18:00:00Z",
                "finishedAt": "2026-12-07T18:00:05Z",
            },
            "history": [
                {
                    "id": 0,
                    "revision": "1111111aaaaaaa",
                    "deployedAt": "2026-12-07T15:00:00Z",
                    "source": {"path": f"apps/{name}"},
                },
                {
                    "id": 1,
                    "revision": "abcdef1234567890",
                    "deployedAt": "2026-12-07T18:00:05Z",
                    "deployStartedAt": "2026-12-07T18:00:00Z",
                    "initiatedBy": {"automated": True},
                    "source": {
                        "path": f"apps/{name}",
                        "kustomize": {"images": [f"ghcr.io/mcheli/{name}@sha256:0123"]},
                    },
                },
            ],
        },
    }


def pod(name="ntfy-6d5f7c9b8-x2x2x", namespace="ntfy", restarts=0, ready=True, waiting=None,
        last_restart=None, uid=POD_UID):
    state = {"waiting": {"reason": waiting}} if waiting else {"running": {}}
    last_state = {"terminated": {"finishedAt": last_restart}} if last_restart else {}
    return {
        "metadata": {
            "name": name,
            "namespace": namespace,
            "uid": uid,
            "creationTimestamp": "2026-12-07T14:00:00Z",
            "labels": {"pod-template-hash": "6d5f7c9b8"},
            "ownerReferences": [{"kind": "ReplicaSet", "name": "ntfy-6d5f7c9b8"}],
        },
        "spec": {"nodeName": "83rr-poweredge", "containers": [{"name": "ntfy", "image": "binwiederhier/ntfy:v2"}]},
        "status": {
            "phase": "Running",
            "containerStatuses": [
                {"name": "ntfy", "ready": ready, "restartCount": restarts, "state": state, "lastState": last_state}
            ],
        },
    }


NODE = {
    "metadata": {"name": "83rr-poweredge"},
    "status": {
        "conditions": [
            {"type": "MemoryPressure", "status": "False"},
            {"type": "DiskPressure", "status": "False"},
            {"type": "Ready", "status": "True", "reason": "KubeletReady"},
        ],
        "capacity": {"cpu": "56", "memory": "263855812Ki", "pods": "250"},
        "allocatable": {"cpu": "56", "memory": "263753412Ki", "pods": "250"},
        "nodeInfo": {"kubeletVersion": "v1.37.3+k3s1", "osImage": "Ubuntu 24.04.3 LTS"},
    },
}

EVENT = {
    "metadata": {"namespace": "ntfy", "creationTimestamp": "2026-12-07T19:00:00Z"},
    "involvedObject": {"kind": "Pod", "name": "ntfy-6d5f7c9b8-x2x2x"},
    "reason": "BackOff",
    "message": "Back-off restarting failed container",
    "count": 3,
    "lastTimestamp": "2026-12-07T19:30:00Z",
}


REPLICASET = {
    "metadata": {
        "name": "ntfy-6d5f7c9b8",
        "namespace": "ntfy",
        "creationTimestamp": "2026-12-07T13:55:00Z",
        "annotations": {"deployment.kubernetes.io/revision": "7"},
    }
}


class FakeKube:
    def __init__(self, apps=None, pods=None, nodes=None, events=None, replicasets=None, fail=()):
        self.data = {
            "applications": apps if apps is not None else [application(), application("tasks", "OutOfSync", "Degraded")],
            "pods": pods if pods is not None else [pod(), pod("tasks-1", "tasks", restarts=4, waiting="CrashLoopBackOff", uid="u-2")],
            "nodes": nodes if nodes is not None else [NODE],
            "warning_events": events if events is not None else [EVENT],
            "replicasets": replicasets if replicasets is not None else [REPLICASET],
        }
        self.fail = set(fail)
        self.calls = {k: 0 for k in self.data}

    def _get(self, key):
        self.calls[key] += 1
        if key in self.fail:
            raise RuntimeError(f"{key} forbidden")
        return self.data[key]

    def applications(self):
        return self._get("applications")

    def pods(self):
        return self._get("pods")

    def nodes(self):
        return self._get("nodes")

    def warning_events(self):
        return self._get("warning_events")

    def replicasets(self):
        return self._get("replicasets")


def prom_handler(request: httpx.Request) -> httpx.Response:
    q = request.url.params.get("query", "")

    def vec(*items):
        return httpx.Response(200, json={"status": "success", "data": {"resultType": "vector", "result": list(items)}})

    def sample(value, **labels):
        return {"metric": labels, "value": [time.time(), str(value)]}

    if "node_filesystem_size_bytes" in q:
        return vec(sample(100, mountpoint="/"), sample(1000, mountpoint="/data"), sample(4000, mountpoint="/storage"))
    if "node_filesystem_avail_bytes" in q:
        return vec(sample(50, mountpoint="/"), sample(100, mountpoint="/data"), sample(2000, mountpoint="/storage"))
    if "container_network_receive_bytes_total" in q:
        return vec(sample(2048, namespace="ntfy", pod="ntfy-6d5f7c9b8-x2x2x"))
    if "container_network_transmit_bytes_total" in q:
        return vec(sample(4096, namespace="ntfy", pod="ntfy-6d5f7c9b8-x2x2x"))
    if "container_cpu_usage_seconds_total" in q:
        return vec(sample(0.25, id=f"/kubepods.slice/kubepods-burstable.slice/kubepods-burstable-pod{POD_UID.replace('-', '_')}.slice"))
    if "container_memory_working_set_bytes" in q:
        return vec(sample(52428800, id=f"/kubepods.slice/kubepods-burstable.slice/kubepods-burstable-pod{POD_UID.replace('-', '_')}.slice"))
    if q.startswith("node_md_disks_required"):
        return vec(sample(2, device="md0"))
    if q.startswith("node_md_state"):
        return vec(sample(1, device="md0", state="active"))
    if "node_md_disks" in q and 'state="active"' in q:
        return vec(sample(2))
    if "node_md_disks" in q and 'state="failed"' in q:
        return vec(sample(0))
    if "homelab_ups_up" in q:
        return vec(sample(1))
    if "homelab_ups_on_battery" in q or "homelab_ups_low_battery" in q:
        return vec(sample(0))
    if "homelab_ups_battery_charge_percent" in q:
        return vec(sample(100))
    if "homelab_ups_battery_runtime_seconds" in q:
        return vec(sample(1800))
    if "homelab_ups_load_percent" in q:
        return vec(sample(31))
    if "edac" in q:
        return vec(sample(0))
    values = {
        'count(node_cpu_seconds_total{mode="idle"})': 56,
        "node_load1": 2.5,
        "node_load5": 2.0,
        "node_load15": 1.5,
        "node_memory_MemTotal_bytes": 1000,
        "node_memory_MemAvailable_bytes": 250,
        "time() - node_boot_time_seconds": 86400,
    }
    if q in values:
        return vec(sample(values[q]))
    if "node_cpu_seconds_total" in q:
        return vec(sample(12.5))
    return vec()


def ntfy_handler(request: httpx.Request) -> httpx.Response:
    if request.headers.get("Authorization") != "Bearer tk_test":
        return httpx.Response(401)
    now = int(time.time())
    lines = [
        {"id": "a1", "time": now - 3600, "event": "message", "topic": "homelab", "title": "Disk", "message": "disk high", "priority": 4, "tags": ["warning"]},
        {"id": "a2", "time": now - 50 * 3600, "event": "message", "topic": "homelab", "title": "Old", "message": "old one", "priority": 3},
        {"id": "o", "time": now, "event": "open", "topic": "homelab"},
    ]
    return httpx.Response(200, text="\n".join(json.dumps(x) for x in lines) + "\n")


def make_dashboard(kube=None, token="tk_test", prom=prom_handler, ntfy=ntfy_handler):
    settings = Settings(ntfy_token=token, cache_ttl=20)
    return Dashboard(
        settings,
        kube=kube or FakeKube(),
        prom=PrometheusSource(settings, httpx.Client(transport=httpx.MockTransport(prom))),
        ntfy=NtfySource(settings, httpx.Client(transport=httpx.MockTransport(ntfy))),
        cache=SourceCache(20),
        now=lambda: NOW,
        map_cache=SourceCache(10),
    )


@pytest.fixture
def dashboard():
    return make_dashboard()


@pytest.fixture
def client(dashboard):
    return TestClient(create_app(dashboard))
