"""The API's Kubernetes client (docs/specs/api.md R32, D29; k8s D43): httpx to the API server that
`KUBERNETES_SERVICE_HOST` and `KUBERNETES_SERVICE_PORT` name, with the pod's ServiceAccount, `factory-api`, whose
token, CA and namespace are read for each call, since the kubelet rotates the token; each call times out after 30
seconds. It makes only R25's and R27 to R30's calls: `create` and `get` of `playbookruns` and `runmessages` in its
namespace. Neither the token nor the header is logged, and no error's text holds them. `app.py` sees it as `Cluster`,
so that the tests use a fake (A12). The orchestrator's client (`orchestrator/k8s.py`) is its model, not imported."""

from __future__ import annotations

import os
import ssl
from collections.abc import Mapping
from collections.abc import Sequence
from pathlib import Path
from typing import Any
from typing import Protocol
from uuid import UUID

import httpx

from shibui_runtime.factory.store import InputRow

API_VERSION = 'shibui-runtime.crichter.io/v1alpha1'
SERVICE_ACCOUNT = Path('/var/run/secrets/kubernetes.io/serviceaccount')
TIMEOUT_S = 30.0  # R32
RUNS = 'playbookruns'  # operator R23
MESSAGES = 'runmessages'  # operator R24
RUN_LABEL = 'shibui-runtime.crichter.io/run'  # operator R24, R25: a message's run
REFUSED = (400, 422)  # R27: the cluster refuses the object


class ClusterError(Exception):
    """R27 to R29, R32: a call that failed: no answer within 30 seconds, an answer R27 doesn't name (a 401, 403, 429,
    a 5xx, a create's 404), a missing token, CA or namespace file or in-cluster variable. The API answers it 503; its
    text names the call, never the token."""


class ClusterRefusedError(Exception):
    """R27, R28: the API server refused the object (400 or 422); the text is its message."""


class Cluster(Protocol):
    async def create(self, plural: str, body: dict[str, Any]) -> bool:
        """R27, R28: True when created; False when an object of its name exists (409), R25's repeat. Raises
        `ClusterRefusedError` or `ClusterError`."""
        ...

    async def get(self, plural: str, name: str) -> dict[str, Any] | None:
        """R25, R28, R29: the object, or None when there is none (404). Raises `ClusterError`."""
        ...


def file_refs(rows: Sequence[InputRow]) -> list[dict[str, Any]]:
    """R27, R28, inputs D18: each put file's `name`, `key`, `sha256` and `bytes`, as the resources hold them."""
    return [{'name': r.name, 'key': r.key, 'sha256': r.sha256, 'bytes': r.bytes} for r in rows]


def playbook_run(task_id: UUID, spec: Mapping[str, Any]) -> dict[str, Any]:
    """R27, operator R23: the run named by the task's ID; a field without a value is left out, since the definition's
    fields aren't nullable."""
    return {
        'apiVersion': API_VERSION,
        'kind': 'PlaybookRun',
        'metadata': {'name': str(task_id)},
        'spec': {name: value for name, value in spec.items() if value is not None},
    }


def run_message(message_id: UUID, run: Mapping[str, Any], spec: Mapping[str, Any]) -> dict[str, Any]:
    """R28, operator R24, R25: the message named by its ID, `run` the run's name, with the label
    `shibui-runtime.crichter.io/run` and an owner reference to `run`, its uid, `controller: true` and no
    `blockOwnerDeletion`; a field without a value is left out."""
    name = run['metadata']['name']
    return {
        'apiVersion': API_VERSION,
        'kind': 'RunMessage',
        'metadata': {
            'name': str(message_id),
            'labels': {RUN_LABEL: name},
            'ownerReferences': [
                {
                    'apiVersion': API_VERSION,
                    'kind': 'PlaybookRun',
                    'name': name,
                    'uid': run['metadata']['uid'],
                    'controller': True,
                }
            ],
        },
        'spec': {'run': name} | {key: value for key, value in spec.items() if value is not None},
    }


def status_message(response: httpx.Response) -> str:
    """R27: the `Status` object's `message`, or the body's text when it has none."""
    try:
        body = response.json()
    except ValueError:
        body = None
    message = body.get('message') if isinstance(body, dict) else None
    return message if isinstance(message, str) and message else response.text


class K8sCluster:
    """`Cluster` on the API server. `transport` replaces the one made from the CA file, for the tests."""

    def __init__(
        self,
        *,
        environ: Mapping[str, str] = os.environ,
        service_account: Path = SERVICE_ACCOUNT,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.environ = environ
        self.service_account = service_account
        self.transport = transport

    def _variable(self, name: str) -> str:
        value = self.environ.get(name)
        if not value:
            raise LookupError(f'{name} is not set')
        return value

    def _ca(self) -> ssl.SSLContext:
        """The cluster's CA, from its file; ssl's error names no file, so this one does (ssl.SSLError is an
        OSError)."""
        path = self.service_account / 'ca.crt'
        try:
            return ssl.create_default_context(cafile=str(path))
        except OSError as e:
            raise OSError(f'{path}: {e}') from None

    async def _call(self, call: str, plural: str, name: str, body: dict[str, Any] | None = None) -> httpx.Response:
        """One call: the token, the CA and the namespace read now; a missing one, or no answer, is a `ClusterError`
        naming the call."""
        what = f'the Kubernetes API: {call} {plural}/{name}'
        try:
            server = f'https://{self._variable("KUBERNETES_SERVICE_HOST")}:{self._variable("KUBERNETES_SERVICE_PORT")}'
            token = (self.service_account / 'token').read_text().strip()
            namespace = (self.service_account / 'namespace').read_text().strip()
            transport = self.transport or httpx.AsyncHTTPTransport(verify=self._ca())
        except (OSError, LookupError) as e:
            raise ClusterError(f'{what}: {e}') from None
        url = f'{server}/apis/{API_VERSION}/namespaces/{namespace}/{plural}'
        headers = {'Authorization': f'Bearer {token}'}
        try:
            async with httpx.AsyncClient(transport=transport, timeout=TIMEOUT_S) as client:
                if body is not None:
                    return await client.post(url, params={'fieldValidation': 'Strict'}, json=body, headers=headers)
                return await client.get(f'{url}/{name}', headers=headers)
        except httpx.HTTPError as e:
            raise ClusterError(f'{what}: no answer: {type(e).__name__}: {e}') from None

    async def create(self, plural: str, body: dict[str, Any]) -> bool:
        """R27, R28: `POST` with `fieldValidation=Strict`, so a field the definition doesn't know is refused, not
        dropped. 200 or 201: created; 409: exists; 400 or 422: refused with the API server's message; anything else
        fails."""
        name = body['metadata']['name']
        response = await self._call('create', plural, name, body)
        if response.status_code in (200, 201):
            return True
        if response.status_code == 409:
            return False
        if response.status_code in REFUSED:
            raise ClusterRefusedError(status_message(response))
        raise ClusterError(f'the Kubernetes API: create {plural}/{name}: answered {response.status_code}')

    async def get(self, plural: str, name: str) -> dict[str, Any] | None:
        """R25, R28, R29: 200 is the object, 404 none; anything else fails."""
        response = await self._call('get', plural, name)
        if response.status_code == 404:
            return None
        if response.status_code == 200:
            try:
                found = response.json()
            except ValueError:
                found = None
            if isinstance(found, dict):
                return found
        raise ClusterError(f'the Kubernetes API: get {plural}/{name}: answered {response.status_code}')
