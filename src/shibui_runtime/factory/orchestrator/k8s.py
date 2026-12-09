"""The orchestrator's Kubernetes client (docs/specs/orchestrator.md D39, R20; k8s R2): it only ever creates a job's
`FactoryJob` (operator R4), through httpx, with the pod's ServiceAccount, in the standard in-cluster
configuration: the API server from `KUBERNETES_SERVICE_HOST` and `KUBERNETES_SERVICE_PORT`, and the token, the CA and
the namespace read for each call, since the kubelet rotates the token. `core.py` sees it as `FactoryJobs`."""

from __future__ import annotations

import os
import ssl
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import httpx

from shibui_runtime.factory import contracts as c
from shibui_runtime.factory.orchestrator.core import JobRefusedError
from shibui_runtime.factory.orchestrator.core import job_name

API_VERSION = 'shibui-runtime.crichter.io/v1alpha1'
SERVICE_ACCOUNT = Path('/var/run/secrets/kubernetes.io/serviceaccount')
TIMEOUT_S = 30.0  # R20: no answer within 30 seconds leaves the job for the next sweep
# R20, operator R17b: the operator removes it once the FactoryJob's end is reported, so one deleted before the operator
# first saw it still reports its end
FINALIZER = 'shibui-runtime.crichter.io/report'
CREATED = (200, 201, 409)  # R20, D35: 409 (already exists) counts as created
REFUSED = (400, 422)  # R20: the cluster refuses the object


def factory_job(job: c.ClaudeJob) -> dict[str, Any]:
    """R20, operator R4: the name `<job id>-a<attempt>` and the finalizer (operator R17b), no other metadata;
    `spec.job` the job's spec, and the fields the operator needs copied beside it."""
    return {
        'apiVersion': API_VERSION,
        'kind': 'FactoryJob',
        'metadata': {'name': job_name(job.job_id, job.attempt), 'finalizers': [FINALIZER]},
        'spec': {
            'job': job.model_dump(mode='json'),
            'taskId': str(job.task_id),
            'jobId': str(job.job_id),
            'attempt': job.attempt,
            'repo': job.repo,
            'pool': job.pool,
        },
    }


class K8sFactoryJobs:
    """`FactoryJobs` on the API server. `transport` replaces the one made from the CA file, for the tests."""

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

    async def create(self, job: c.ClaudeJob) -> None:
        """R20: `POST` with `fieldValidation=Strict`, so a field the applied definition doesn't know is refused, not
        dropped. 201, 200 or 409: created; 400 or 422: `JobRefusedError` with the `Status` object's message, or the
        body's text; anything else, a missing file or variable included, raises."""
        server = f'https://{self._variable("KUBERNETES_SERVICE_HOST")}:{self._variable("KUBERNETES_SERVICE_PORT")}'
        token = (self.service_account / 'token').read_text().strip()
        namespace = (self.service_account / 'namespace').read_text().strip()
        transport = self.transport or httpx.AsyncHTTPTransport(
            verify=ssl.create_default_context(cafile=str(self.service_account / 'ca.crt'))
        )
        async with httpx.AsyncClient(transport=transport, timeout=TIMEOUT_S) as client:
            response = await client.post(
                f'{server}/apis/{API_VERSION}/namespaces/{namespace}/factoryjobs',
                params={'fieldValidation': 'Strict'},
                json=factory_job(job),
                headers={'Authorization': f'Bearer {token}'},
            )
        if response.status_code in CREATED:
            return
        if response.status_code in REFUSED:
            raise JobRefusedError(status_message(response))
        raise RuntimeError(f'the API server answered {response.status_code}: {response.text[:500]}')


def status_message(response: httpx.Response) -> str:
    """R20: the `Status` object's `message`, or the body's text when it has none."""
    try:
        body = response.json()
    except ValueError:
        body = None
    message = body.get('message') if isinstance(body, dict) else None
    return message if isinstance(message, str) and message else response.text
