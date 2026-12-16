"""The only Kubernetes calls the action service makes.

Its ServiceAccount (homelab-k8s apps/control-actions/rbac.yaml) allows exactly
these: get/patch on the allowlisted Argo CD Applications in argocd, and
get/patch on the allowlisted apps' Deployments and StatefulSets, by name.
"""

import json

MERGE = "application/merge-patch+json"
GROUP, VERSION, PLURAL = "argoproj.io", "v1alpha1", "applications"


class Kube:
    def __init__(self, argocd_namespace: str = "argocd") -> None:
        self.ns = argocd_namespace
        self._custom = None
        self._apps = None

    def _clients(self):
        if self._custom is None:
            from kubernetes import client, config

            try:
                config.load_incluster_config()
            except config.ConfigException:
                config.load_kube_config()
            self._custom = client.CustomObjectsApi()
            self._apps = client.AppsV1Api()
        return self._custom, self._apps

    def get_app(self, name: str) -> dict:
        custom, _ = self._clients()
        resp = custom.get_namespaced_custom_object(
            GROUP, VERSION, self.ns, PLURAL, name, _preload_content=False
        )
        return json.loads(resp.data)

    def patch_app(self, name: str, body: dict) -> None:
        custom, _ = self._clients()
        custom.patch_namespaced_custom_object(
            GROUP, VERSION, self.ns, PLURAL, name, body, _content_type=MERGE
        )

    def get_workload(self, kind: str, namespace: str, name: str) -> dict:
        _, apps = self._clients()
        fn = {
            "Deployment": apps.read_namespaced_deployment,
            "StatefulSet": apps.read_namespaced_stateful_set,
        }[kind]
        return json.loads(fn(name, namespace, _preload_content=False).data)

    def patch_workload(self, kind: str, namespace: str, name: str, body: dict) -> None:
        _, apps = self._clients()
        fn = {
            "Deployment": apps.patch_namespaced_deployment,
            "StatefulSet": apps.patch_namespaced_stateful_set,
        }[kind]
        fn(name, namespace, body, _content_type=MERGE)


def public_api_error(exc: Exception) -> tuple[int, str]:
    """(HTTP-ish status, text for the caller) for a Kubernetes client error.

    Only the status code, never the exception text: api_error's fuller text goes to
    the log and the audit row.
    """
    status = getattr(exc, "status", None)
    if isinstance(status, int) and status:
        return status, f"Kubernetes API answered HTTP {status}"
    return 502, "Kubernetes API request failed"


def api_error(exc: Exception) -> tuple[int, str]:
    """(HTTP-ish status, short text) for a Kubernetes client error (log and audit only)."""
    status = getattr(exc, "status", None)
    reason = getattr(exc, "reason", None) or type(exc).__name__
    if status:
        return int(status), f"Kubernetes API {status} {reason}"
    return 502, f"{type(exc).__name__}: {str(exc)[:200]}"
