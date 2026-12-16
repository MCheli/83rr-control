"""The four verbs and the health gate.

- sync: an Argo CD sync of the app's current target (the same `operation`
  field `argocd app sync` sets).
- restart: a rollout restart of the app's Deployments/StatefulSets (the
  `kubectl.kubernetes.io/restartedAt` pod-template annotation).
- rollback: what Argo CD's own rollback does. Auto-sync is paused first
  (`spec.syncPolicy.automated.enabled: false`), otherwise it would sync straight
  back, then the app is synced to the chosen history entry's revision *and
  source*. The source carries `kustomize.images` as Image Updater had set it at
  that deploy, so the older image comes back too. The app stays pinned
  (OutOfSync, auto-sync off) until resume_autosync.
- resume_autosync: removes `enabled: false`, so auto-sync (and Image Updater's
  next digest) apply again.

After a change the request returns `pending` at once; a background thread
watches the app until it is Healthy (and the sync finished, or every rollout
completed) or the timeout passes, and writes the outcome to the audit row.
"""

import logging
import re
import threading
import time
from collections.abc import Callable
from datetime import UTC, datetime

from .audit import AuditLog
from .config import (
    ACTIONS,
    RESPONDER_ACTIONS,
    RESPONDER_AGENT,
    RESPONDER_DB_PATTERN,
    Settings,
)
from .errors import PublicError
from .kube import api_error, public_api_error

log = logging.getLogger(__name__)


class Refused(PublicError, ValueError):
    """A request the engine refuses (HTTP 400); the message is written for the caller."""


class ActionFailed(PublicError):
    """A Kubernetes call failed part-way through an action.

    `public` says what happened and what to do; str() adds the client's error text
    for the log and the audit row.
    """

RESTART_ANNOTATION = "kubectl.kubernetes.io/restartedAt"
WORKLOAD_KINDS = ("Deployment", "StatefulSet")
TERMINAL_PHASES = ("Succeeded", "Failed", "Error")


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def autosync_enabled(app: dict) -> bool:
    automated = (app.get("spec", {}).get("syncPolicy") or {}).get("automated")
    if automated is None:
        return False
    return automated.get("enabled", True) is not False


def has_automated(app: dict) -> bool:
    return (app.get("spec", {}).get("syncPolicy") or {}).get("automated") is not None


def history_image(entry: dict) -> str | None:
    images = ((entry.get("source") or {}).get("kustomize") or {}).get("images") or []
    return ", ".join(images) if images else None


def revisions(app: dict) -> list[dict]:
    hist = (app.get("status") or {}).get("history") or []
    out = [
        {
            "id": h.get("id"),
            "revision": h.get("revision"),
            # Image Updater's override at that deploy; None = the digest pinned in git.
            "image": history_image(h),
            "deployed_at": h.get("deployedAt"),
        }
        for h in hist
    ]
    return sorted(out, key=lambda r: r["id"] if r["id"] is not None else -1, reverse=True)


def workloads(app: dict) -> list[tuple[str, str, str]]:
    return [
        (r["kind"], r.get("namespace") or "", r["name"])
        for r in (app.get("status") or {}).get("resources") or []
        if r.get("kind") in WORKLOAD_KINDS and r.get("group", "apps") == "apps"
    ]


def operation_running(app: dict) -> bool:
    if app.get("operation"):
        return True
    phase = ((app.get("status") or {}).get("operationState") or {}).get("phase")
    return phase in ("Running", "Terminating")


def rollout_done(kind: str, obj: dict) -> bool:
    meta, spec, status = obj.get("metadata", {}), obj.get("spec", {}), obj.get("status", {})
    want = spec.get("replicas", 1)
    if status.get("observedGeneration", 0) < meta.get("generation", 0):
        return False
    if kind == "StatefulSet":
        return (
            status.get("updatedReplicas", 0) >= want
            and status.get("readyReplicas", 0) >= want
            and status.get("currentRevision") == status.get("updateRevision")
        )
    return (
        status.get("updatedReplicas", 0) >= want
        and status.get("availableReplicas", 0) >= want
        and status.get("replicas", 0) <= want
    )


class Result:
    def __init__(self, http: int, audit_id: int | None, status: str, detail: str) -> None:
        self.http, self.audit_id, self.status, self.detail = http, audit_id, status, detail

    def body(self) -> dict:
        return {"audit_id": self.audit_id, "status": self.status, "detail": self.detail}


class Engine:
    def __init__(self, settings: Settings, kube, audit: AuditLog,
                 clock: Callable[[], float] = time.time,
                 sleep: Callable[[float], None] = time.sleep,
                 spawn: Callable[[Callable[[], None]], None] | None = None) -> None:
        self.settings, self.kube, self.audit = settings, kube, audit
        self.clock, self.sleep = clock, sleep
        self.spawn = spawn or (lambda fn: threading.Thread(target=fn, daemon=True).start())
        self._busy: set[str] = set()
        self._busy_lock = threading.Lock()

    # ---- catalog -------------------------------------------------------
    def catalog(self) -> dict:
        apps: dict[str, dict] = {}
        for name in self.settings.allowlist:
            if not self.settings.allowed(name):
                continue
            try:
                app = self.kube.get_app(name)
            except Exception as exc:  # noqa: BLE001 - one missing app never breaks the list
                log.warning("catalog: reading %s failed: %s", name, api_error(exc)[1])
                apps[name] = {"actions": [], "revisions": [], "autosync": None,
                              "protected": False, "error": public_api_error(exc)[1]}
                continue
            apps[name] = {
                "actions": list(ACTIONS),
                "revisions": revisions(app),
                "autosync": autosync_enabled(app),
                "pinned": has_automated(app) and not autosync_enabled(app),
                "protected": False,
                "sync": ((app.get("status") or {}).get("sync") or {}).get("status"),
                "health": ((app.get("status") or {}).get("health") or {}).get("status"),
                "busy": name in self._busy or operation_running(app),
            }
        return {"apps": apps, "protected": list(self.settings.protected)}

    # ---- the Alert responder's limits ------------------------------------
    def responder_refusal(self, app_name: str, action: str) -> tuple[int, str] | None:
        """Why the Alert responder may not do this now (http, detail), or None."""
        s = self.settings
        if action not in RESPONDER_ACTIONS:
            return 403, f"the alert responder may only {' or '.join(RESPONDER_ACTIONS)}"
        if app_name in s.responder_deny or re.search(RESPONDER_DB_PATTERN, app_name):
            return 403, f"the alert responder may not act on {app_name} (deny list)"
        since = self.clock() - s.responder_app_gap_s
        prior = self.audit.agent_actions(RESPONDER_AGENT, since, app=app_name)
        if prior:
            p = prior[0]
            return 429, (f"the alert responder already did {p['action']} {app_name} at {p['at']} "
                         f"(audit {p['id']}); not again within {int(s.responder_app_gap_s // 60)} "
                         "min")
        n = len(self.audit.agent_actions(RESPONDER_AGENT, self.clock() - 3600))
        if n >= s.responder_per_hour:
            return 429, f"the alert responder already made {n} fixes in the last hour"
        return None

    # ---- actions -------------------------------------------------------
    def run(self, user: str, app_name: str, action: str, params: dict) -> Result:
        reason = str(params.get("reason") or "")[:500]
        clean = {k: v for k, v in params.items() if k == "revision_id"}
        # Set by the control-page backend (signed body) for the Alert responder's MCP key only.
        agent = RESPONDER_AGENT if params.get("agent") == RESPONDER_AGENT else ""

        def refuse_with(http: int, audit_detail: str, public: str) -> Result:
            # The audit row keeps the full text; the caller gets `public` only.
            aid = self.audit.record(user, app_name, action, clean, reason, "refused",
                                    audit_detail, agent=agent)
            return Result(http, aid, "error", public)

        def refuse(http: int, detail: str) -> Result:
            return refuse_with(http, detail, detail)

        if action not in ACTIONS:
            return refuse(400, f"unknown action {action!r}")
        if app_name in self.settings.protected:
            return refuse(403, f"{app_name} is protected")
        if not self.settings.allowed(app_name):
            return refuse(403, f"{app_name} is not in the allowlist")
        if agent and (why := self.responder_refusal(app_name, action)):
            return refuse(why[0], why[1])

        with self._busy_lock:
            if app_name in self._busy:
                return refuse(409, f"another action on {app_name} is still running")
            self._busy.add(app_name)
        released = False
        try:
            try:
                app = self.kube.get_app(app_name)
            except Exception as exc:  # noqa: BLE001
                code, public = public_api_error(exc)
                full = api_error(exc)[1]
                log.warning("%s %s/%s: reading the app failed: %s", user, app_name, action, full)
                if code == 404:
                    return refuse_with(404, full, f"no Argo CD application {app_name}")
                return refuse_with(502, full, f"reading {app_name} failed: {public}")
            if operation_running(app):
                return refuse(409, "an Argo CD operation is already running on this app")

            if agent and action == "restart" and any(
                    k == "StatefulSet" for k, _ns, _n in workloads(app)):
                return refuse(403, f"the alert responder may not restart {app_name}: it has a "
                                   "StatefulSet (stateful workloads and databases are Mark's)")

            started = self.clock()
            handler = getattr(self, f"_do_{action}")
            try:
                detail, gate = handler(user, app_name, app, clean, reason)
            except Refused as exc:
                return refuse(400, exc.public)
            except Exception as exc:  # noqa: BLE001
                if isinstance(exc, ActionFailed):
                    public = exc.public
                    full = str(exc)
                else:
                    public = f"{action} failed: {public_api_error(exc)[1]}"
                    full = api_error(exc)[1]
                log.warning("%s %s/%s failed: %s", user, app_name, action, full)
                aid = self.audit.record(user, app_name, action, clean, reason, "error", full,
                                        agent=agent)
                return Result(502, aid, "error", f"{public} (details in audit {aid})")

            aid = self.audit.record(user, app_name, action, clean, reason, "pending", detail,
                                    agent=agent)

            def watch() -> None:
                try:
                    result, text = gate(started)
                except Exception as exc:  # noqa: BLE001
                    result, text = "error", f"health gate failed: {api_error(exc)[1]}"
                self.audit.finish(aid, result, f"{detail}; {text}")
                with self._busy_lock:
                    self._busy.discard(app_name)

            released = True
            self.spawn(watch)
            return Result(202, aid, "pending", detail)
        finally:
            if not released:
                with self._busy_lock:
                    self._busy.discard(app_name)

    def _initiator(self, user: str, reason: str) -> dict:
        op: dict = {"initiatedBy": {"username": f"83rr-control:{user}"}}
        if reason:
            op["info"] = [{"name": "Reason", "value": reason}]
        return op

    def _do_sync(self, user, name, app, params, reason):
        op = self._initiator(user, reason)
        op["sync"] = {"syncStrategy": {"hook": {}}}
        self.kube.patch_app(name, {"operation": op})
        target = app.get("spec", {}).get("source", {}).get("targetRevision", "HEAD")
        note = "" if autosync_enabled(app) else " (auto-sync stays paused)"
        return f"sync of {target} started{note}", lambda t0: self._gate_sync(name, t0)

    def _do_rollback(self, user, name, app, params, reason):
        if "revision_id" not in params:
            raise Refused("rollback needs revision_id")
        try:
            rid = int(params["revision_id"])
        except (TypeError, ValueError) as exc:
            raise Refused("revision_id must be an integer") from exc
        hist = (app.get("status") or {}).get("history") or []
        entry = next((h for h in hist if h.get("id") == rid), None)
        if entry is None:
            raise Refused(f"no history entry {rid} for {name}")
        if has_automated(app) and autosync_enabled(app):
            self.kube.patch_app(name, {"spec": {"syncPolicy": {"automated": {"enabled": False}}}})
        op = self._initiator(user, reason)
        op["sync"] = {
            "revision": entry.get("revision"),
            "source": entry.get("source") or app["spec"]["source"],
            "syncStrategy": {"apply": {}},
        }
        try:
            self.kube.patch_app(name, {"operation": op})
        except Exception as exc:
            raise ActionFailed(
                f"auto-sync paused but the rollback sync failed ({public_api_error(exc)[1]});"
                " run resume_autosync to undo the pause",
                detail=api_error(exc)[1],
            ) from exc
        image = history_image(entry) or "the image pinned in git at that revision"
        detail = (
            f"rolled back to history {rid} ({(entry.get('revision') or '')[:7]}, {image});"
            " pinned: auto-sync paused until resume_autosync"
        )
        return detail, lambda t0: self._gate_sync(name, t0)

    def _do_resume_autosync(self, user, name, app, params, reason):
        if not has_automated(app):
            raise Refused(f"{name} has no automated sync policy in git")
        if autosync_enabled(app):
            raise Refused(f"auto-sync is already on for {name}")
        self.kube.patch_app(name, {"spec": {"syncPolicy": {"automated": {"enabled": None}}}})
        return "auto-sync resumed", lambda t0: self._gate_synced(name, t0)

    def _do_restart(self, user, name, app, params, reason):
        targets = workloads(app)
        if not targets:
            raise Refused(f"{name} has no Deployment or StatefulSet to restart")
        stamp = _iso(self.clock())
        body = {"spec": {"template": {"metadata": {"annotations": {RESTART_ANNOTATION: stamp}}}}}
        done = []
        for kind, ns, wname in targets:
            try:
                self.kube.patch_workload(kind, ns, wname, body)
            except Exception as exc:
                raise ActionFailed(
                    f"restart of {kind.lower()} {ns}/{wname} failed ({public_api_error(exc)[1]})"
                    + (f"; already restarted: {', '.join(done)}" if done else ""),
                    detail=api_error(exc)[1],
                ) from exc
            done.append(f"{ns}/{wname}")
        return f"rollout restart of {', '.join(done)}", lambda t0: self._gate_restart(
            name, targets, t0
        )

    # ---- health gate ---------------------------------------------------
    def _wait(self, check: Callable[[], tuple[bool, str | None, str]]) -> tuple[str, str]:
        deadline = self.clock() + self.settings.health_timeout
        last = ""
        while True:
            done, failed, last = check()
            if failed:
                return "error", failed
            if done:
                return "ok", last
            if self.clock() >= deadline:
                return "error", f"timed out after {int(self.settings.health_timeout)} s ({last})"
            self.sleep(self.settings.poll_interval)

    @staticmethod
    def _state(app: dict) -> tuple[str, str]:
        st = app.get("status") or {}
        return (st.get("sync") or {}).get("status", "?"), (st.get("health") or {}).get(
            "status", "?"
        )

    def _gate_sync(self, name: str, t0: float):
        since = _iso(t0 - 1)

        def check():
            app = self.kube.get_app(name)
            sync, health = self._state(app)
            op = (app.get("status") or {}).get("operationState") or {}
            ours = (op.get("startedAt") or "") >= since and not app.get("operation")
            phase = op.get("phase") if ours else "Pending"
            text = f"operation {phase}, sync {sync}, health {health}"
            if ours and phase in ("Failed", "Error"):
                return False, f"sync {phase}: {(op.get('message') or '')[:300]}", text
            return ours and phase == "Succeeded" and health == "Healthy", None, text

        return self._wait(check)

    def _gate_synced(self, name: str, t0: float):
        def check():
            app = self.kube.get_app(name)
            sync, health = self._state(app)
            text = f"sync {sync}, health {health}"
            return (
                sync == "Synced" and health == "Healthy" and not operation_running(app),
                None,
                text,
            )

        return self._wait(check)

    def _gate_restart(self, name: str, targets, t0: float):
        def check():
            pending = [
                f"{ns}/{w}" for kind, ns, w in targets
                if not rollout_done(kind, self.kube.get_workload(kind, ns, w))
            ]
            _, health = self._state(self.kube.get_app(name))
            if pending:
                return False, None, f"rolling out {', '.join(pending)}, health {health}"
            return health == "Healthy", None, f"rollout complete, health {health}"

        return self._wait(check)
