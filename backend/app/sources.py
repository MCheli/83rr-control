"""Raw readers for each data source. Each returns plain JSON-shaped data and
raises on failure; the cache in cache.py turns failures into "unavailable".

- Kubernetes: the in-cluster ServiceAccount (get/list/watch only). Argo CD
  state comes from the Application CRDs, not the Argo CD API.
- Prometheus: the in-cluster service, no auth.
- ntfy: a JSON poll of one topic with a read-only token.
"""

import json
import logging
from typing import Any

import httpx

from .config import Settings

log = logging.getLogger(__name__)


class KubeSource:
    """Lists cluster objects as the same JSON kubectl prints (camelCase)."""

    def __init__(self) -> None:
        self._core = None
        self._custom = None
        self._apps = None
        self._error: str | None = None

    def _clients(self):
        if self._core is None:
            from kubernetes import client, config

            try:
                config.load_incluster_config()
            except config.ConfigException:
                config.load_kube_config()
            self._core = client.CoreV1Api()
            self._custom = client.CustomObjectsApi()
            self._apps = client.AppsV1Api()
        return self._core, self._custom

    @staticmethod
    def _json(resp) -> dict:
        return json.loads(resp.data)

    def applications(self) -> list[dict]:
        _, custom = self._clients()
        resp = custom.list_cluster_custom_object(
            "argoproj.io", "v1alpha1", "applications", _preload_content=False
        )
        return self._json(resp).get("items", [])

    def pods(self) -> list[dict]:
        core, _ = self._clients()
        return self._json(core.list_pod_for_all_namespaces(_preload_content=False)).get(
            "items", []
        )

    def nodes(self) -> list[dict]:
        core, _ = self._clients()
        return self._json(core.list_node(_preload_content=False)).get("items", [])

    def replicasets(self) -> list[dict]:
        """ReplicaSets, for when each Deployment's current revision was rolled out."""
        self._clients()
        resp = self._apps.list_replica_set_for_all_namespaces(_preload_content=False)
        return self._json(resp).get("items", [])

    def networkpolicies(self) -> list[dict]:
        """NetworkPolicies, for the 3D map's allowed routes (needs list on networking.k8s.io)."""
        self._clients()
        from kubernetes import client

        resp = client.NetworkingV1Api(self._core.api_client).list_network_policy_for_all_namespaces(
            _preload_content=False
        )
        return self._json(resp).get("items", [])

    def warning_events(self) -> list[dict]:
        core, _ = self._clients()
        resp = core.list_event_for_all_namespaces(
            field_selector="type=Warning", _preload_content=False
        )
        return self._json(resp).get("items", [])


class PrometheusSource:
    def __init__(self, settings: Settings, client: httpx.Client | None = None) -> None:
        self.url = settings.prometheus_url.rstrip("/")
        self.client = client or httpx.Client(timeout=settings.http_timeout)

    def query(self, promql: str) -> list[dict]:
        resp = self.client.get(f"{self.url}/api/v1/query", params={"query": promql})
        resp.raise_for_status()
        body = resp.json()
        if body.get("status") != "success":
            raise RuntimeError(body.get("error", "query failed"))
        return body["data"]["result"]

    def scalar(self, promql: str) -> float | None:
        """First sample of a query as a float, or None when there is no data."""
        result = self.query(promql)
        if not result:
            return None
        try:
            return float(result[0]["value"][1])
        except (KeyError, IndexError, TypeError, ValueError):
            return None


class NtfySource:
    def __init__(self, settings: Settings, client: httpx.Client | None = None) -> None:
        self.url = settings.ntfy_url.rstrip("/")
        self.topic = settings.ntfy_topic
        self.token = settings.ntfy_token
        self.since = settings.ntfy_since
        self.client = client or httpx.Client(timeout=settings.http_timeout)

    @property
    def configured(self) -> bool:
        return bool(self.token)

    def messages(self) -> list[dict[str, Any]]:
        if not self.token:
            raise RuntimeError("not connected: no ntfy read token configured")
        resp = self.client.get(
            f"{self.url}/{self.topic}/json",
            params={"poll": "1", "since": self.since},
            headers={"Authorization": f"Bearer {self.token}"},
        )
        if resp.status_code in (401, 403):
            raise RuntimeError(f"ntfy refused the read token (HTTP {resp.status_code})")
        resp.raise_for_status()
        out = []
        for line in resp.text.splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
            except ValueError:
                continue
            if msg.get("event") == "message":
                out.append(msg)
        return out
