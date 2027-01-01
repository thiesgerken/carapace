from __future__ import annotations

import asyncio
import os
import re
import shlex
import socket
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Literal

import httpx
import kr8s
from httpx_ws import HTTPXWSException, WebSocketUpgradeError
from kr8s._api import Api
from kr8s.asyncio.objects import Deployment, Pod, StatefulSet, new_class
from loguru import logger

from .egress_check import INCONCLUSIVE, SandboxStartupError, probe_failure, probe_script
from .k8s_exec_v5 import EXEC_V5_PROTOCOL, ExecProtocolError, ExecRefusedError, exec_v5
from .runtime import (
    HOT_LABEL,
    INSTANCE_LABEL,
    SIGKILL_EXIT_CODE,
    ContainerConfig,
    ContainerGoneError,
    ContainerRuntime,
    ExecResult,
    Mount,
    ResourceLimits,
    SandboxConfig,
    SandboxInspection,
    SandboxListing,
    SandboxListingStatus,
)

# kr8s defaults plural to kind.lower() + "s" → "sandboxess" for kind Sandboxes; CRD plural is "sandboxes".
_Sandboxes = new_class("Sandboxes", "carapace.dev/v1alpha1", asyncio=True, plural="sandboxes")
_PersistentVolumeClaim = new_class(
    "PersistentVolumeClaim",
    "v1",
    asyncio=True,
    plural="persistentvolumeclaims",
)

_SANDBOX_CONTAINER = "sandbox"
_EGRESS_INIT = "egress-check"
# The kubelet reports a dead container a moment after its execs ended.
_DEATH_REPORT_TIMEOUT_SECONDS = 10
_DEATH_REPORT_POLL_SECONDS = 0.5

# Exports the NUL-terminated `K=V` records on stdin up to an empty one, then becomes the command in $1. `read` takes no
# byte past a record, so the rest of stdin is the command's. Builtins and absolute paths only: the agent can write to
# the directories on PATH.
_RUN_WITH_ENV_FROM_STDIN = """\
while IFS= read -r -d '' record || exit 1; [[ -n $record ]]; do export "$record"; done
exec /bin/bash -c "$1"\
"""

_QUANTITY_SUFFIXES: dict[str, int] = {
    "": 1,
    "Ki": 1024,
    "Mi": 1024**2,
    "Gi": 1024**3,
    "Ti": 1024**4,
    "Pi": 1024**5,
    "Ei": 1024**6,
    "K": 1000,
    "M": 1000**2,
    "G": 1000**3,
    "T": 1000**4,
    "P": 1000**5,
    "E": 1000**6,
}


# The sandbox resolves no names itself: it reaches the server by IP, proxy-aware tools
# leave resolution to the proxy, and tunnels shadow their hosts in /etc/hosts. The
# NetworkPolicy blocks kube-dns, since cluster DNS would forward `$(secret).evil.tld`
# past the proxy. This only rewrites resolv.conf, so lookups fail fast instead of timing
# out against the blocked kube-dns; it stops no deliberate query to another resolver.
# Kubernetes requires a nameserver, and nothing listens on 127.0.0.1:53 in the sandbox.
_NO_DNS_POD_SPEC = {"dnsPolicy": "None", "dnsConfig": {"nameservers": ["127.0.0.1"]}}


def _sandbox_container_status(pod: dict) -> dict:
    """The kubelet's status of the pod's sandbox container; empty while it has reported none."""
    statuses = pod.get("status", {}).get("containerStatuses", [])
    return next((status for status in statuses if status["name"] == _SANDBOX_CONTAINER), {})


def _sandbox_container_runs(pod: dict) -> bool:
    """The pod's phase doesn't tell: it stays Running while the kubelet restarts a dead container."""
    return "running" in _sandbox_container_status(pod).get("state", {})


def _sanitize_pod_name(name: str) -> str:
    """Ensure a name is a valid Kubernetes pod name (lowercase alphanumeric + hyphens, max 63 chars)."""
    sanitized = name.lower().replace("_", "-")
    # Strip any characters that aren't alphanumeric or hyphens
    sanitized = "".join(c for c in sanitized if c.isalnum() or c == "-")
    return sanitized[:63].strip("-")


def _is_terminating(sts: dict) -> bool:
    return bool(sts.get("metadata", {}).get("deletionTimestamp"))


def _labels(sts: dict) -> dict[str, str]:
    return sts["metadata"].get("labels") or {}


def _sandbox_container_index(sts: dict) -> int:
    for index, container in enumerate(sts["spec"]["template"]["spec"]["containers"]):
        if container["name"] == _SANDBOX_CONTAINER:
            return index
    raise ValueError(f"StatefulSet {sts['metadata']['name']} has no {_SANDBOX_CONTAINER!r} container")


def _sandbox_image(sts: dict) -> str:
    """Return the image the StatefulSet's pod template runs in the sandbox container."""
    return sts["spec"]["template"]["spec"]["containers"][_sandbox_container_index(sts)]["image"]


def _default_command(command: str | list[str] | None) -> list[str]:
    if isinstance(command, str):
        return ["bash", "-c", command]
    if command is None:
        return ["sh", "-c", "echo 'carapace sandbox ready' && exec sleep infinity"]
    return command


def _with_env_on_stdin(shell_cmd: str, env: dict[str, str], stdin: bytes | None) -> tuple[list[str], bytes]:
    """The exec command and stdin that run *shell_cmd* with *env* and *stdin*.

    An exec's command is part of its request URL, which API server audit logs record, so the env travels on stdin.
    """
    script = _RUN_WITH_ENV_FROM_STDIN
    if stdin is None:
        # As in an exec without stdin. Given a pipe, tools like ripgrep read it instead of the working directory.
        script += " < /dev/null"
    records = "".join(f"{name}={value}\0" for name, value in env.items()) + "\0"
    return ["/bin/bash", "-c", script, "/bin/bash", shell_cmd], records.encode() + (stdin or b"")


def _standard_labels(app_instance: str, instance: str) -> dict[str, str]:
    return {
        INSTANCE_LABEL: instance,
        "app.kubernetes.io/instance": app_instance,
        "app.kubernetes.io/part-of": "carapace",
        "app.kubernetes.io/component": "sandbox",
        "app.kubernetes.io/managed-by": "carapace-server",
        "app": "carapace-sandbox",
    }


def _parse_quantity_to_bytes(value: str | None) -> int | None:
    if not value:
        return None
    match = re.fullmatch(r"([0-9]+(?:\.[0-9]+)?)([A-Za-z]*)", value.strip())
    if match is None:
        return None
    number = float(match.group(1))
    suffix = match.group(2)
    multiplier = _QUANTITY_SUFFIXES.get(suffix)
    if multiplier is None:
        return None
    return int(number * multiplier)


@dataclass(frozen=True, slots=True)
class _SandboxOwner:
    """Kubernetes object to set as ownerReferences on sandbox workloads."""

    api_version: str
    kind: str
    name: str
    uid: str

    def as_owner_reference(self) -> dict[str, object]:
        return {
            "apiVersion": self.api_version,
            "kind": self.kind,
            "name": self.name,
            "uid": self.uid,
            "controller": False,
            "blockOwnerDeletion": False,
        }


class KubernetesRuntime(ContainerRuntime):
    """ContainerRuntime backed by Kubernetes pods (using kr8s)."""

    runtime_kind = "kubernetes"

    def __init__(
        self,
        *,
        namespace: str = "carapace",
        pvc_claim: str = "carapace-data",
        data_dir: Path = Path("/data"),
        service_account: str | None = None,
        priority_class: str | None = None,
        owner_ref: bool = True,
        server_deployment_name: str = "carapace",
        server_service: str,
        instance: str,
        sandboxes_name: str | None = "carapace-sandboxes",
        app_instance: str = "carapace",
        session_pvc_size: str = "1Gi",
        session_pvc_storage_class: str = "",
        resource_requests_cpu: str = "",
        resource_requests_memory: str = "",
        resource_limits_cpu: str = "",
        resource_limits_memory: str = "",
        resource_requests_ephemeral_storage: str = "",
        resource_limits_ephemeral_storage: str = "",
    ) -> None:
        self._namespace = namespace
        self._pvc_claim = pvc_claim
        self._data_dir = data_dir
        self._service_account = service_account
        self._priority_class = priority_class
        self._app_instance = app_instance
        self._instance = instance
        self._session_pvc_size = session_pvc_size
        self._session_pvc_storage_class = session_pvc_storage_class or None
        self._resource_spec = self._build_resource_spec(
            requests={
                "cpu": resource_requests_cpu,
                "memory": resource_requests_memory,
                "ephemeral-storage": resource_requests_ephemeral_storage,
            },
            limits={
                "cpu": resource_limits_cpu,
                "memory": resource_limits_memory,
                "ephemeral-storage": resource_limits_ephemeral_storage,
            },
        )
        self.resource_limits = ResourceLimits(memory=resource_limits_memory or None, cpu=resource_limits_cpu or None)
        self._want_owner_ref = owner_ref
        self._server_deployment_name = server_deployment_name
        self._server_service = server_service
        self._sandboxes_name = sandboxes_name
        self._sandbox_owner: _SandboxOwner | None = None

        logger.info(f"KubernetesRuntime initialized (namespace={namespace}, pvc={pvc_claim}, data_dir={data_dir})")

    @property
    def _own_sandboxes_selector(self) -> str:
        # StatefulSet metadata carries everything this selects on, so an upgrade can label existing ones in place.
        return f"app.kubernetes.io/managed-by=carapace-server,{INSTANCE_LABEL}={self._instance}"

    @staticmethod
    def _build_resource_spec(*, requests: dict[str, str], limits: dict[str, str]) -> dict | None:
        """Build a Kubernetes container resources dict from the set values, or None if nothing is set."""
        requests = {name: value for name, value in requests.items() if value}
        limits = {name: value for name, value in limits.items() if value}
        if not requests and not limits:
            return None
        spec: dict = {}
        if requests:
            spec["requests"] = requests
        if limits:
            spec["limits"] = limits
        return spec

    async def _ensure_api(self) -> Api:
        """Lazily create the kr8s API client (must be called from async context)."""
        return await kr8s.asyncio.api(namespace=self._namespace)

    async def _try_sandboxes_owner(self, api: Api) -> _SandboxOwner | None:
        """Resolve Sandboxes CR owner in the workload namespace."""
        try:
            sandboxes = await _Sandboxes.get(
                self._sandboxes_name,
                namespace=self._namespace,
                api=api,
                timeout=2,
            )
        except kr8s.NotFoundError:
            logger.warning(
                f"No Sandboxes CR named {self._sandboxes_name!r} in namespace {self._namespace!r} — "
                "check CARAPACE_SANDBOX_K8S_SANDBOXES_NAME matches the chart object name "
                f"(Helm default is <release>-sandboxes)."
            )
            return None
        except kr8s.ServerError as exc:
            code = exc.response.status_code if exc.response is not None else None
            if code == 403:
                logger.warning(
                    f"Forbidden (403) loading Sandboxes {self._sandboxes_name!r} in {self._namespace!r}: {exc}. "
                    "Grant the server ServiceAccount get/list on apiGroup carapace.dev resource sandboxes "
                    f"(Helm Role {self._server_deployment_name}-server or your GitOps equivalent)."
                )
            else:
                logger.warning(
                    f"Sandboxes owner lookup failed (HTTP {code}): {exc} — "
                    "check API availability and RBAC for carapace.dev/sandboxes."
                )
            return None
        raw = sandboxes.raw
        uid = raw["metadata"]["uid"]
        api_version = raw["apiVersion"]
        assert self._sandboxes_name is not None
        logger.info(f"KubernetesRuntime: sandbox owner Sandboxes {self._sandboxes_name!r} UID = {uid}")
        return _SandboxOwner(
            api_version=api_version,
            kind="Sandboxes",
            name=self._sandboxes_name,
            uid=uid,
        )

    async def _try_server_deployment_owner(self, api: Api) -> _SandboxOwner | None:
        try:
            deploy = await Deployment.get(
                self._server_deployment_name,
                namespace=self._namespace,
                api=api,
            )
        except (kr8s.NotFoundError, kr8s.ServerError):
            return None
        uid = deploy.raw.metadata.uid
        logger.info(f"KubernetesRuntime: sandbox owner Deployment {self._server_deployment_name!r} UID = {uid}")
        return _SandboxOwner(
            api_version="apps/v1",
            kind="Deployment",
            name=self._server_deployment_name,
            uid=uid,
        )

    async def _get_sandbox_owner(self) -> _SandboxOwner | None:
        """Resolve the configured owner for sandbox ownerReferences."""
        if not self._want_owner_ref:
            return None
        if self._sandbox_owner is not None:
            return self._sandbox_owner
        api = await self._ensure_api()

        if self._sandboxes_name:
            owner = await self._try_sandboxes_owner(api)
            if owner is None:
                raise RuntimeError(
                    f"Configured Sandboxes owner {self._sandboxes_name!r} could not be resolved "
                    f"in namespace {self._namespace!r}"
                )
            self._sandbox_owner = owner
            return owner

        logger.warning(
            "CARAPACE_SANDBOX_K8S_SANDBOXES_NAME is unset or empty; "
            f"using Deployment {self._server_deployment_name!r} as sandbox owner"
        )
        owner = await self._try_server_deployment_owner(api)
        if owner is not None:
            self._sandbox_owner = owner
            return owner

        logger.warning(
            "Could not resolve sandbox owner Deployment for this sandbox create — sandbox resources will lack ownerRef"
        )
        return None

    def _mount_to_subpath(self, mount: Mount) -> str:
        """Convert a Mount.source path to a PVC subPath."""
        source = Path(mount.source)
        try:
            return str(source.relative_to(self._data_dir))
        except ValueError:
            logger.warning(f"Mount source {mount.source} is not under {self._data_dir}")
            return mount.source

    # ------------------------------------------------------------------
    # Pod-based sandbox (ContainerConfig)
    # ------------------------------------------------------------------

    def _build_pod_dict(self, config: ContainerConfig) -> dict:
        """Build a raw Pod dict from a ContainerConfig."""
        pod_name = _sanitize_pod_name(config.name)

        volume_mounts = [
            {
                "name": "data",
                "mountPath": m.target,
                "subPath": self._mount_to_subpath(m),
                **({"readOnly": True} if m.read_only else {}),
            }
            for m in config.mounts
        ]

        labels = _standard_labels(self._app_instance, self._instance)
        labels.update(config.labels)

        return {
            "apiVersion": "v1",
            "kind": "Pod",
            "metadata": {
                "name": pod_name,
                "namespace": self._namespace,
                "labels": labels,
                "annotations": {
                    "argocd.argoproj.io/tracking-id": f"{self._app_instance}:/Pod:{self._namespace}/{pod_name}",
                },
            },
            "spec": {
                **({"initContainers": [self._egress_init(config.image)]} if self.egress_probe is not None else {}),
                "containers": [
                    {
                        "name": "sandbox",
                        "image": config.image,
                        "command": _default_command(config.command),
                        **({"volumeMounts": volume_mounts} if volume_mounts else {}),
                        "securityContext": {
                            "allowPrivilegeEscalation": False,
                            "capabilities": {"drop": ["ALL"]},
                        },
                        **({"resources": self._resource_spec} if self._resource_spec else {}),
                    }
                ],
                "volumes": [
                    {
                        "name": "data",
                        "persistentVolumeClaim": {"claimName": self._pvc_claim},
                    }
                ],
                "restartPolicy": "Always",
                **_NO_DNS_POD_SPEC,
                **({"serviceAccountName": self._service_account} if self._service_account else {}),
                "automountServiceAccountToken": False,
                **({"priorityClassName": self._priority_class} if self._priority_class else {}),
            },
        }

    async def create(self, config: ContainerConfig) -> str:
        pod_name = _sanitize_pod_name(config.name)
        await self._delete_pod_if_exists(pod_name)

        api = await self._ensure_api()
        pod_dict = self._build_pod_dict(config)
        owner = await self._get_sandbox_owner()
        if owner:
            pod_dict["metadata"]["ownerReferences"] = [owner.as_owner_reference()]

        pod = await Pod(pod_dict, api=api)
        await pod.create()
        logger.info(f"Created pod {pod_name} (image={config.image})")

        try:
            await self._wait_for_running(pod_name, timeout=120)
        except SandboxStartupError:
            await self._delete_pod_if_exists(pod_name)
            raise
        return pod_name

    async def _wait_for_running(self, pod_name: str, timeout: int = 120) -> None:
        """Poll until the pod reaches Running phase."""
        api = await self._ensure_api()
        deadline = asyncio.get_event_loop().time() + timeout
        while True:
            try:
                pod = await Pod.get(pod_name, namespace=self._namespace, api=api)
                phase = pod.status.phase or "Unknown"
                self._raise_for_failed_init(pod.raw)
                if phase == "Running" and self._can_adopt(pod.raw["spec"]):
                    return
            except kr8s.NotFoundError:
                phase = "Pending"
            if phase in ("Failed", "Succeeded"):
                raise RuntimeError(f"Pod {pod_name} entered terminal phase: {phase}")
            if asyncio.get_event_loop().time() > deadline:
                raise TimeoutError(f"Pod {pod_name} did not reach Running within {timeout}s (phase={phase})")
            await asyncio.sleep(1)

    # ------------------------------------------------------------------
    # StatefulSet lifecycle (internal)
    # ------------------------------------------------------------------

    def _egress_init(self, image: str) -> dict:
        assert self.egress_probe is not None
        return {
            "name": _EGRESS_INIT,
            "image": image,
            "command": ["/bin/bash", "-c", probe_script()],
            "env": [{"name": k, "value": v} for k, v in self.egress_probe.items()],
            "terminationMessagePolicy": "FallbackToLogsOnError",
            "securityContext": {"allowPrivilegeEscalation": False, "capabilities": {"drop": ["ALL"]}},
            **({"resources": self._resource_spec} if self._resource_spec else {}),
        }

    @staticmethod
    def _raise_for_failed_init(pod: dict) -> None:
        # With restartPolicy Always, kubelet may already be retrying the init container.
        for init in pod["status"].get("initContainerStatuses", []):
            if init["name"] != _EGRESS_INIT:
                continue
            stopped = init.get("state", {}).get("terminated") or init.get("lastState", {}).get("terminated")
            if stopped and stopped["exitCode"] != 0:
                reason = stopped.get("message") or f"{INCONCLUSIVE}init exited with status {stopped['exitCode']}"
                raise probe_failure(reason.strip())

    def _can_adopt(self, spec: dict) -> bool:
        return self.egress_probe is None or any(c["name"] == _EGRESS_INIT for c in spec.get("initContainers", []))

    def _build_statefulset_dict(self, config: SandboxConfig) -> dict:
        """Build a raw StatefulSet dict."""
        sts_name = _sanitize_pod_name(config.name)

        volume_mounts = [
            {"name": "session-data", "mountPath": "/workspace", "subPath": "workspace"},
            {"name": "session-data", "mountPath": "/tmp", "subPath": "tmp"},
        ]

        labels = _standard_labels(self._app_instance, self._instance)
        labels.update(config.labels)

        pvc_spec: dict = {
            "accessModes": ["ReadWriteOnce"],
            "resources": {"requests": {"storage": self._session_pvc_size}},
        }
        if self._session_pvc_storage_class:
            pvc_spec["storageClassName"] = self._session_pvc_storage_class

        return {
            "apiVersion": "apps/v1",
            "kind": "StatefulSet",
            "metadata": {
                "name": sts_name,
                "namespace": self._namespace,
                "labels": labels,
                "annotations": {
                    "argocd.argoproj.io/tracking-id": (
                        f"{self._app_instance}:apps/StatefulSet:{self._namespace}/{sts_name}"
                    ),
                },
            },
            "spec": {
                "replicas": 1,
                "serviceName": "",
                "persistentVolumeClaimRetentionPolicy": {
                    "whenDeleted": "Delete",
                    "whenScaled": "Retain",
                },
                "selector": {
                    # Key off the stable sandbox id, not the session: a pool member has
                    # no owning session yet, and claiming one must not require changing
                    # the (immutable) selector. carapace.session is set on claim instead.
                    "matchLabels": {"carapace.sandbox": config.labels.get("carapace.sandbox", sts_name)},
                },
                "template": {
                    "metadata": {"labels": labels},
                    "spec": {
                        **(
                            {"initContainers": [self._egress_init(config.image)]}
                            if self.egress_probe is not None
                            else {}
                        ),
                        "containers": [
                            {
                                "name": _SANDBOX_CONTAINER,
                                "image": config.image,
                                "command": _default_command(config.command),
                                "volumeMounts": volume_mounts,
                                "securityContext": {
                                    "allowPrivilegeEscalation": False,
                                    "capabilities": {"drop": ["ALL"]},
                                },
                                **({"resources": self._resource_spec} if self._resource_spec else {}),
                            }
                        ],
                        "restartPolicy": "Always",
                        **_NO_DNS_POD_SPEC,
                        **({"serviceAccountName": self._service_account} if self._service_account else {}),
                        "automountServiceAccountToken": False,
                        **({"priorityClassName": self._priority_class} if self._priority_class else {}),
                    },
                },
                "volumeClaimTemplates": [
                    {
                        "metadata": {"name": "session-data"},
                        "spec": pvc_spec,
                    }
                ],
            },
        }

    async def _create_statefulset(self, config: SandboxConfig) -> str:
        sts_name = _sanitize_pod_name(config.name)
        pod_name = f"{sts_name}-0"

        await self._delete_sts_if_exists(sts_name)

        api = await self._ensure_api()
        sts_dict = self._build_statefulset_dict(config)
        owner = await self._get_sandbox_owner()
        if owner:
            sts_dict["metadata"]["ownerReferences"] = [owner.as_owner_reference()]

        sts = await StatefulSet(sts_dict, api=api)
        await sts.create()
        logger.info(f"Created StatefulSet {sts_name} (image={config.image})")
        return pod_name

    async def _get_statefulset(self, name: str) -> StatefulSet:
        api = await self._ensure_api()
        return await StatefulSet.get(_sanitize_pod_name(name), namespace=self._namespace, api=api)

    async def _scale_statefulset(self, sts: StatefulSet, replicas: int) -> None:
        await sts.scale(replicas)
        logger.info(f"Scaled StatefulSet {sts.name} to {replicas} replicas")

    async def _set_sandbox_template(self, sts: StatefulSet, image: str, command: list[str]) -> None:
        """Point the sandbox container at *image*, *command* and the configured resources, where they differ, and
        take its env off."""
        index = _sandbox_container_index(sts.raw)
        container = sts.raw["spec"]["template"]["spec"]["containers"][index]
        wanted: dict[str, object] = {"image": image, "command": command}
        if self._resource_spec or container.get("resources"):
            wanted["resources"] = self._resource_spec or {}
        changed = [field for field, value in wanted.items() if container.get(field) != value]
        # kr8s's default merge patch would replace the whole containers list.
        patch = [
            {
                "op": "replace" if field in container else "add",
                "path": f"/spec/template/spec/containers/{index}/{field}",
                "value": wanted[field],
            }
            for field in changed
        ]
        # Sandboxes created before the env went with every exec have the session's token in here.
        if "env" in container:
            patch.append({"op": "remove", "path": f"/spec/template/spec/containers/{index}/env"})
        spec = sts.raw["spec"]["template"]["spec"]
        init = [c for c in spec.get("initContainers", []) if c["name"] != _EGRESS_INIT]
        if self.egress_probe is not None:
            init.insert(0, self._egress_init(image))
        if init != spec.get("initContainers", []):
            patch.append({"op": "add", "path": "/spec/template/spec/initContainers", "value": init})
        if patch:
            await sts.patch(patch, type="json")
            logger.info(f"Updated sandbox template of StatefulSet {sts.name} (image {image})")

    # ------------------------------------------------------------------
    # Sandbox lifecycle (public protocol)
    # ------------------------------------------------------------------

    async def create_sandbox(self, config: SandboxConfig) -> str:
        """Create a StatefulSet-backed sandbox with a per-session PVC."""
        return await self._create_statefulset(config)

    async def resume_sandbox(self, name: str, image: str, command: list[str]) -> None:
        """Scale the StatefulSet back to 1 replica (PVC is retained).

        Scaling up from zero starts a fresh pod, and only /workspace and /tmp (both on
        the PVC) survive it, so switching the template to *image*, *command* and the configured
        resources (without an env) first loses nothing; an older command may call what the current
        image no longer has, and the agent's prompt names the configured limits. A
        StatefulSet that still has a gated replica keeps its template: a template change would
        make the controller replace that pod as soon as it becomes ready, possibly
        while a session is using it.
        """
        sts = await self._get_statefulset(name)
        # A pre-upgrade pod has no gate. Replace it on first use, retaining both PVC subpaths.
        if sts.replicas == 0 or not self._can_adopt(sts.raw["spec"]["template"]["spec"]):
            await self._set_sandbox_template(sts, image, command)
        await self._scale_statefulset(sts, 1)

    async def suspend_sandbox(self, name: str, container_id: str) -> None:
        """Scale the StatefulSet to 0 — PVC survives for later resume."""
        try:
            await self._scale_statefulset(await self._get_statefulset(name), 0)
        except Exception:
            logger.opt(exception=True).warning(f"Scale-down failed for {name}, deleting pod")
            await self._delete_pod_if_exists(container_id)

    async def destroy_sandbox(self, session_id: str, name: str, container_id: str | None) -> None:
        """Delete the StatefulSet and its per-session PVC."""
        await self._delete_sts_if_exists(_sanitize_pod_name(name))
        await self._delete_session_pvc_if_exists(name)

    async def sandbox_exists(self, name: str) -> str | None:
        """Return the pod name if the StatefulSet exists, else None."""
        sts_name = _sanitize_pod_name(name)
        api = await self._ensure_api()
        sts = await StatefulSet(
            {
                "apiVersion": "apps/v1",
                "kind": "StatefulSet",
                "metadata": {"name": sts_name, "namespace": self._namespace},
            },
            api=api,
        )
        if await sts.exists():
            return f"{sts_name}-0"
        return None

    async def _list_statefulsets(self, label_selector: str) -> list[dict]:
        """List StatefulSets as plain dicts: building kr8s objects for ~40 of them takes ~10 times as long as
        the API call itself."""
        api = await self._ensure_api()
        async with api.call_api(
            "GET",
            version="apps/v1",
            namespace=self._namespace,
            url="statefulsets",
            params={"labelSelector": label_selector},
        ) as response:
            return response.json()["items"]

    async def list_sandboxes(self) -> dict[str, list[str]]:
        """List live carapace-managed StatefulSets, returning ``{session_id: [pod_name, ...]}``.

        StatefulSets being deleted are skipped: a foreground delete keeps one around,
        still labelled with its session, until its pod has terminated.
        """
        result: dict[str, list[str]] = {}
        for sts in await self._list_statefulsets(self._own_sandboxes_selector):
            labels = _labels(sts)
            if labels.get("carapace.pool") == "true" or _is_terminating(sts):
                continue
            session_id = labels.get("carapace.session")
            if session_id:
                result.setdefault(session_id, []).append(f"{sts['metadata']['name']}-0")
        return result

    async def list_inventory(self) -> list[SandboxListing]:
        result: list[SandboxListing] = []
        for sts in await self._list_statefulsets(self._own_sandboxes_selector):
            labels = _labels(sts)
            sandbox_id = labels.get("carapace.sandbox") or labels.get("carapace.session")
            if _is_terminating(sts) or not sandbox_id:
                continue
            pool = labels.get("carapace.pool") == "true"
            if sts.get("spec", {}).get("replicas", 1) == 0:
                status: SandboxListingStatus = "scaled_down"
            else:
                ready = sts.get("status", {}).get("readyReplicas") and self._can_adopt(sts["spec"]["template"]["spec"])
                status = "running" if ready else "starting"
            name = sts["metadata"]["name"]
            created = sts["metadata"].get("creationTimestamp")
            result.append(
                SandboxListing(
                    sandbox_id=sandbox_id,
                    name=name,
                    container_id=f"{name}-0",
                    session_id=None if pool else labels.get("carapace.session"),
                    pool=pool,
                    hot=pool and labels.get(HOT_LABEL) == "true",
                    status=status,
                    image=_sandbox_image(sts),
                    created_at=datetime.fromisoformat(created) if created else None,
                )
            )
        return result

    async def claim_warm_sandbox(self, name: str, session_id: str) -> bool:
        """Relabel a warm-pool StatefulSet as claimed by *session_id*."""
        sts_name = _sanitize_pod_name(name)
        api = await self._ensure_api()
        sts = await StatefulSet.get(sts_name, namespace=self._namespace, api=api)

        metadata_labels = sts.raw.get("metadata", {}).get("labels", {})
        if metadata_labels.get("carapace.pool") != "true":
            # Not an unclaimed pool member (already claimed or not a pool sandbox).
            return False

        # Claim the pool member: drop the pool marker and stamp the owning session.
        # A merge patch deletes a label only via an explicit null — omitting the key
        # would leave carapace.pool in place. carapace.session is safe to set because
        # the selector keys off the immutable carapace.sandbox.
        await sts.patch(
            {
                "metadata": {
                    "labels": {
                        "carapace.pool": None,
                        # A claimed hot sandbox is a session's: the start-up cleanup of hot members must not see it.
                        HOT_LABEL: None,
                        "carapace.session": session_id,
                    }
                }
            }
        )
        return True

    async def mark_hot_sandbox(self, name: str) -> bool:
        sts = await StatefulSet.get(_sanitize_pod_name(name), namespace=self._namespace, api=await self._ensure_api())
        if sts.raw.get("metadata", {}).get("labels", {}).get("carapace.pool") != "true":
            return False
        await sts.patch({"metadata": {"labels": {HOT_LABEL: "true"}}})
        return True

    def _session_pvc_name(self, name: str) -> str:
        return f"session-data-{_sanitize_pod_name(name)}-0"

    async def _load_pvc_info(self, name: str) -> tuple[bool, int | None]:
        pvc_name = self._session_pvc_name(name)
        api = await self._ensure_api()
        try:
            pvc = await _PersistentVolumeClaim.get(pvc_name, namespace=self._namespace, api=api)
        except kr8s.NotFoundError:
            return False, None
        storage = pvc.raw.get("spec", {}).get("resources", {}).get("requests", {}).get("storage")
        return True, _parse_quantity_to_bytes(storage)

    async def inspect_sandbox(
        self,
        session_id: str,
        name: str,
        container_id: str | None = None,
    ) -> SandboxInspection:
        sts_name = _sanitize_pod_name(name)
        pod_name = container_id or f"{sts_name}-0"
        api = await self._ensure_api()
        storage_present, provisioned_bytes = await self._load_pvc_info(name)

        try:
            sts = await StatefulSet.get(sts_name, namespace=self._namespace, api=api)
        except kr8s.NotFoundError:
            return SandboxInspection(
                exists=False,
                status="missing",
                storage_present=storage_present,
                provisioned_bytes=provisioned_bytes,
            )

        replicas = sts.raw.get("spec", {}).get("replicas", 1) or 0
        if replicas == 0:
            return SandboxInspection(
                exists=True,
                status="scaled_down",
                resource_id=sts_name,
                resource_kind="statefulset",
                storage_present=storage_present,
                provisioned_bytes=provisioned_bytes,
            )

        try:
            pod = await Pod.get(pod_name, namespace=self._namespace, api=api)
            phase = pod.status.phase or "Unknown"
        except kr8s.NotFoundError:
            phase = "Pending"

        status_by_phase: dict[str, Literal["running", "pending", "stopped", "error"]] = {
            "Running": "running",
            "Pending": "pending",
            "Unknown": "pending",
            "Succeeded": "stopped",
            "Failed": "error",
        }
        status = status_by_phase.get(phase, "error")
        return SandboxInspection(
            exists=True,
            status=status,
            resource_id=pod_name,
            resource_kind="pod",
            storage_present=storage_present,
            provisioned_bytes=provisioned_bytes,
        )

    async def measure_workspace_usage(self, session_id: str, container_id: str | None = None) -> int | None:
        if not container_id or not await self.is_running(container_id):
            return None
        result = await self.exec(container_id, "df -B1 --output=used /workspace 2>/dev/null | tail -n 1", timeout=30)
        if result.exit_code != 0:
            return None
        first_line = result.output.strip().splitlines()
        if not first_line:
            return None
        try:
            return int(first_line[0].strip())
        except ValueError:
            return None

    async def _delete_sts_if_exists(self, sts_name: str) -> None:
        api = await self._ensure_api()
        sts = await StatefulSet(
            {
                "apiVersion": "apps/v1",
                "kind": "StatefulSet",
                "metadata": {"name": sts_name, "namespace": self._namespace},
            },
            api=api,
        )
        try:
            await sts.delete(propagation_policy="Foreground", force=True)
            logger.info(f"Deleted StatefulSet {sts_name}")
        except kr8s.NotFoundError:
            logger.debug(f"StatefulSet {sts_name} already gone, skip delete")

    async def _delete_session_pvc_if_exists(self, name: str) -> None:
        pvc_name = self._session_pvc_name(name)
        api = await self._ensure_api()
        pvc = await _PersistentVolumeClaim(
            {
                "apiVersion": "v1",
                "kind": "PersistentVolumeClaim",
                "metadata": {"name": pvc_name, "namespace": self._namespace},
            },
            api=api,
        )
        try:
            await pvc.delete(force=True)
            logger.info(f"Deleted PVC {pvc_name}")
        except kr8s.NotFoundError:
            logger.debug(f"PVC {pvc_name} already gone, skip delete")

    # ------------------------------------------------------------------
    # Pod helpers
    # ------------------------------------------------------------------

    async def _delete_pod_if_exists(self, pod_name: str) -> None:
        api = await self._ensure_api()
        pod = await Pod(
            {"apiVersion": "v1", "kind": "Pod", "metadata": {"name": pod_name, "namespace": self._namespace}},
            api=api,
        )
        try:
            await pod.delete(force=True)
            logger.info(f"Deleted pod {pod_name}")
        except kr8s.NotFoundError:
            logger.debug(f"Pod {pod_name} already gone, skip delete")

    # ------------------------------------------------------------------
    # Exec
    # ------------------------------------------------------------------

    async def exec(
        self,
        container_id: str,
        command: str | list[str],
        timeout: int = 30,
        env: dict[str, str] | None = None,
        workdir: str | None = None,
        stdin: bytes | None = None,
    ) -> ExecResult:
        shell_cmd = command if isinstance(command, str) else shlex.join(command)
        if workdir:
            shell_cmd = f"cd {shlex.quote(workdir)} && {shell_cmd}"
        # Absolute paths: the agent can write to the directories on PATH.
        exec_command = ["/bin/bash", "-c", shell_cmd]
        if env:
            exec_command, stdin = _with_env_on_stdin(shell_cmd, env, stdin)
        logger.debug(f"Exec in pod {container_id}: {shell_cmd} (timeout={timeout}s)")

        try:
            api = await self._ensure_api()
            pod = await Pod.get(container_id, namespace=self._namespace, api=api)
            if not self._can_adopt(pod.raw["spec"]):
                raise ContainerGoneError(f"Pod {container_id} predates the sandbox egress check")

            async def _do_exec() -> ExecResult:
                try:
                    if stdin is None:
                        completed = await pod.exec(
                            exec_command,
                            container=_SANDBOX_CONTAINER,
                            check=False,
                            capture_output=True,
                        )
                        stdout_bytes, stderr_bytes, exit_code = completed.stdout, completed.stderr, completed.returncode
                    else:
                        stdout_bytes, stderr_bytes, exit_code = await self._exec_with_stdin(
                            api, pod, exec_command, stdin
                        )
                except ExecRefusedError as exc:
                    raise ContainerGoneError(f"The container of pod {container_id} takes no exec") from exc
                except (kr8s.ExecError, ExecProtocolError) as exc:
                    logger.warning(f"Exec protocol error in pod {container_id}: {exc}")
                    return ExecResult.unfinished(1, "Error: exec protocol error")
                stdout = stdout_bytes.decode("utf-8", errors="replace") if stdout_bytes else ""
                stderr = stderr_bytes.decode("utf-8", errors="replace") if stderr_bytes else ""
                return ExecResult.from_streams(exit_code, stdout, stderr)

            if timeout:
                result = await asyncio.wait_for(_do_exec(), timeout=timeout)
            else:
                result = await _do_exec()

        except kr8s.NotFoundError as exc:
            raise ContainerGoneError(f"Pod {container_id} no longer exists") from exc
        except WebSocketUpgradeError as exc:
            # How the API server passes on that the kubelet found no running container to exec into, unless it had
            # accepted the websocket already (see ExecRefusedError).
            if exc.response.status_code != 500:
                raise
            raise ContainerGoneError(f"The container of pod {container_id} takes no exec") from exc
        except httpx.InvalidURL:
            # The exec API carries the command in the URL query, which httpx caps at
            # 65536 chars per component; nothing was sent, so the agent can retry smaller.
            logger.warning(f"Command too long for pod exec in {container_id} ({len(shell_cmd)} chars)")
            return ExecResult.unfinished(
                126,
                f"Error: command too long ({len(shell_cmd)} chars) for the sandbox exec API. "
                "Pass large content through a file instead of inlining it in the command.",
            )
        except TimeoutError:
            logger.warning(f"Command timed out in pod {container_id} after {timeout}s: {shell_cmd}")
            return ExecResult.unfinished(-1, f"Error: command timed out ({timeout}s)")

        if result.exit_code != 0:
            logger.debug(f"Command exited {result.exit_code} in pod {container_id}: {shell_cmd}")
        # Without a stderr the exec broke off, which a dying container can cause too.
        may_have_died = result.exit_code == SIGKILL_EXIT_CODE or result.stderr is None
        if may_have_died and (reason := await self._container_death(pod)) is not None:
            logger.warning(f"Container of pod {container_id} died under a command: {reason}")
            return result.model_copy(update={"container_died": reason})
        return result

    async def _container_death(self, pod: Pod) -> str | None:
        """Why the sandbox container died that *pod* had when a command in it ended; None if it still runs."""
        api = await self._ensure_api()
        takes_exec = await self._takes_exec(api, pod)
        container_id = _sandbox_container_status(pod.raw).get("containerID")
        same_container_runs = False
        try:
            async with asyncio.timeout(_DEATH_REPORT_TIMEOUT_SECONDS):
                while True:
                    try:
                        current = (await Pod.get(pod.name, namespace=self._namespace, api=api)).raw
                    except (kr8s.ServerError, kr8s.APITimeoutError, httpx.HTTPError) as exc:
                        logger.debug(f"Could not read pod {pod.name}: {type(exc).__name__}: {exc}")
                        await asyncio.sleep(_DEATH_REPORT_POLL_SECONDS)
                        continue
                    # The StatefulSet gives a new pod the old one's name.
                    if current["metadata"]["uid"] != pod.raw["metadata"]["uid"]:
                        return "its pod was deleted"
                    if current["status"].get("reason") == "Evicted":
                        return f"its pod was evicted ({current['status'].get('message', 'no reason given')})"
                    status = _sandbox_container_status(current)
                    for state in (status.get("state", {}), status.get("lastState", {})):
                        ended = state.get("terminated")
                        if ended is not None and ended.get("containerID") == container_id:
                            return self._describe_termination(ended)
                    same_container_runs = _sandbox_container_runs(current) and status.get("containerID") == container_id
                    if takes_exec and same_container_runs:
                        return None
                    await asyncio.sleep(_DEATH_REPORT_POLL_SECONDS)
        except kr8s.NotFoundError:
            return "its pod was deleted"
        except TimeoutError:
            # The kubelet had the time to report a death, so a container it still calls running only refused the check.
            return None if same_container_runs else "Kubernetes gave no reason"

    async def _takes_exec(self, api: Api, pod: Pod) -> bool:
        """Whether the pod's sandbox container runs a command right now.

        Not through kr8s's own exec: that waits for the pod to be ready, so for the next container, and crashes on
        an exec that fails without an exit code.
        """
        succeeded = False
        try:
            async with asyncio.timeout(_DEATH_REPORT_TIMEOUT_SECONDS):
                _, _, exit_code = await self._exec_with_stdin(api, pod, ["/bin/bash", "-c", ":"], b"")
            succeeded = exit_code == 0
        # httpx-ws runs an open socket in a task group, which wraps what goes wrong inside it in an ExceptionGroup.
        except* (HTTPXWSException, ExecProtocolError, httpx.HTTPError, TimeoutError) as group:
            logger.debug(f"Pod {pod.name} takes no exec: {group.exceptions!r}")
        return succeeded

    def _describe_termination(self, terminated: dict) -> str:
        if terminated.get("reason") != "OOMKilled":
            return f"{terminated.get('reason', 'no reason given')}, exit code {terminated['exitCode']}"
        limit = (self._resource_spec or {}).get("limits", {}).get("memory")
        return "it ran out of memory" + (f" (limit {limit})" if limit else "")

    @staticmethod
    async def _exec_with_stdin(api: Api, pod: Pod, command: list[str], stdin: bytes) -> tuple[bytes, bytes, int]:
        """Exec over the v5 subprotocol, which kr8s lacks, reusing its authenticated session.

        Unlike kr8s's own exec it doesn't wait for the pod to be ready: a container that doesn't run refuses it.
        """
        async with api.open_websocket(
            version=pod.version,
            url=f"{pod.endpoint}/{pod.name}/exec",
            namespace=pod.namespace,
            subprotocols=(EXEC_V5_PROTOCOL,),
            params={
                "command": command,
                "container": _SANDBOX_CONTAINER,
                "stdin": "true",
                "stdout": "true",
                "stderr": "true",
            },
        ) as ws:
            # Caught in here: httpx-ws would wrap what leaves the block in an ExceptionGroup.
            try:
                return await exec_v5(ws, stdin)
            except ExecProtocolError as exc:
                failure = exc
            except HTTPXWSException as exc:
                failure = ExecProtocolError(f"exec websocket ended before the status frame: {exc!r}")
        raise failure

    # ------------------------------------------------------------------
    # Low-level operations
    # ------------------------------------------------------------------

    async def remove(self, container_id: str) -> None:
        await self._delete_pod_if_exists(container_id)

    async def is_running(self, container_id: str) -> bool:
        try:
            api = await self._ensure_api()
            pod = await Pod.get(container_id, namespace=self._namespace, api=api)
            return (
                pod.status.phase == "Running" and _sandbox_container_runs(pod.raw) and self._can_adopt(pod.raw["spec"])
            )
        except (kr8s.NotFoundError, kr8s.ServerError):
            return False

    async def logs(self, container_id: str, tail: int | None = 40) -> str:
        api = await self._ensure_api()
        try:
            pod = await Pod.get(container_id, namespace=self._namespace, api=api)
        except (kr8s.NotFoundError, kr8s.ServerError) as exc:
            logger.debug(f"logs(): Pod.get failed for {container_id}: {type(exc).__name__}: {exc!r}")
            return "(pod not found or logs unavailable)"
        if not self._can_adopt(pod.raw["spec"]) or _is_terminating(pod.raw):
            return "(waiting for replacement pod)"
        # Between restarts the kubelet still serves the dead container's log: right for a look at its last lines,
        # wrong for the wait for the ready marker (no *tail*), which that log has too.
        if pod.status.phase != "Running" or (tail is None and not _sandbox_container_runs(pod.raw)):
            self._raise_for_failed_init(pod.raw)
            return "(waiting for sandbox container)"
        try:
            lines: list[str] = []
            async for line in pod.logs(container="sandbox", tail_lines=tail or 10, timestamps=True):
                lines.append(line)
            return "\n".join(lines)
        except (kr8s.NotFoundError, kr8s.ServerError) as exc:
            logger.debug(f"logs(): pod.logs failed for {container_id}: {type(exc).__name__}: {exc!r}")
            return "(pod not found or logs unavailable)"

    def image_exists(self, tag: str) -> bool:
        """In Kubernetes, image pulls are handled by the kubelet."""
        return True

    def sandbox_hostname(self, container_id: str) -> str:
        # A sandbox's container id is its pod name, which is also the pod's hostname.
        return container_id

    async def resolve_self_network_name(self, logical_name: str) -> str:
        """No-op in Kubernetes — network names don't need resolution."""
        return logical_name

    async def ensure_network(self, name: str, *, internal: bool = False) -> None:
        """No-op in Kubernetes — networking is handled by NetworkPolicy manifests."""

    async def get_self_network_info(self) -> dict[str, str]:
        """Return the pod's own IP address."""
        hostname = os.environ.get("HOSTNAME", socket.gethostname())
        try:
            api = await self._ensure_api()
            pod = await Pod.get(hostname, namespace=self._namespace, api=api)
            ip = pod.status.get("podIP")
            if ip:
                return {"pod": ip}
        except (kr8s.NotFoundError, kr8s.ServerError):
            pass

        try:
            return {"hostname": await asyncio.to_thread(socket.gethostbyname, hostname)}
        except Exception:
            return {}

    async def get_host_ip(self, network: str) -> str | None:
        """Return the ClusterIP of the server's Service, where sandboxes reach the proxy."""
        svc_dns = f"{self._server_service}.{self._namespace}.svc"
        try:
            return await asyncio.to_thread(socket.gethostbyname, svc_dns)
        except socket.gaierror as exc:
            raise RuntimeError(f"Cannot resolve the server Service {svc_dns}: {exc}") from exc

    async def write_stdout_log(self, container_id: str, message: str) -> None:
        quoted_message = shlex.quote(message)
        result = await self.exec(
            container_id,
            f"printf '%s\\n' {quoted_message} > /proc/1/fd/1",
            timeout=5,
        )
        if result.exit_code != 0:
            raise RuntimeError(f"stdout log write failed: {result.output}")
