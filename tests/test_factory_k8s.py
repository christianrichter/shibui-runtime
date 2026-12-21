"""The factory on k8s (docs/specs/k8s.md A1 to A7, A9 and A10, A11's probes, A12's operator Role, the workers'
ServiceAccount and Role, and their result sidecar): what `helm template`
renders of the chart charts/factory/ with the test values (D35), and with other values, checked directly; the
Dockerfile and the workflows .github/workflows/ci.yml (D37, D56), .github/workflows/docs.yml (D38) and
.github/workflows/cleanup.yml (D55), its step run with a stub `gh` and a stub `curl`; the operator's build
in operator/ and its definitions in charts/factory/crds/ (operator R21, R22), `FactoryJob`'s, `JobResult`'s (operator
D24), from M9 `PlaybookRun`'s and `RunMessage`'s, with A13's rights of the operator's Role for them (D45, R2), and from
M10 `Playbook`'s, with A14's rights of the operator's Role for it (D47, D48, R2), and A14's chart without a playbook's
ConfigMap (D49); A15's chart without RabbitMQ (D50); A9's built-in playbooks as the chart's `Playbook`s (D51); from
M12 `Workspace`'s definition, with A16's rights of the operator's Role for it (D52, D53, R2), and from its cleanup
A16's chart without a workspace (D54). Nothing reaches a cluster."""

from __future__ import annotations

import hashlib
import json
import os
import posixpath
import re
import shutil
import subprocess
import tomllib
from collections.abc import Callable
from collections.abc import Mapping
from datetime import UTC
from datetime import datetime
from datetime import timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

import jsonschema
import pytest
import yaml

from shibui_runtime.factory.api.k8s import playbook_run
from shibui_runtime.factory.api.k8s import run_message
from shibui_runtime.factory.client.playbook import render_playbooks
from shibui_runtime.factory.orchestrator import main as orchestrator_main
from shibui_runtime.factory.orchestrator.sync import SYNC_PORT
from shibui_runtime.factory.playbooks.files import check_playbook_files
from shibui_runtime.factory.playbooks.load import version_of
from shibui_runtime.factory.sidecar import main as sidecar_main
from shibui_runtime.factory.testing import TEMPLATE
from shibui_runtime.factory.worker import job as worker_job
from tests.factory_fakes import commit
from tests.factory_fakes import git

ROOT = Path(__file__).resolve().parents[1]
CHART = ROOT / 'charts' / 'factory'
PLAYBOOKS = ROOT / 'playbooks'  # the built-in playbooks, which the chart's link `playbooks` points to (D51)
CHART_VALUES = ROOT / 'tests' / 'fixtures' / 'factory' / 'chart-values.yaml'  # a deployment's settings
EXAMPLE_VALUES = ROOT / 'examples' / 'values.yaml'
NAME = 'app.kubernetes.io/name'
PART_OF = 'app.kubernetes.io/part-of'
RUNTIME_IMAGE = 'registry.example.com/example-org/runtime'
DEPLOYED = f'{RUNTIME_IMAGE}:unset'  # the test values' tag (R5, D35)
WORKER = 'factory-worker'
WORKLOADS = ('postgres', 'api', 'orchestrator', 'linear', 'operator')
SINGLETONS = ('orchestrator', 'linear')  # D23
TINI = ['tini', '--']  # D18
REF = re.compile(r'\$\(([A-Za-z_][A-Za-z0-9_]*)\)')  # k8s's $(X)
ALL = '(all of it)'  # a Secret taken by envFrom
MOUNTED = '(mounted)'  # a Secret mounted as files
OPTIONAL = '(optional)'  # a key taken with `optional: true`, after its name
# R2, D8, D43: the pods that mount a ServiceAccount token, and their ServiceAccounts; from M9's cleanup not the
# orchestrator's (orchestrator D49)
TOKENS = {'operator': 'factory-operator', 'api': 'factory-api'}
# R2, D42: the pods that run as a ServiceAccount of the chart's: these, the orchestrator's without its token, and the
# workers', whose token only their result sidecar mounts, through the volume `token` (R4)
ACCOUNTS = TOKENS | {'orchestrator': 'factory-orchestrator', WORKER: 'factory-worker'}
SIDECAR = 'result-sidecar'
RESULT_DIR = '/opt/factory/result'  # R4: the `emptyDir` `result`, FACTORY_RESULT_DIR (worker R39, R40)
ACCOUNT_DIR = '/var/run/secrets/kubernetes.io/serviceaccount'  # R4: where the sidecar mounts the volume `token`

# R3's table and A2
KINDS = dict.fromkeys(WORKLOADS, 'StatefulSet') | {'api': 'Deployment', 'operator': 'Deployment'}
RUNTIME = ('api', 'orchestrator', 'linear')  # on the runtime image, each its module's entrypoint (R5)
IMAGES = {'postgres': 'postgres:16'}  # R5
CLAIMED = {'postgres': '/var/lib/postgresql/data'}  # D13, R3's table: the data's path
SERVED = ('postgres', 'api', 'orchestrator', 'linear')  # a ClusterIP Service of the name
READY_ON_PORT = ('api', 'linear')  # D24
READY_ON_FILE = {'orchestrator': orchestrator_main.READY_FILE}  # D29
CLAIM = {'accessModes': ['ReadWriteOnce'], 'resources': {'requests': {'storage': '5Gi'}}}  # D13
DATA_NODE = {'kubernetes.io/hostname': 'node-a'}
# worker R24, k8s R4, in this order; the commit identity from the test values' `git` (worker D40)
WORKER_ENV = {
    'AWS_REGION': 'eu-central-1',
    'FACTORY_RESULT_DIR': RESULT_DIR,
    'FACTORY_GIT_NAME': 'Factory Bot',
    'FACTORY_GIT_EMAIL': 'bot@example.com',
}
GIT_IDENTITY = ('FACTORY_GIT_NAME', 'FACTORY_GIT_EMAIL')  # only the workers' (worker D40)
# D50: the broker's variables, which no pod gets (R10)
BROKER_VARIABLES = ('AMQP_URL', 'RABBITMQ_MANAGEMENT_URL', 'FACTORY_WORKER_AMQP_URL', 'FACTORY_RABBITMQ_PASSWORD')
# D34, D54: the directory the workspace's three files were mounted in; no pod mounts anything under it
CONF = '/opt/factory/conf'

# The objects the chart renders with the test values, as (kind, name): a deployment's running objects (D35's
# takeover), and from D51 the built-in playbooks' `Playbook`s; and each one's name label, as R1 gives it
OBJECTS = {
    ('Deployment', 'api'): 'api',
    ('Service', 'api'): 'api',
    ('ServiceAccount', 'factory-api'): 'api',
    ('Role', 'factory-api'): 'api',
    ('RoleBinding', 'factory-api'): 'api',
    ('StatefulSet', 'linear'): 'linear',
    ('Service', 'linear'): 'linear',
    ('Service', 'linear-pods'): 'linear',
    ('StatefulSet', 'orchestrator'): 'orchestrator',
    ('Service', 'orchestrator'): 'orchestrator',
    ('Service', 'orchestrator-pods'): 'orchestrator',
    ('ServiceAccount', 'factory-orchestrator'): 'orchestrator',
    ('Deployment', 'operator'): 'operator',
    ('ServiceAccount', 'factory-operator'): 'operator',
    ('Role', 'factory-operator'): 'operator',
    ('RoleBinding', 'factory-operator'): 'operator',
    ('StatefulSet', 'postgres'): 'postgres',
    ('Service', 'postgres'): 'postgres',
    ('Service', 'postgres-pods'): 'postgres',
    ('ServiceAccount', 'factory-worker'): WORKER,
    ('Role', 'factory-worker'): WORKER,
    ('RoleBinding', 'factory-worker'): WORKER,
    ('ConfigMap', 'factory-worker-job'): 'operator',
    ('Ingress', 'factory-hooks'): 'linear',
    ('Ingress', 'factory-api'): 'api',
    ('Playbook', 'job'): 'factory',
    ('Playbook', 'question'): 'factory',
    ('Playbook', 'small-change'): 'factory',
    ('Playbook', 'software-change'): 'factory',
}
BUILT_IN = ('job', 'question', 'small-change', 'software-change')  # D51: the built-in playbooks the chart renders

# R10
POSTGRES_PASSWORD = ('factory-env', 'FACTORY_POSTGRES_PASSWORD')
API_TOKEN = ('factory-env', 'FACTORY_API_TOKEN')
OPERATOR_TOKEN = ('factory-env', 'FACTORY_OPERATOR_TOKEN')  # the sync call's (D40)
# inputs R2, D3, worker D41: the bucket by key, the workers' keys and their role by key when the Secret holds them, and
# nothing else of the workers' Secret: the API's alone (R10; orchestrator D44)
API_S3 = {('factory-env-docker', 'FACTORY_S3_BUCKET')} | {
    ('factory-env-docker', f'{key} {OPTIONAL}')
    for key in ('AWS_ACCESS_KEY_ID', 'AWS_SECRET_ACCESS_KEY', 'FACTORY_AWS_ROLE_ARN')
}
SECRETS = {
    'postgres': {POSTGRES_PASSWORD},
    'api': {POSTGRES_PASSWORD, API_TOKEN, *API_S3},
    'orchestrator': {POSTGRES_PASSWORD, OPERATOR_TOKEN, ('factory-env-docker-file', MOUNTED)},  # no broker (D49)
    'linear': {POSTGRES_PASSWORD, API_TOKEN, ('factory-env-linear', ALL)},
    'operator': {OPERATOR_TOKEN},
    WORKER: {('factory-env-docker', ALL)},
}


def helm_path() -> str:
    """`helm` on PATH; without it the test fails naming helm (A9)."""
    path = shutil.which('helm')
    if path is None:
        pytest.fail('helm is not on PATH: these tests render the chart charts/factory with `helm template` (k8s A9)')
    return path


def helm(*args: str) -> subprocess.CompletedProcess[str]:
    """`helm` from PATH with the args (A9)."""
    return subprocess.run(  # noqa: S603 (the args are the test's)
        [helm_path(), *args],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )


def helm_template(values: Path, chart: Path = CHART) -> list[dict[str, Any]]:
    """`helm template -n factory` of the chart, or of a packaged one, with a values file (A9, D35)."""
    done = helm('template', 'factory', str(chart), '-n', 'factory', '-f', str(values))
    assert done.returncode == 0, f'`helm template` of the chart exited {done.returncode}: {done.stderr}'
    return [document for document in yaml.safe_load_all(done.stdout) if document is not None]


@pytest.fixture(scope='module')
def rendered() -> list[dict[str, Any]]:
    """The chart rendered with the test values, once (A9, D35)."""
    return helm_template(CHART_VALUES)


def by_kind(rendered: list[dict[str, Any]], kind: str) -> dict[str, dict[str, Any]]:
    return {item['metadata']['name']: item for item in rendered if item['kind'] == kind}


def workloads(rendered: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    return by_kind(rendered, 'Deployment') | by_kind(rendered, 'StatefulSet')


def template_text(rendered: list[dict[str, Any]]) -> str:
    return by_kind(rendered, 'ConfigMap')['factory-worker-job']['data']['worker-job.yaml']


def pods(rendered: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """Every pod template: the workloads' and the worker's Job template's."""
    found = {name: workload['spec']['template'] for name, workload in workloads(rendered).items()}
    found[WORKER] = yaml.safe_load(template_text(rendered))['spec']['template']
    return found


def only_container(pod: dict[str, Any]) -> dict[str, Any]:
    """Each pod has one container; the workers' has the result sidecar beside it, an init container (R4, D42), which
    test_no_container_but_the_operators_the_orchestrators_and_the_sidecar_mounts_a_token checks."""
    [container] = pod['spec']['containers']
    return container


def k8s_env(container: dict[str, Any]) -> dict[str, str]:
    """A container's variables, a `secretKeyRef` of key X read as `$(X)` (R10)."""
    env = {}
    for item in container.get('env', []):
        if 'valueFrom' in item:
            env[item['name']] = f'$({item["valueFrom"]["secretKeyRef"]["key"]})'
        else:
            env[item['name']] = str(item['value'])
    return env


def secret_refs(spec: dict[str, Any]) -> set[tuple[str, str]]:
    """The Secrets a pod references, with the key or how: by key (`optional: true` marked after it), all of it
    (envFrom), mounted."""
    refs = set()
    for container in spec['containers'] + spec.get('initContainers', []):
        for item in container.get('env', []):
            source = item.get('valueFrom', {})
            assert set(source) <= {'secretKeyRef', 'fieldRef'}, item['name']  # fieldRef: the sidecar's (R4)
            if 'secretKeyRef' in source:
                ref = source['secretKeyRef']
                assert set(ref) <= {'name', 'key', 'optional'}, item['name']
                assert ref.get('optional', True) is True, item['name']
                refs.add((ref['name'], f'{ref["key"]} {OPTIONAL}' if 'optional' in ref else ref['key']))
        for item in container.get('envFrom', []):
            assert set(item) == {'secretRef'}, item
            refs.add((item['secretRef']['name'], ALL))
    for volume in spec.get('volumes', []):
        if 'secret' in volume:
            refs.add((volume['secret']['secretName'], MOUNTED))
        for source in volume.get('projected', {}).get('sources', []):
            if 'secret' in source:
                refs.add((source['secret']['name'], MOUNTED))
    return refs


def under_conf(path: str) -> bool:
    """A mount at the conf directory or below it (D34)."""
    return path == CONF or path.startswith(f'{CONF}/')


def assert_resources(container: dict[str, Any]) -> None:
    """R6, D17."""
    assert {'cpu', 'memory'} <= set(container['resources']['requests']), container['name']
    assert 'memory' in container['resources']['limits'], container['name']


# --- A1: R2 ---


def token_mounts(found: Mapping[str, dict[str, Any]]) -> set[tuple[str, str]]:
    """(pod, container) of each container that mounts a ServiceAccount token: a volume with a `serviceAccountToken`
    source, or anything at the path where Kubernetes mounts one."""
    mounts = set()
    for name, pod in found.items():
        spec = pod['spec']
        tokens = {
            volume['name']
            for volume in spec.get('volumes', [])
            if any('serviceAccountToken' in source for source in volume.get('projected', {}).get('sources', []))
        }
        for container in spec['containers'] + spec.get('initContainers', []):
            for mount in container.get('volumeMounts', []):
                if mount['name'] in tokens or mount['mountPath'].startswith('/var/run/secrets/kubernetes.io'):
                    mounts.add((name, container['name']))
    return mounts


def test_no_container_but_the_operators_the_orchestrators_the_apis_and_the_sidecar_mounts_a_token(
    rendered: list[dict[str, Any]],
) -> None:
    """k8s A1: R2, D8; A12: D42: the operator's pod mounts its token; the workers' pod runs as factory-worker without
    one, and only its init container, the result sidecar, mounts the token's volume; A13: D43: the API's pod alone runs
    as factory-api, and mounts its token; from M9's cleanup the orchestrator's runs as factory-orchestrator without
    one (orchestrator D49); R4's grace period (D44), and R2's for every other pod."""
    found = pods(rendered)
    assert set(found) == {*WORKLOADS, WORKER}
    for name, pod in found.items():
        spec = pod['spec']
        assert spec['enableServiceLinks'] is False, name
        assert spec['securityContext'] == {'seccompProfile': {'type': 'RuntimeDefault'}}, name
        assert spec['terminationGracePeriodSeconds'] == (60 if name == WORKER else 10), name
        assert spec['automountServiceAccountToken'] is (name in TOKENS), name
        assert spec.get('serviceAccountName') == ACCOUNTS.get(name), name
        assert 'serviceAccount' not in spec, name
        assert [init['name'] for init in spec.get('initContainers', [])] == ([SIDECAR] if name == WORKER else []), name
    assert token_mounts(found) == {(WORKER, SIDECAR)}


IRSA = 'eks.amazonaws.com/role-arn'  # the annotation of EKS's IRSA (worker D41)
ROLE = {IRSA: 'arn:aws:iam::123456789012:role/factory'}


@pytest.mark.parametrize(
    ('account', 'annotations'),
    [
        ({'annotations': ROLE}, ROLE),
        ({}, None),
        ({'enabled': False, 'annotations': ROLE}, ROLE),
        ({'enabled': True, 'name': 'factory-s3', 'annotations': ROLE}, ROLE),
    ],
    ids=['irsa', 'pod-identity', 'a-stray-switch', 'a-stray-name'],
)
def test_the_apis_and_the_workers_service_accounts_carry_the_annotations_and_the_orchestrators_none(
    tmp_path: Path, account: dict[str, Any], annotations: dict[str, str] | None
) -> None:
    """k8s A12: D35, R2, D42; A13: D43: factory-api and factory-worker carry `serviceAccount.annotations` whenever it
    holds any, with R1's labels, factory-worker without a token of its own; factory-orchestrator none (orchestrator
    D44); no other ServiceAccount, D35's shared one, `serviceAccount.enabled` and `serviceAccount.name` gone; each pod's
    ServiceAccount and token as without the value."""
    rendered = helm_template(
        write_values(tmp_path, yaml.safe_load(CHART_VALUES.read_text()) | {'serviceAccount': account})
    )
    accounts = by_kind(rendered, 'ServiceAccount')
    assert set(accounts) == set(ACCOUNTS.values())
    for name, label in (('factory-worker', WORKER), ('factory-api', 'api')):
        metadata = accounts[name]['metadata']
        assert metadata.get('annotations') == annotations, name
        assert set(metadata) == {'name', 'namespace', 'labels', *(['annotations'] if annotations else [])}, name
        assert metadata['labels'] == {NAME: label, PART_OF: 'factory'}, name
    assert accounts['factory-worker']['automountServiceAccountToken'] is False
    assert set(accounts['factory-orchestrator']['metadata']) == {'name', 'namespace', 'labels'}
    found = pods(rendered)
    for pod_name, pod in found.items():
        spec = pod['spec']
        assert spec['automountServiceAccountToken'] is (pod_name in TOKENS), pod_name
        assert spec.get('serviceAccountName') == ACCOUNTS.get(pod_name), pod_name
    assert token_mounts(found) == {(WORKER, SIDECAR)}


def test_the_values_name_no_service_account_and_no_api_runs() -> None:
    """k8s A13: D43: no `serviceAccount.name`, and D35: no `serviceAccount.enabled`; D46: no `api.runs` from M9's
    cleanup; A14: D49: no `workspace.playbooks` or `workspace.playbooksChecksum`; A15: D50: no `rabbitmq`; and A16,
    D54: no `workspace`, and the chart's version."""
    values = yaml.safe_load((CHART / 'values.yaml').read_text())
    assert values['serviceAccount'] == {'annotations': {}}
    assert 'runs' not in values['api']
    assert 'workspace' not in values
    assert 'rabbitmq' not in values
    assert yaml.safe_load((CHART / 'Chart.yaml').read_text())['version'] == '0.15.0'


@pytest.mark.parametrize('enabled', [True, False])
def test_values_that_still_set_service_account_enabled_render_the_same(tmp_path: Path, enabled: bool) -> None:
    """k8s A12, D35: values that still set `serviceAccount.enabled`, on or off, render as without it: the chart has
    no values schema, and reads it nowhere."""
    values = yaml.safe_load(CHART_VALUES.read_text())
    without = helm_template(write_values(tmp_path, values | {'serviceAccount': {'annotations': ROLE}}))
    leftover = values | {'serviceAccount': {'enabled': enabled, 'annotations': ROLE}}
    assert helm_template(write_values(tmp_path, leftover)) == without


def test_values_that_still_set_the_playbooks_render_the_same(tmp_path: Path) -> None:
    """k8s A14, D49: a deployment's values that still set `workspace.playbooks` and `workspace.playbooksChecksum`
    render as without them: the chart has no values schema, and reads neither; `api` and `orchestrator` have no
    playbook volume, mount or `checksum/playbooks`."""
    values = yaml.safe_load(CHART_VALUES.read_text())
    leftover = values | {'workspace': {'playbooks': ['sample'], 'playbooksChecksum': 'leftover'}}
    without = helm_template(write_values(tmp_path, values))
    with_playbooks = helm_template(write_values(tmp_path, leftover))
    assert with_playbooks == without
    for name in ('api', 'orchestrator'):
        template = workloads(with_playbooks)[name]['spec']['template']
        volumes = template['spec'].get('volumes', [])
        assert not [v for v in volumes if v.get('configMap', {}).get('name', '').startswith('factory-playbook-')], name
        mounts = only_container(template).get('volumeMounts', [])
        assert not [m for m in mounts if m['mountPath'].startswith(f'{CONF}/playbooks')], name
        assert 'checksum/playbooks' not in template['metadata'].get('annotations', {}), name


def test_values_that_still_set_the_workspace_render_the_same(tmp_path: Path) -> None:
    """k8s A16, D54: a deployment's values that still set `workspace` (its repos, its catalog and its rules) render
    as without it: the chart has no values schema, and reads it nowhere."""
    values = yaml.safe_load(CHART_VALUES.read_text())
    workspace = {
        'repos': {'alpha': {'url': 'https://gitlab.com/example/alpha.git', 'mcp_servers': ['example']}},
        'mcpServers': {'example': {'type': 'http', 'url': 'https://mcp.example.com/mcp'}},
        'rules': '- **A rule.** The old workspace.md.\n',
    }
    without = helm_template(write_values(tmp_path, values))
    assert helm_template(write_values(tmp_path, values | {'workspace': workspace})) == without


def test_values_that_still_set_rabbitmq_render_the_same(tmp_path: Path) -> None:
    """k8s A15, D50: a deployment's values that still set `rabbitmq` (its node and its resources) render as without
    it: the chart has no values schema, and renders no object of RabbitMQ's."""
    values = yaml.safe_load(CHART_VALUES.read_text())
    rabbitmq = {
        'nodeSelector': DATA_NODE,
        'resources': {'requests': {'cpu': '100m', 'memory': '256Mi'}, 'limits': {'memory': '1Gi'}},
    }
    without = helm_template(write_values(tmp_path, values))
    with_rabbitmq = helm_template(write_values(tmp_path, values | {'rabbitmq': rabbitmq}))
    assert with_rabbitmq == without
    found = {(item['kind'], item['metadata']['name']) for item in with_rabbitmq}
    assert not found & {('StatefulSet', 'rabbitmq'), ('Service', 'rabbitmq'), ('Service', 'rabbitmq-pods')}


def test_values_that_still_set_api_runs_render_the_same(tmp_path: Path) -> None:
    """k8s A13, D46: a deployment's values that still set `api.runs` render the API as without it, with no
    FACTORY_API_RUNS: the chart has no values schema, and reads the value no more."""
    values = yaml.safe_load(CHART_VALUES.read_text())
    api = values.get('api', {}) | {'runs': True}
    without = workloads(helm_template(write_values(tmp_path, values)))['api']
    with_runs = workloads(helm_template(write_values(tmp_path, values | {'api': api})))['api']
    assert with_runs == without
    assert 'FACTORY_API_RUNS' not in k8s_env(only_container(with_runs['spec']['template']))


# --- A2: R3, R1, R6, R10 ---


def test_every_object_carries_r1s_labels(rendered: list[dict[str, Any]]) -> None:
    """k8s A2: R1's two labels on every object, its name label as R1 gives it (`OBJECTS`), each in `factory`; no Job
    (R4) and no Secret (R9) among them."""
    found = set()
    for item in rendered:
        metadata = item['metadata']
        key = (item['kind'], metadata['name'])
        assert key not in found, key
        found.add(key)
        assert metadata['labels'] == {NAME: OBJECTS.get(key), PART_OF: 'factory'}, key
        assert metadata['namespace'] == 'factory', key
        assert item['kind'] not in ('Job', 'Secret'), key


def test_pods_claims_and_selectors_carry_only_their_workloads_name(rendered: list[dict[str, Any]]) -> None:
    """k8s A2: R1's labels on every pod and claim; the selectors take only app.kubernetes.io/name."""
    for name, workload in workloads(rendered).items():
        assert workload['spec']['selector'] == {'matchLabels': {NAME: name}}
        assert workload['spec']['template']['metadata']['labels'] == {NAME: name, PART_OF: 'factory'}
        for claim in workload['spec'].get('volumeClaimTemplates', []):
            assert claim['metadata']['labels'] == {NAME: name, PART_OF: 'factory'}
    for name, service in by_kind(rendered, 'Service').items():
        assert service['spec']['selector'] == {NAME: service['metadata']['labels'][NAME]}, name


@pytest.mark.parametrize('name', WORKLOADS)
def test_each_workload_as_r3_says(rendered: list[dict[str, Any]], name: str) -> None:
    """k8s A2: R3, read from the rendered objects alone; D13, D18, D23, D24, D28, D29; R6; A10: R3's `operator` and the
    Service `orchestrator` (operator R3, D13; orchestrator R43)."""
    workload = workloads(rendered)[name]
    pod = workload['spec']['template']
    spec = pod['spec']
    container = only_container(pod)
    env = k8s_env(container)
    services = by_kind(rendered, 'Service')
    assert container['name'] == name
    assert workload['kind'] == KINDS[name]
    assert workload['spec']['replicas'] == 1

    # the entrypoint: the module of the workload's name, `tini --` first on the long-running ones (D18); Postgres and
    # the operator run their image's own command
    if name in RUNTIME:
        module = ['python3', '-m', f'shibui_runtime.factory.{name}']
        assert container['command'] == (TINI if name in SINGLETONS else []) + module
    else:
        assert 'command' not in container
    assert 'args' not in container

    # readiness: a port of the workload's own Service for api and linear (D24), the ready file for the orchestrator
    # (D29), `GET /ready` on 8080 for the operator (operator R3), the image's check for Postgres; no liveness or startup
    # probe
    assert 'livenessProbe' not in container
    assert 'startupProbe' not in container
    probe = container['readinessProbe']
    if name in READY_ON_PORT:
        assert 'exec' not in probe
        assert probe['tcpSocket']['port'] in [port['port'] for port in services[name]['spec']['ports']]
    elif name in READY_ON_FILE:
        assert str(READY_ON_FILE[name]) == '/tmp/ready'  # the file the process writes (orchestrator R42)
        assert probe == {'exec': {'command': ['test', '-f', '/tmp/ready']}}
    elif name == 'operator':
        assert probe == {'httpGet': {'path': '/ready', 'port': 8080}}  # k8s's default timing
    else:
        assert probe['exec']['command']

    # the claims, on the test values' node (D13), the orchestrator's .env.docker, the operator's template (R4), and no
    # other mount (D54); every volume mounted
    every = container.get('volumeMounts', [])
    mounts = {mount['mountPath']: mount for mount in every}
    volumes = {volume['name']: volume for volume in spec.get('volumes', [])}
    claims = {claim['metadata']['name']: claim for claim in workload['spec'].get('volumeClaimTemplates', [])}
    assert {mount['name'] for mount in every} == set(volumes) | set(claims)
    if name in CLAIMED:
        [mount] = mounts.values()
        assert mount['mountPath'] == CLAIMED[name]
        assert set(claims) == {mount['name']}
        assert claims[mount['name']]['spec'] == CLAIM
        assert spec['nodeSelector'] == DATA_NODE
        assert not volumes
    else:
        assert not claims
        assert 'nodeSelector' not in spec
    if name == 'orchestrator':
        [mount] = mounts.values()
        assert mount == {
            'name': mount['name'],
            'mountPath': env['FACTORY_ENV_FILE'],
            'subPath': '.env.docker',
            'readOnly': True,
        }
        assert volumes[mount['name']] == {'name': mount['name'], 'secret': {'secretName': 'factory-env-docker-file'}}
    if name == 'operator':
        [mount] = mounts.values()
        assert mount['readOnly'] is True
        assert volumes == {mount['name']: {'name': mount['name'], 'configMap': {'name': 'factory-worker-job'}}}
        [key] = by_kind(rendered, 'ConfigMap')['factory-worker-job']['data']
        assert posixpath.join(mount['mountPath'], key) == env['FACTORY_K8S_JOB_TEMPLATE']
    if name in ('api', 'linear'):
        assert not mounts

    # a ClusterIP Service of the name, each port named when there are more; the headless one of each StatefulSet; the
    # kinds (D23, D28)
    if name in SERVED:
        own = services[name]['spec']
        assert set(own) == {'selector', 'ports'}  # a ClusterIP Service
        assert own['ports']
        for port in own['ports']:
            assert port['targetPort'] == port['port']
            assert len(own['ports']) == 1 or port['name']
    else:
        assert name not in services
    if KINDS[name] == 'StatefulSet':
        assert services[f'{name}-pods']['spec'] == {'clusterIP': 'None', 'selector': {NAME: name}}
        assert workload['spec']['serviceName'] == f'{name}-pods'
        assert workload['spec'].get('podManagementPolicy') == ('Parallel' if name in SINGLETONS else None)
    else:
        if name == 'api':
            assert workload['spec']['strategy'] == {
                'type': 'RollingUpdate',
                'rollingUpdate': {'maxSurge': 1, 'maxUnavailable': 0},
            }
        else:  # Kubernetes' default: a rollout's second operator is a standby (operator D13)
            assert 'strategy' not in workload['spec']
        assert f'{name}-pods' not in services

    # the sync call's port, the orchestrator's one, behind its Service (orchestrator R43); the operator has none
    if name == 'orchestrator':
        assert container['ports'] == [{'containerPort': SYNC_PORT}]
        assert services[name]['spec']['ports'] == [{'port': SYNC_PORT, 'targetPort': SYNC_PORT}]
    if name == 'operator':
        assert 'ports' not in container

    # no pod sets its hostname or subdomain (R3); nothing published on a node (R8)
    assert 'hostname' not in spec
    assert 'subdomain' not in spec
    assert not spec.get('hostNetwork')
    assert all('hostPort' not in port for port in container.get('ports', []))

    assert_resources(container)  # R6


def test_the_workloads_are_r3s(rendered: list[dict[str, Any]]) -> None:
    """k8s A2: R3's workloads and no other, no third-party queue UI among them (D19); the worker is R4's template."""
    assert set(workloads(rendered)) == set(WORKLOADS)


def test_the_variables_a_requirement_names(rendered: list[dict[str, Any]]) -> None:
    """k8s A2: the variables a requirement makes load-bearing, by name (k8s D35, R10, orchestrator R23, linear R45);
    the other variables' values go unchecked. A12: R10's `orchestrator`, without S3 or AWS (orchestrator D44); A13:
    without the broker (orchestrator D49); A15: no pod gets a broker variable, the workers included (R10, D50)."""
    env = {name: k8s_env(only_container(pod)) for name, pod in pods(rendered).items()}
    assert set(env['orchestrator']) == {  # orchestrator R23, R10's table: these and no other
        'FACTORY_POSTGRES_PASSWORD',
        'FACTORY_OPERATOR_TOKEN',
        'DATABASE_URL',
        'FACTORY_ENV_FILE',
        'FACTORY_LINEAR_KEYS',
    }
    for name, variables in env.items():
        for variable in BROKER_VARIABLES:
            assert variable not in variables, (name, variable)
        assert not any('amqp' in value or 'rabbitmq' in value for value in variables.values()), name
    assert env['api']['AWS_REGION'] == 'eu-central-1'  # inputs R2
    # A13: D46, api R1: no FACTORY_API_RUNS
    assert 'FACTORY_API_RUNS' not in env['api']


def test_the_operators_environment(rendered: list[dict[str, Any]]) -> None:
    """k8s A10: operator R1's variables and no other, R20's absences, D12's image for the workers; k8s D12: the sync
    call at the Service orchestrator's port (the token's Secret: test_each_pod_gets_r10s_secrets_and_no_other)."""
    container = only_container(workloads(rendered)['operator']['spec']['template'])
    assert 'envFrom' not in container
    env = k8s_env(container)
    assert set(env) == {
        'FACTORY_OPERATOR_TOKEN',
        'FACTORY_WORKER_IMAGE',
        'FACTORY_K8S_JOB_TEMPLATE',
        'FACTORY_ORCHESTRATOR_URL',
        'FACTORY_OPERATOR_MAX_RUNNING',
    }
    assert env['FACTORY_WORKER_IMAGE'] == DEPLOYED  # operator D12: the workers run the runtime image
    assert env['FACTORY_ORCHESTRATOR_URL'] == f'http://orchestrator:{SYNC_PORT}'
    assert env['FACTORY_OPERATOR_MAX_RUNNING'] == '4'  # D35's default
    assert 'FACTORY_OPERATOR_DEADLINE_S' not in env  # the operator's default
    for variable in ('AMQP_URL', 'DATABASE_URL', 'FACTORY_S3_BUCKET'):  # operator R20
        assert variable not in env, variable
    assert not [variable for variable in env if variable.startswith('AWS_')]
    [port] = by_kind(rendered, 'Service')['orchestrator']['spec']['ports']
    assert port['port'] == SYNC_PORT


def test_every_reference_names_a_variable_above_it(rendered: list[dict[str, Any]]) -> None:
    """k8s A2's last sentence: R10. The keys an envFrom brings aren't known offline, so a reference has to name an
    `env` entry above it."""
    for name, pod in pods(rendered).items():
        for container in pod['spec']['containers'] + pod['spec'].get('initContainers', []):
            defined: set[str] = set()
            for item in container.get('env', []):
                value = str(item.get('value', ''))
                assert value.count('$(') == len(REF.findall(value)), (name, item['name'])
                for variable in REF.findall(value):
                    assert variable in defined, (name, item['name'], variable)
                defined.add(item['name'])
    # a playbook's text is no k8s value and never expanded: software-change's report.md writes `${{ … }}` (D51)
    assert '${' not in yaml.safe_dump_all([item for item in rendered if item['kind'] != 'Playbook'])


# --- A3: R4 ---


def test_the_worker_job_template(rendered: list[dict[str, Any]]) -> None:
    """k8s A3: R4; worker R24, R25, D25, D40; operator R5's terminated message; A12: R4's FACTORY_RESULT_DIR and mount
    of `result`."""
    configmap = by_kind(rendered, 'ConfigMap')['factory-worker-job']
    assert list(configmap['data']) == ['worker-job.yaml']
    text = template_text(rendered)
    job = yaml.safe_load(text)
    assert (job['apiVersion'], job['kind']) == ('batch/v1', 'Job')
    assert job['metadata'] == {'labels': {NAME: WORKER, PART_OF: 'factory'}}  # the operator names it (operator R9)
    assert job['spec']['template']['metadata'] == {'labels': {NAME: WORKER, PART_OF: 'factory'}}
    assert job['spec']['backoffLimit'] == 0
    assert job['spec']['ttlSecondsAfterFinished'] == 3600  # k8s deletes a finished Job after an hour (operator D8)
    assert 'activeDeadlineSeconds' not in job['spec']  # the operator's (operator R9, D9)
    spec = job['spec']['template']['spec']
    assert spec['restartPolicy'] == 'Never'
    assert spec['topologySpreadConstraints'] == [
        {
            'maxSkew': 1,
            'topologyKey': 'kubernetes.io/hostname',
            'whenUnsatisfiable': 'ScheduleAnyway',
            'labelSelector': {'matchLabels': {NAME: WORKER}},
        }
    ]
    container = only_container(job['spec']['template'])
    assert container['name'] == WORKER
    assert 'image' not in container  # the operator's setting (operator R9, D12)
    assert container['command'] == [*TINI, 'python3', '-m', 'shibui_runtime.factory.worker']
    assert container['terminationMessagePolicy'] == 'FallbackToLogsOnError'
    assert container['envFrom'] == [{'secretRef': {'name': 'factory-env-docker'}}]
    assert list(k8s_env(container).items()) == list(WORKER_ENV.items())
    for name, pod in pods(rendered).items():
        if name != WORKER:
            assert not set(GIT_IDENTITY) & set(k8s_env(only_container(pod))), name
    assert 'DATABASE_URL' not in text
    assert 'secretKeyRef' not in text
    assert 'factory-env-linear' not in text
    assert not re.search(r'name: factory-env$', text, re.MULTILINE)
    assert container['securityContext'] == {'capabilities': {'drop': ['NET_RAW']}}
    assert_resources(container)  # R6
    # its only mount, from M8b, is the directory it shares with its sidecar (test_the_workers_result_sidecar; D54);
    # every volume is mounted
    assert container['volumeMounts'] == [{'name': 'result', 'mountPath': RESULT_DIR}]
    mounted = {mount['name'] for each in spec['containers'] + spec['initContainers'] for mount in each['volumeMounts']}
    assert {volume['name'] for volume in spec['volumes']} == mounted


def test_the_workers_result_sidecar(rendered: list[dict[str, Any]]) -> None:
    """k8s A12: R4, R6 and D42; worker R39, R40, D49: the sidecar as R4 has it, with no image (operator R9); the
    `emptyDir` `result` in it and in the worker's container, with FACTORY_RESULT_DIR in both; the volume `token` in it
    alone, at the path where the sidecar reads it."""
    spec = pods(rendered)[WORKER]['spec']
    [sidecar] = spec['initContainers']
    assert sidecar == {
        'name': SIDECAR,
        'restartPolicy': 'Always',
        'imagePullPolicy': 'IfNotPresent',  # R5
        'command': [*TINI, 'python3', '-m', 'shibui_runtime.factory.sidecar'],
        'env': [
            {'name': 'FACTORY_RESULT_DIR', 'value': RESULT_DIR},
            {
                'name': 'FACTORY_RESULT_NAME',
                'valueFrom': {'fieldRef': {'fieldPath': "metadata.labels['shibui-runtime.crichter.io/factoryjob']"}},
            },
        ],
        'securityContext': {
            'runAsUser': 1001,
            'runAsGroup': 1001,
            'runAsNonRoot': True,
            'allowPrivilegeEscalation': False,
            'readOnlyRootFilesystem': True,
            'capabilities': {'drop': ['ALL']},
        },
        'resources': {'requests': {'cpu': '10m', 'memory': '32Mi'}, 'limits': {'cpu': '200m', 'memory': '128Mi'}},
        'volumeMounts': [
            {'name': 'result', 'mountPath': RESULT_DIR},
            {'name': 'token', 'mountPath': ACCOUNT_DIR, 'readOnly': True},
        ],
    }
    assert str(sidecar_main.ACCOUNT_DIR) == ACCOUNT_DIR
    container = only_container(pods(rendered)[WORKER])
    assert k8s_env(container)['FACTORY_RESULT_DIR'] == RESULT_DIR
    assert {'name': 'result', 'mountPath': RESULT_DIR} in container['volumeMounts']
    volumes = {volume['name']: volume for volume in spec['volumes']}
    assert volumes['result'] == {'name': 'result', 'emptyDir': {}}
    assert volumes['token'] == {
        'name': 'token',
        'projected': {
            'sources': [
                {'serviceAccountToken': {'path': 'token', 'expirationSeconds': 3600}},
                {'configMap': {'name': 'kube-root-ca.crt', 'items': [{'key': 'ca.crt', 'path': 'ca.crt'}]}},
                {'downwardAPI': {'items': [{'path': 'namespace', 'fieldRef': {'fieldPath': 'metadata.namespace'}}]}},
            ]
        },
    }


# --- A11: R4's probes, D41 ---

LIVENESS = (  # R4, D41: the alive file 300 seconds old writes the marker (operator D21); a missing one is fresh
    '[ $(( $(date +%s) - $(stat -c %Y /tmp/factory-alive 2>/dev/null || date +%s) )) -lt 300 ] '
    '|| { printf %s \'{"reason":"Hung"}\' > /dev/termination-log; exit 1; }'
)


def test_the_workers_probes(rendered: list[dict[str, Any]]) -> None:
    """k8s A11: R4's probes and D41, on the paths the worker writes (worker R36 to R38)."""
    container = only_container(pods(rendered)[WORKER])
    assert container['livenessProbe'] == {
        'exec': {'command': ['sh', '-c', LIVENESS]},
        'initialDelaySeconds': 30,
        'periodSeconds': 30,
        'timeoutSeconds': 10,
        'failureThreshold': 1,
    }
    assert container['readinessProbe'] == {
        'exec': {'command': ['test', '-e', '/tmp/factory-ready']},
        'periodSeconds': 5,
        'timeoutSeconds': 5,
    }
    assert 'startupProbe' not in container
    assert (str(worker_job.ALIVE_FILE), str(worker_job.READY_FILE), str(worker_job.TERMINATION_LOG)) == (
        '/tmp/factory-alive',
        '/tmp/factory-ready',
        '/dev/termination-log',
    )


@pytest.mark.parametrize(('age', 'healthy'), [(None, True), (0, True), (300, False)], ids=['missing', 'fresh', 'old'])
def test_the_liveness_probe_as_a_shell_command(
    rendered: list[dict[str, Any]], tmp_path: Path, age: int | None, healthy: bool
) -> None:
    """k8s A11, R4, D41 (operator D21): the rendered command run by `sh`, its files in `tmp_path`."""
    alive, termination = tmp_path / 'factory-alive', tmp_path / 'termination-log'
    command = only_container(pods(rendered)[WORKER])['livenessProbe']['exec']['command'][2]
    command = command.replace('/tmp/factory-alive', str(alive)).replace('/dev/termination-log', str(termination))
    if age is not None:
        alive.touch()
        then = alive.stat().st_mtime - age
        os.utime(alive, (then, then))
    done = subprocess.run(['sh', '-c', command], check=False)  # noqa: S603, S607 (the chart's command, sh from PATH)
    assert done.returncode == (0 if healthy else 1)
    marker = termination.read_text() if termination.exists() else None
    assert marker == (None if healthy else '{"reason":"Hung"}')


# --- A16: D54, D34 ---


def test_no_pod_mounts_a_workspaces_file(rendered: list[dict[str, Any]]) -> None:
    """k8s A16: D54, D34; A14: D49: no ConfigMap `factory-conf`, and no volume of it or mount under the conf directory
    in api, orchestrator, linear or the workers' Job template."""
    assert 'factory-conf' not in by_kind(rendered, 'ConfigMap')
    found = pods(rendered)
    assert {'api', 'orchestrator', 'linear', WORKER} <= set(found)
    for name, pod in found.items():
        volumes = pod['spec'].get('volumes', [])
        assert not [v for v in volumes if v.get('configMap', {}).get('name') == 'factory-conf'], name
        spec = pod['spec']
        for container in spec['containers'] + spec.get('initContainers', []):
            mounts = [m['mountPath'] for m in container.get('volumeMounts', []) if under_conf(m['mountPath'])]
            assert not mounts, (name, container['name'])


# --- A4: R5 ---


def test_the_image_has_tini() -> None:
    """D18: `tini`, the first process on k8s, installed with the other apt packages."""
    dockerfile = (ROOT / 'Dockerfile').read_text()
    install = dockerfile[dockerfile.index('apt-get install -y --no-install-recommends \\') :]
    packages = install[: install.index('apt-get clean')].split()
    assert 'tini' in packages


def test_every_runtime_container_runs_the_deployed_tag(rendered: list[dict[str, Any]]) -> None:
    """k8s A4: R5, D9; A9: D35: the three runtime workloads and the worker on the runtime image, Postgres on its own;
    the runtime image nowhere but as the three runtime workloads' image and the operator's workers' image (operator
    D12); A10: the operator on its own image, by default the published one at the runtime image's tag."""
    assert yaml.safe_dump_all(rendered).count(DEPLOYED) == len(RUNTIME) + 1
    found = pods(rendered)
    assert set(found) == {*RUNTIME, *IMAGES, 'operator', WORKER}
    for name, pod in found.items():
        container = only_container(pod)
        if name in IMAGES:
            assert container['image'] == IMAGES[name], name
            assert 'imagePullPolicy' not in container, name
        elif name == 'operator':
            assert container['image'] == f'{PUBLISHED_OPERATOR_IMAGE}:unset'
            assert container['imagePullPolicy'] == 'IfNotPresent'
        else:
            assert container.get('image') == (None if name == WORKER else DEPLOYED), name
            assert container['imagePullPolicy'] == 'IfNotPresent', name


def test_a_published_chart_runs_its_own_image(tmp_path: Path) -> None:
    """k8s A4: R5, D37; A9: D35: the chart packaged as the workflow publishes it, with an appVersion, and rendered
    without image values runs the published image at that tag, and the operator the published operator image at that
    tag (A10); a tag of digits alone stays a string."""
    done = helm('package', str(CHART), '--app-version', '01234567', '-d', str(tmp_path))
    assert done.returncode == 0, done.stderr
    [packaged] = tmp_path.glob('*.tgz')
    rendered = helm_template(write_values(tmp_path, without('image') | LINEAR_ON), chart=packaged)
    published = 'ghcr.io/christianrichter/shibui-runtime:01234567'
    assert yaml.safe_dump_all(rendered).count(published) == len(RUNTIME) + 1  # and the operator's workers' image
    found = pods(rendered)
    for name in RUNTIME:
        assert only_container(found[name])['image'] == published, name
    assert only_container(found['operator'])['image'] == f'{PUBLISHED_OPERATOR_IMAGE}:01234567'


def test_the_operators_image_is_its_values(tmp_path: Path) -> None:
    """k8s A10: R5, D35: `operator.image.repository` and `operator.image.tag`, each set, over the defaults."""
    image = {'repository': 'registry.example.com/example-org/operator', 'tag': '0123abcd'}
    rendered = helm_template(write_values(tmp_path, MINIMAL | {'operator': {'image': image}}))
    container = only_container(workloads(rendered)['operator']['spec']['template'])
    assert container['image'] == 'registry.example.com/example-org/operator:0123abcd'
    assert k8s_env(container)['FACTORY_WORKER_IMAGE'] == DEPLOYED  # the runtime image's tag, not the operator's


WORKFLOW = ROOT / '.github' / 'workflows' / 'ci.yml'
# D37: the only run that pushes the image, publishes the chart and triggers the deploy
MASTER = (
    "github.event_name == 'push' && github.ref == 'refs/heads/master'"
    " && github.repository == 'christianrichter/shibui-runtime'"
)
TRIGGER_SECRETS = ('DEPLOY_TRIGGER_URL', 'DEPLOY_TRIGGER_TOKEN')  # D37: the workflow's only secrets
LOGIN = {'GHCR_USER': '${{ github.actor }}', 'GHCR_TOKEN': '${{ github.token }}'}  # the workflow's own token
TEMURIN_RELEASES = 'https://github.com/adoptium/temurin25-binaries/releases/download/'  # the JDK's (worker D44)


def test_ci_pushes_and_deploys_only_master() -> None:
    """k8s A4: R5's CI, D9, D37 (its M7 bullet: the operator's image), D56's step; store I2's `test` job; k8s A10:
    D37's job `operator`."""
    text = WORKFLOW.read_text()
    ci = yaml.safe_load(text)
    dockerfile = (ROOT / 'Dockerfile').read_text()
    jobs = ci['jobs']
    assert ci[True] == {'push': {'branches': ['master']}, 'pull_request': None}  # PyYAML reads the key `on` as True
    assert set(jobs) == {'test', 'operator', 'build', 'deploy'}

    # the token read-only, but for the job that pushes
    assert ci['permissions'] == {'contents': 'read'}
    assert {name for name, job in jobs.items() if 'permissions' in job} == {'build'}
    assert jobs['build']['permissions'] == {'contents': 'read', 'packages': 'write'}

    # helm, uv and the JDK at the Dockerfile's versions, each checked against its SHA-256
    env = {name: str(value) for name, value in ci['env'].items()}
    assert f'ARG HELM_VERSION={env["HELM_VERSION"]}\n' in dockerfile
    assert f'ARG HELM_SHA256={env["HELM_SHA256"]}\n' in dockerfile
    assert f'COPY --from=ghcr.io/astral-sh/uv:{env["UV_VERSION"]} ' in dockerfile
    assert re.fullmatch(r'[0-9a-f]{64}', env['UV_SHA256'])
    assert f'ARG JDK_VERSION={env["JDK_VERSION"]}\n' in dockerfile
    assert f'ARG JDK_SHA256={env["JDK_SHA256"]}\n' in dockerfile

    def script(job: str) -> str:
        return '\n'.join(step.get('run', '') for step in jobs[job]['steps'])

    for job in ('test', 'build'):
        assert 'https://get.helm.sh/helm-v${HELM_VERSION}-linux-amd64.tar.gz' in script(job), job
        assert 'echo "${HELM_SHA256}  $RUNNER_TEMP/helm.tar.gz" | sha256sum -c -' in script(job), job
    assert 'echo "${UV_SHA256}  $RUNNER_TEMP/uv.tar.gz" | sha256sum -c -' in script('test')

    # `test`: make check on every run, with Postgres (store I2)
    test = jobs['test']
    assert test['runs-on'] == 'ubuntu-24.04'
    assert not {'if', 'needs'} & set(test)
    assert not [step for step in test['steps'] if 'if' in step]
    [postgres] = test['services'].values()
    assert postgres['image'] == 'postgres:16'
    assert postgres['env'] == {'POSTGRES_USER': 'factory', 'POSTGRES_PASSWORD': 'ci-only', 'POSTGRES_DB': 'factory'}
    assert postgres['ports'] == ['5432:5432']
    assert '--health-cmd "pg_isready' in postgres['options']
    assert test['env'] == {'FACTORY_TEST_DATABASE_URL': 'postgresql://factory:ci-only@localhost:5432/factory_test'}
    assert test['steps'][-1] == {'run': 'make check'}

    # `operator`: make operator-check on every run, beside `test`, with Temurin's JDK as the Dockerfile installs it
    operator = jobs['operator']
    assert operator['runs-on'] == 'ubuntu-24.04'
    assert not {'if', 'needs'} & set(operator)
    operator_checkout, install_jdk, operator_check = operator['steps']
    assert install_jdk['name'] == 'Install the JDK'
    assert set(install_jdk) == {'name', 'run'}
    jdk_steps = (
        f'"{TEMURIN_RELEASES}jdk-${{JDK_VERSION%+*}}%2B${{JDK_VERSION#*+}}/'
        'OpenJDK25U-jdk_x64_linux_hotspot_${JDK_VERSION%+*}_${JDK_VERSION#*+}.tar.gz"',
        'echo "${JDK_SHA256}  $RUNNER_TEMP/jdk.tar.gz" | sha256sum -c -',
        'mkdir -p "$RUNNER_TEMP/jdk"',
        'tar xzf "$RUNNER_TEMP/jdk.tar.gz" -C "$RUNNER_TEMP/jdk" --strip-components=1',
        'echo "JAVA_HOME=$RUNNER_TEMP/jdk" >> "$GITHUB_ENV"',
        'echo "$RUNNER_TEMP/jdk/bin" >> "$GITHUB_PATH"',
        # the step fails unless java -version names that Temurin: the exit is the check's own `||` branch
        '"$RUNNER_TEMP/jdk/bin/java" -version 2>&1 | grep -qF "Temurin-${JDK_VERSION} " || \\\n'
        '  { echo "java -version is not Temurin-${JDK_VERSION}: '
        '$("$RUNNER_TEMP/jdk/bin/java" -version 2>&1)" >&2; exit 1; }',
    )
    positions = [install_jdk['run'].index(step) for step in jdk_steps]
    assert positions == sorted(positions)
    assert operator_check == {'run': 'make operator-check'}

    # `build`: the two images on every run, then on a master push alone the runtime image pushed, then the operator's,
    # and the chart published, in order
    build = jobs['build']
    assert build['needs'] == ['test', 'operator']
    assert 'if' not in build
    checkout, made, operator_made, push, helm_install, publish = build['steps']
    assert set(made) == {'name', 'run'}
    assert made['name'] == 'Build the image'
    assert 'network' not in made['run']  # without network=host
    # what it passes `make build` (D56): test_the_image_build_reads_the_previous_master_commits_cache
    assert operator_made == {'name': "Build the operator's image", 'run': 'make operator-build'}
    for step in (push, helm_install, publish):
        assert step['if'] == MASTER, step['name']
    # the push step's order, tries and pauses: test_each_image_push_is_tried_up_to_three_times
    assert 'sha256sum -c -' in helm_install['run']
    for step, login in ((push, 'docker login ghcr.io'), (publish, 'helm registry login ghcr.io')):
        assert f'printf \'%s\' "$GHCR_TOKEN" | {login} --username "$GHCR_USER" --password-stdin' in step['run']
        assert step['env'] == LOGIN
    # what the publish step does with each answer of the registry: test_the_chart_is_published_once_per_version

    # `deploy`: last, on a master push alone, skipped without either secret
    deploy = jobs['deploy']
    assert deploy['needs'] == 'build'
    assert deploy['if'] == MASTER
    assert deploy['env'] == {name: f'${{{{ secrets.{name} }}}}' for name in TRIGGER_SECRETS}
    [trigger] = deploy['steps']
    assert trigger['if'] == ' && '.join(f"env.{name} != ''" for name in TRIGGER_SECRETS)
    command = trigger['run'].split()
    assert command[:2] == ['curl', '--fail']
    assert {'"token=$DEPLOY_TRIGGER_TOKEN"', 'ref=master'} <= set(command)
    assert command[-1] == '"$DEPLOY_TRIGGER_URL"'

    # no expression, secret or action but these
    expressions = {'github.actor', 'github.token', *(f'secrets.{name}' for name in TRIGGER_SECRETS)}
    assert set(re.findall(r'\$\{\{\s*(.*?)\s*\}\}', text)) == expressions
    assert set(re.findall(r'\bsecrets\.(\w+)', text)) == set(TRIGGER_SECRETS)
    assert not [job for job in jobs.values() if 'uses' in job]
    uses = [step for job in jobs.values() for step in job['steps'] if 'uses' in step]
    assert uses == [jobs['test']['steps'][0], operator_checkout, checkout]
    for step in uses:
        assert set(step) == {'uses'}  # the default shallow clone (R5's 8 hex digits)
        assert re.fullmatch(r'actions/checkout@[0-9a-f]{40}', step['uses'])
    assert len(re.findall(r'^\s+- uses: actions/checkout@[0-9a-f]{40} # v\d+\.\d+\.\d+$', text, re.MULTILINE)) == 3

    # no K8S_CONFIG, and no host or registry but helm's, uv's and Temurin's releases and the published packages'
    assert 'K8S_CONFIG' not in text
    for url in re.findall(r'https://\S+', text):
        assert url.startswith(('https://get.helm.sh/', UV_RELEASES, TEMURIN_RELEASES)), url
    for path in re.findall(r'ghcr\.io/\S*', text):
        assert path.startswith('ghcr.io/christianrichter/'), path


DOCS_WORKFLOW = ROOT / '.github' / 'workflows' / 'docs.yml'
PAGES_ACTIONS = ('actions/upload-pages-artifact', 'actions/deploy-pages')  # D38: GitHub's own, after ci.yml's checkout
UV_RELEASES = 'https://github.com/astral-sh/uv/releases/download/'


def test_the_docs_site_is_built_and_published_only_from_master() -> None:
    """k8s A4: D38."""
    text = DOCS_WORKFLOW.read_text()
    docs = yaml.safe_load(text)
    ci_text = WORKFLOW.read_text()
    ci = yaml.safe_load(ci_text)
    jobs = docs['jobs']
    assert docs[True] == {'push': {'branches': ['master']}}  # PyYAML reads the key `on` as True
    assert set(jobs) == {'build', 'publish'}
    assert {job['runs-on'] for job in jobs.values()} == {'ubuntu-24.04'}

    # the token read-only, but for the job that publishes; one publish at a time, a started one never cancelled
    assert docs['permissions'] == {'contents': 'read'}
    assert {name for name, job in jobs.items() if 'permissions' in job} == {'publish'}
    assert jobs['publish']['permissions'] == {'pages': 'write', 'id-token': 'write'}
    assert docs['concurrency'] == {'group': 'pages', 'cancel-in-progress': False}
    assert not [name for name, job in jobs.items() if 'concurrency' in job]

    # `build`: ci.yml's checkout and uv, at ci.yml's version and checksum, then make docs, and site/ uploaded
    assert docs['env'] == {name: ci['env'][name] for name in ('UV_VERSION', 'UV_SHA256')}
    assert not [name for name, job in jobs.items() if 'env' in job]  # no job sets its own; every step is pinned below
    build = jobs['build']
    assert not {'if', 'needs'} & set(build)
    checkout, install, made, upload = build['steps']
    ci_steps = ci['jobs']['test']['steps']
    assert checkout == ci_steps[0]  # the default shallow clone
    assert install == next(step for step in ci_steps if step.get('name') == 'Install uv')
    assert f'"{UV_RELEASES}${{UV_VERSION}}/uv-x86_64-unknown-linux-gnu.tar.gz"' in install['run']
    assert 'echo "${UV_SHA256}  $RUNNER_TEMP/uv.tar.gz" | sha256sum -c -' in install['run']
    assert made == {'run': 'make docs'}
    assert set(upload) == {'uses', 'with'}
    assert upload['with'] == {'path': 'site/'}

    # `publish`: after `build`, in the environment github-pages, only in runtime's own repository
    publish = jobs['publish']
    assert publish['needs'] == 'build'
    assert publish['if'] == "github.repository == 'christianrichter/shibui-runtime'"
    assert publish['environment'] == 'github-pages'
    [deploy] = publish['steps']
    assert set(deploy) == {'uses'}

    # the only actions: ci.yml's checkout and the two Pages actions, each pinned by its commit SHA with its version
    pinned = re.findall(r'^\s+- uses: ((\S+)@[0-9a-f]{40}) # v\d+\.\d+\.\d+$', text, re.MULTILINE)
    assert [action for _, action in pinned] == ['actions/checkout', *PAGES_ACTIONS]
    assert [step['uses'] for step in (checkout, upload, deploy)] == [uses for uses, _ in pinned]
    [checkout_line] = [line for line in text.splitlines() if line.lstrip().startswith('- uses: actions/checkout@')]
    assert f'{checkout_line}\n' in ci_text  # its SHA and its version comment
    assert text.count('uses:') == len(pinned)
    assert not [job for job in jobs.values() if 'uses' in job]

    # no expression, so no secret; no URL but uv's release
    assert '${{' not in text
    assert 'secrets.' not in text
    for url in re.findall(r'https://\S+', text):
        assert url.startswith(UV_RELEASES), url


def test_the_docs_site_is_at_its_address() -> None:
    """k8s A4: D38's address."""
    project = tomllib.loads((ROOT / 'zensical.toml').read_text())['project']
    assert project['site_url'] == 'https://shibui-runtime.crichter.io/'


CLEANUP_WORKFLOW = ROOT / '.github' / 'workflows' / 'cleanup.yml'
RUNTIME_ONLY = "github.repository == 'christianrichter/shibui-runtime'"  # D55: a fork's run skips the job
CLEANUP_STEP = 'Delete the versions no one needs'
# D55: the chart's repository in the registry, and its anonymous pull token's endpoint
CHART_REGISTRY = 'https://ghcr.io/v2/christianrichter/charts/shibui-runtime'
PULL_TOKEN_URL = 'https://ghcr.io/token?scope=repository:christianrichter/charts/shibui-runtime:pull&service=ghcr.io'  # noqa: S105 (a URL)


def test_the_cleanup_runs_weekly_and_by_hand_only_in_runtimes_repository() -> None:
    """k8s A4: D55."""
    text = CLEANUP_WORKFLOW.read_text()
    cleanup = yaml.safe_load(text)
    assert set(cleanup) == {'name', True, 'permissions', 'defaults', 'jobs'}  # no env, no concurrency
    # PyYAML reads the key `on` as True
    assert set(cleanup[True]) == {'schedule', 'workflow_dispatch'}
    assert cleanup[True]['schedule'] == [{'cron': '0 4 * * 1'}]
    assert set(cleanup[True]['workflow_dispatch']) == {'inputs'}
    [(name, dry_run)] = cleanup[True]['workflow_dispatch']['inputs'].items()
    assert name == 'dry_run'
    assert set(dry_run) <= {'description', 'type', 'default'}
    assert (dry_run['type'], dry_run['default']) == ('boolean', True)
    assert cleanup['defaults'] == {'run': {'shell': 'bash'}}  # GitHub's bash -eo pipefail

    # the token read-only, but for the one job, which lists and deletes
    assert cleanup['permissions'] == {'contents': 'read'}
    [(job_name, job)] = cleanup['jobs'].items()
    assert job_name == 'cleanup'
    assert set(job) == {'if', 'runs-on', 'timeout-minutes', 'permissions', 'steps'}
    assert job['if'] == RUNTIME_ONLY
    assert job['runs-on'] == 'ubuntu-24.04'
    assert job['timeout-minutes'] == 10
    assert job['permissions'] == {'packages': 'write'}

    # one step, which installs nothing, its expressions all in its env
    [step] = job['steps']
    assert set(step) == {'name', 'env', 'run'}
    assert step['name'] == CLEANUP_STEP
    assert step['env'] == {
        'GH_TOKEN': '${{ github.token }}',
        'EVENT_NAME': '${{ github.event_name }}',
        'DRY_RUN': '${{ inputs.dry_run }}',
    }
    assert '${{' not in step['run']

    # no action, no expression but those, so no secret; no URL but the chart's in the registry and its token's
    assert 'uses:' not in text
    assert set(re.findall(r'\$\{\{\s*(.*?)\s*\}\}', text)) == {'github.token', 'github.event_name', 'inputs.dry_run'}
    assert 'secrets.' not in text
    for url in re.findall(r'https://[^\s\'"]+', text):
        assert url in (CHART_REGISTRY, PULL_TOKEN_URL), url


PUBLISHED_IMAGE = 'ghcr.io/christianrichter/shibui-runtime'  # D37
PUBLISHED_OPERATOR_IMAGE = 'ghcr.io/christianrichter/shibui-runtime-operator'  # operator R21


def child_env(tmp_path: Path, **extra: str) -> dict[str, str]:
    """A child process's environment: PATH, a HOME of its own and `extra`; nothing of an outer make, whose MAKEFLAGS
    would pass its command line's variables on."""
    return {'PATH': os.environ['PATH'], 'HOME': str(tmp_path), **extra}


@pytest.fixture
def make_repo(tmp_path: Path) -> tuple[Path, str]:
    """A git repo with the Makefile and the chart, at one commit, and that commit's first 8 hex digits (R5)."""
    repo = tmp_path / 'repo'
    repo.mkdir()
    shutil.copy(ROOT / 'Makefile', repo / 'Makefile')
    shutil.copytree(CHART, repo / 'charts' / 'factory')
    git(repo, 'init', '-q')
    return repo, commit(repo, 'README')[:8]


def make(repo: Path, env: dict[str, str], *args: str) -> str:
    done = subprocess.run(  # noqa: S603 (the args are the test's)
        ['make', *args],  # noqa: S607 (from PATH)
        cwd=repo,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    return done.stdout


def test_the_makefile_pushes_the_published_image_at_the_commits_tag(
    make_repo: tuple[Path, str], tmp_path: Path
) -> None:
    """k8s A4: R5, D37: `make commit-hash` prints the commit's tag; `make build` tags `<scope>/<name>:<tag>`, which
    `make upload` pushes as `<registry>/<scope>/<name>:<tag>`, by default the chart's default image; a command line
    sets each name. Operator R21: `make operator-build` and `make operator-upload` do the same for the operator's
    image, built from operator/Dockerfile, under the same tag, registry and scope. D56: `make build` without
    `cache_from` and `inline_cache` runs the command it ran before them, and each adds exactly its option."""
    repo, tag = make_repo
    env = child_env(tmp_path)
    assert yaml.safe_load((CHART / 'values.yaml').read_text())['image']['repository'] == PUBLISHED_IMAGE
    assert make(repo, env, '-s', 'commit-hash') == f'{tag}\n'
    printed = make(repo, env, '-n', 'build')
    assert printed == (
        f'docker build \\\n \\\n-f Dockerfile \\\n-t shibui-runtime \\\n-t christianrichter/shibui-runtime:{tag} .\n'
    )
    build = printed.replace('\\\n', ' ').split()
    assert [build[i + 1] for i, word in enumerate(build) if word == '-t'] == [
        'shibui-runtime',
        f'christianrichter/shibui-runtime:{tag}',
    ]
    options = {
        f'cache_from={PUBLISHED_IMAGE}:01234567': [f'--cache-from={PUBLISHED_IMAGE}:01234567'],
        'inline_cache=1': ['--build-arg', 'BUILDKIT_INLINE_CACHE=1'],
        'network=host': ['--network=host'],
    }
    for variable, added in options.items():
        assert make(repo, env, '-n', 'build', variable).replace('\\\n', ' ').split() == [*build[:2], *added, *build[2:]]
    assert make(repo, env, '-n', 'upload').splitlines() == [
        f'docker tag christianrichter/shibui-runtime:{tag} {PUBLISHED_IMAGE}:{tag}',
        f'docker push {PUBLISHED_IMAGE}:{tag}',
    ]
    names = ('registry=registry.example.com', 'scope=example-org', 'name=runtime')
    assert make(repo, env, '-n', 'upload', *names).splitlines() == [
        f'docker tag example-org/runtime:{tag} registry.example.com/example-org/runtime:{tag}',
        f'docker push registry.example.com/example-org/runtime:{tag}',
    ]

    operator_printed = make(repo, env, '-n', 'operator-build')
    assert operator_printed == (
        'docker build \\\n \\\n-f operator/Dockerfile \\\n-t shibui-runtime-operator \\\n'
        f'-t christianrichter/shibui-runtime-operator:{tag} .\n'
    )
    operator_build = operator_printed.replace('\\\n', ' ').split()
    assert operator_build[:2] == ['docker', 'build']
    assert operator_build[operator_build.index('-f') + 1] == 'operator/Dockerfile'
    assert [operator_build[i + 1] for i, word in enumerate(operator_build) if word == '-t'] == [
        'shibui-runtime-operator',
        f'christianrichter/shibui-runtime-operator:{tag}',
    ]
    assert operator_build[-1] == '.'
    assert make(repo, env, '-n', 'operator-upload').splitlines() == [
        f'docker tag christianrichter/shibui-runtime-operator:{tag} {PUBLISHED_OPERATOR_IMAGE}:{tag}',
        f'docker push {PUBLISHED_OPERATOR_IMAGE}:{tag}',
    ]
    assert make(repo, env, '-n', 'operator-upload', *names).splitlines() == [
        f'docker tag example-org/shibui-runtime-operator:{tag} '
        f'registry.example.com/example-org/shibui-runtime-operator:{tag}',
        f'docker push registry.example.com/example-org/shibui-runtime-operator:{tag}',
    ]


def run_step(
    name: str,
    tmp_path: Path,
    cwd: Path,
    stubs: Mapping[str, str],
    *,
    workflow: Path = WORKFLOW,
    job: str = 'build',
    timeout: float = 120,
    **env: str,
) -> subprocess.CompletedProcess[str]:
    """k8s A4: the step `name` of a workflow's job, by default ci.yml's `build`, run as GitHub runs it (`bash
    --noprofile --norc -eo pipefail`) in `cwd`, with each of `stubs`, a command's name and its script, first on PATH,
    the step's own variables given fake values, and `env`, which wins over them."""
    steps = yaml.safe_load(workflow.read_text())['jobs'][job]['steps']
    [step] = [step for step in steps if step.get('name') == name]
    stub_dir = tmp_path / 'bin'
    stub_dir.mkdir()
    for command, script in stubs.items():
        (stub_dir / command).write_text(script)
        (stub_dir / command).chmod(0o755)
    fake = {variable: f'fake-{variable.lower()}' for variable in step.get('env', {})}
    return subprocess.run(  # noqa: S603 (the workflow's step, with stubs)
        ['bash', '--noprofile', '--norc', '-eo', 'pipefail', '-c', step['run']],  # noqa: S607 (GitHub's bash)
        cwd=cwd,
        env=child_env(tmp_path, PATH=f'{stub_dir}:{os.environ["PATH"]}', **(fake | env)),
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )


# helm for the publish step's tests: the registry's answer as the test sets it, after a push PUSHED_STATUS and
# PUSHED_ANSWER when set; `registry login` and `push` stubbed, the first PUSH_FAILS pushes failing; the rest the real
# helm's; every call logged
STUB_HELM = """#!/bin/bash
echo "$*" >> "$HELM_LOG"
case "$1 $2 $3" in
  'registry login '*) cat > /dev/null ;;
  'show chart oci:'*)
    if [ -n "$PUSHED_STATUS" ] && grep -q '^push ' "$HELM_LOG"; then
      REGISTRY_STATUS=$PUSHED_STATUS REGISTRY_ANSWER=$PUSHED_ANSWER
    fi
    if [ "$REGISTRY_STATUS" = 0 ]; then echo "$REGISTRY_ANSWER"; else echo "$REGISTRY_ANSWER" >&2; fi
    exit "$REGISTRY_STATUS" ;;
  'push '*) test -f "$2" && [ "$(grep -c '^push ' "$HELM_LOG")" -gt "${PUSH_FAILS:-0}" ] ;;
  *) exec "$REAL_HELM" "$@" ;;
esac
"""


# The registry's answer to the publish step's check (exit status, output), by what the version is there (D37)
REGISTRY_ANSWERS = {
    'published': (0, 'apiVersion: v2\nname: shibui-runtime'),
    'absent': (
        1,
        'Error: failed to perform "FetchReference" on source: ghcr.io/christianrichter/charts/x:1: not found',
    ),
    'denied': (1, 'Error: failed to perform "FetchReference" on source: response status code 403: denied'),
}


@pytest.mark.parametrize('version_is', REGISTRY_ANSWERS)
def test_the_chart_is_published_once_per_version(make_repo: tuple[Path, str], tmp_path: Path, version_is: str) -> None:
    """k8s A4: D37's chart publishing: the workflow's publish step, run as GitHub runs it, with each of the registry's
    answers in REGISTRY_ANSWERS."""
    repo, tag = make_repo
    status, answer = REGISTRY_ANSWERS[version_is]
    log = tmp_path / 'helm.log'
    runner_temp = tmp_path / 'runner'
    runner_temp.mkdir()
    done = run_step(
        'Publish the chart',
        tmp_path,
        repo,
        {'helm': STUB_HELM},
        HELM_LOG=str(log),
        REAL_HELM=helm_path(),
        REGISTRY_STATUS=str(status),
        REGISTRY_ANSWER=answer,
        RUNNER_TEMP=str(runner_temp),
    )
    version = yaml.safe_load((CHART / 'Chart.yaml').read_text())['version']
    calls = log.read_text().splitlines()
    assert f'show chart oci://ghcr.io/christianrichter/charts/shibui-runtime --version {version}' in calls
    published = [call for call in calls if call.split()[0] in ('package', 'push')]
    if version_is == 'denied':
        assert done.returncode != 0
        assert answer in done.stderr
        assert not published
    elif version_is == 'published':
        assert done.returncode == 0, done.stderr
        assert not published
    else:
        assert version_is == 'absent'
        assert done.returncode == 0, done.stderr
        packaged = runner_temp / f'shibui-runtime-{version}.tgz'
        assert published == [
            f'package charts/factory --app-version {tag} -d {runner_temp}',
            f'push {packaged} oci://ghcr.io/christianrichter/charts',
        ]
        shown = helm('show', 'chart', str(packaged))
        assert shown.returncode == 0, shown.stderr
        assert yaml.safe_load(shown.stdout)['appVersion'] == tag


# docker, make and sleep for the push step's test, each call logged: the login accepted, its token read; each make
# target failing its first tries, as many as UPLOAD_FAILS or OPERATOR_UPLOAD_FAILS; no pause waited out
STUB_PUSH_COMMANDS = {
    'docker': '[ "$1" = login ] && cat > /dev/null',
    'make': (
        'case "$1" in\n'
        '  upload) fails=$UPLOAD_FAILS ;;\n'
        '  operator-upload) fails=$OPERATOR_UPLOAD_FAILS ;;\n'
        'esac\n'
        '[ "$(grep -cx "make $1" "$PUSH_LOG")" -gt "$fails" ]'
    ),
    'sleep': 'true',
}


def push_warnings(target: str, *tries: int) -> list[str]:
    return [f'::warning::make {target} failed at try {n} of 3' for n in tries]


# The push step's cases (D37): the failing tries of `make upload` and of `make operator-upload`, the calls after the
# login, the warnings, and whether the step succeeds
PUSH_CASES = {
    'pushed': (0, 0, ['make upload', 'make operator-upload'], [], True),
    'retried': (
        0,
        1,
        ['make upload', 'make operator-upload', 'sleep 10', 'make operator-upload'],
        push_warnings('operator-upload', 1),
        True,
    ),
    'given-up': (
        3,
        0,
        ['make upload', 'sleep 10', 'make upload', 'sleep 30', 'make upload'],
        push_warnings('upload', 1, 2, 3),
        False,
    ),
    'upload-at-third-try-operator-given-up': (
        2,
        3,
        [
            'make upload',
            'sleep 10',
            'make upload',
            'sleep 30',
            'make upload',
            'make operator-upload',
            'sleep 10',
            'make operator-upload',
            'sleep 30',
            'make operator-upload',
        ],
        push_warnings('upload', 1, 2) + push_warnings('operator-upload', 1, 2, 3),
        False,
    ),
}


@pytest.mark.parametrize('case', PUSH_CASES)
def test_each_image_push_is_tried_up_to_three_times(tmp_path: Path, case: str) -> None:
    """k8s A4: D37's tries of the image pushes: the workflow's push step, run as GitHub runs it, in each case of
    PUSH_CASES."""
    upload_fails, operator_upload_fails, calls, warnings, succeeds = PUSH_CASES[case]
    log = tmp_path / 'push.log'
    stubs = {
        name: f'#!/bin/bash\necho "{name} $*" >> "$PUSH_LOG"\n{body}\n' for name, body in STUB_PUSH_COMMANDS.items()
    }
    done = run_step(
        'Push the images',
        tmp_path,
        tmp_path,
        stubs,
        timeout=60,
        PUSH_LOG=str(log),
        UPLOAD_FAILS=str(upload_fails),
        OPERATOR_UPLOAD_FAILS=str(operator_upload_fails),
    )
    login = 'docker login ghcr.io --username fake-ghcr_user --password-stdin'
    assert log.read_text().splitlines() == [login, *calls]
    assert [line for line in done.stdout.splitlines() if line.startswith('::')] == warnings
    assert (done.returncode == 0) == succeeds, done.stderr


BEFORE = '0123456789abcdef0123456789abcdef01234567'  # the commit master was at before a push
AFTER = 'fedcba9876543210fedcba9876543210fedcba98'
BASE = '89abcdef0123456789abcdef0123456789abcdef'  # a pull request's base
OWN = 'christianrichter/shibui-runtime'  # D37's repository

# The build step's cases (D56): the event, GITHUB_REF, GITHUB_REPOSITORY, the event's payload (None: no payload file),
# the `cache_from` and the `inline_cache` it passes `make build`, and whether it says that the build reads no cache
BUILD_CASES = {
    'master-push': (
        'push',
        'refs/heads/master',
        OWN,
        {'before': BEFORE, 'after': AFTER},
        f'{PUBLISHED_IMAGE}:01234567',
        '1',
        False,
    ),
    'pull-request': (
        'pull_request',
        'refs/pull/7/merge',
        OWN,
        {'before': BEFORE, 'after': AFTER, 'pull_request': {'base': {'sha': BASE}, 'head': {'sha': AFTER}}},
        f'{PUBLISHED_IMAGE}:89abcdef',
        '',
        False,
    ),
    'forks-master-push': (
        'push',
        'refs/heads/master',
        'someone/shibui-runtime',
        {'before': BEFORE, 'after': AFTER},
        f'{PUBLISHED_IMAGE}:01234567',
        '',
        False,
    ),
    'other-branch-push': (  # D37's push condition holds the ref too: a push to another branch writes no cache
        'push',
        'refs/heads/feature',
        OWN,
        {'before': BEFORE, 'after': AFTER},
        f'{PUBLISHED_IMAGE}:01234567',
        '',
        False,
    ),
    'first-master-push': (
        'push',
        'refs/heads/master',
        OWN,
        {'before': '0' * 40, 'after': AFTER},
        f'{PUBLISHED_IMAGE}:00000000',
        '1',
        False,
    ),
    'no-commit': ('push', 'refs/heads/master', OWN, {}, '', '1', True),
    'no-payload': ('push', 'refs/heads/master', OWN, None, '', '1', True),
}


@pytest.mark.parametrize('case', BUILD_CASES)
def test_the_image_build_reads_the_previous_master_commits_cache(tmp_path: Path, case: str) -> None:
    """k8s A4: D56: the workflow's step "Build the image", run as GitHub runs it with make stubbed, in each case of
    BUILD_CASES."""
    event, ref, repository, payload, cache_from, inline_cache, reads_none = BUILD_CASES[case]
    if shutil.which('jq') is None:
        pytest.fail('jq is not on PATH: the step "Build the image" reads the event\'s payload with jq (k8s D56)')
    event_path = tmp_path / 'event.json'
    if payload is not None:
        event_path.write_text(json.dumps(payload))
    args = tmp_path / 'make.args'
    done = run_step(
        'Build the image',
        tmp_path,
        tmp_path,
        {'make': '#!/bin/bash\nprintf \'%s\\n\' "$@" > "$MAKE_ARGS"\n'},
        timeout=60,
        MAKE_ARGS=str(args),
        GITHUB_EVENT_NAME=event,
        GITHUB_REF=ref,
        GITHUB_REPOSITORY=repository,
        GITHUB_EVENT_PATH=str(event_path),
    )
    assert done.returncode == 0, done.stderr
    assert args.read_text().splitlines() == ['build', f'cache_from={cache_from}', f'inline_cache={inline_cache}']
    assert ('the build reads no cache' in done.stderr) == reads_none, done.stderr


# The chart push's cases (D37): the registry's first answer, the failing pushes, the registry's answer after a failed
# push, the calls after the chart's version is read, the tries that warn, and whether the step succeeds
CHART_PUSH_CASES = {
    'retried': ('absent', 1, 'absent', ['check', 'package', 'push', 'sleep 10', 'check', 'push'], [1], True),
    'given-up': (
        'absent',
        3,
        'absent',
        ['check', 'package', 'push', 'sleep 10', 'check', 'push', 'sleep 30', 'check', 'push'],
        [1, 2, 3],
        False,
    ),
    'published-by-a-failed-push': (
        'absent',
        1,
        'published',
        ['check', 'package', 'push', 'sleep 10', 'check'],
        [1],
        True,
    ),
    'denied': ('denied', 0, 'absent', ['check'], [], False),
    'denied-after-a-failed-push': (
        'absent',
        1,
        'denied',
        ['check', 'package', 'push', 'sleep 10', 'check'],
        [1],
        False,
    ),
}


@pytest.mark.parametrize('case', CHART_PUSH_CASES)
def test_the_charts_push_is_tried_up_to_three_times(make_repo: tuple[Path, str], tmp_path: Path, case: str) -> None:
    """k8s A4: D37's tries of the chart's push: the workflow's publish step, run as GitHub runs it, in each case of
    CHART_PUSH_CASES."""
    repo, tag = make_repo
    first, push_fails, after_push, calls, warned, succeeds = CHART_PUSH_CASES[case]
    log = tmp_path / 'helm.log'
    runner_temp = tmp_path / 'runner'
    runner_temp.mkdir()
    sleep = f'#!/bin/bash\necho "sleep $*" >> "$PUSH_LOG"\n{STUB_PUSH_COMMANDS["sleep"]}\n'
    done = run_step(
        'Publish the chart',
        tmp_path,
        repo,
        {'helm': STUB_HELM, 'sleep': sleep},
        HELM_LOG=str(log),
        PUSH_LOG=str(log),
        REAL_HELM=helm_path(),
        REGISTRY_STATUS=str(REGISTRY_ANSWERS[first][0]),
        REGISTRY_ANSWER=REGISTRY_ANSWERS[first][1],
        PUSHED_STATUS=str(REGISTRY_ANSWERS[after_push][0]),
        PUSHED_ANSWER=REGISTRY_ANSWERS[after_push][1],
        PUSH_FAILS=str(push_fails),
        RUNNER_TEMP=str(runner_temp),
    )
    version = yaml.safe_load((CHART / 'Chart.yaml').read_text())['version']
    names = {
        f'show chart oci://ghcr.io/christianrichter/charts/shibui-runtime --version {version}': 'check',
        f'package charts/factory --app-version {tag} -d {runner_temp}': 'package',
        f'push {runner_temp}/shibui-runtime-{version}.tgz oci://ghcr.io/christianrichter/charts': 'push',
    }
    login, read, *rest = log.read_text().splitlines()
    assert login == 'registry login ghcr.io --username fake-ghcr_user --password-stdin'
    assert read == 'show chart charts/factory'
    assert [names.get(call, call) for call in rest] == calls
    warning = f'::warning::helm push of the chart shibui-runtime {version} failed at try {{}} of 3'
    assert [line for line in done.stdout.splitlines() if line.startswith('::')] == [warning.format(n) for n in warned]
    assert (done.returncode == 0) == succeeds, done.stderr


# --- A4: D55, the cleanup's step ---

PACKAGES = '/users/christianrichter/packages/container'  # D55: the user's packages, through `gh api`
CLEANED = ('shibui-runtime', 'shibui-runtime-operator')  # D55: the two images, the only packages deleted from
CHART_PACKAGE = 'charts%2Fshibui-runtime'  # D55: only read
PULL_TOKEN = 'anonymous-pull-token'  # noqa: S105 (a fake)
# GitHub's answer to a refused delete, made up in the words of its rule (D55): the body gh prints on stdout, and its
# message on stderr
REFUSAL = '{"message":"Publicly visible package versions with more than 5000 downloads cannot be deleted."}'
REFUSAL_ERROR = 'gh: Publicly visible package versions with more than 5000 downloads cannot be deleted. (HTTP 400)'

# gh for the cleanup's step, each call logged: a package's listing from $LISTINGS/<package>, its pages one per line,
# failing after its first page with a `.fails` file beside it, and not found without the file; a DELETE of a version of
# the two images, refused for the ids in $REFUSED with $REFUSAL and $REFUSAL_ERROR; any other call an error
STUB_GH = """#!/bin/bash
echo "$*" >> "$GH_LOG"
api=/users/christianrichter/packages/container
if [ "$#" = 3 ] && [ "$1 $2" = 'api --paginate' ]; then
  package=${3#"$api/"}
  package=${package%'/versions?per_page=100'}
  if [ "$3" != "$api/$package/versions?per_page=100" ]; then echo "gh: unexpected $*" >&2; exit 2; fi
  if [ ! -f "$LISTINGS/$package" ]; then echo 'gh: Not Found (HTTP 404)' >&2; exit 1; fi
  if [ -f "$LISTINGS/$package.fails" ]; then
    head -n 1 "$LISTINGS/$package"
    echo 'gh: Bad Gateway (HTTP 502)' >&2
    exit 1
  fi
  exec cat "$LISTINGS/$package"
fi
if [ "$#" = 4 ] && [ "$1 $2 $3" = 'api --method DELETE' ]; then
  id=${4##*/}
  case "$4" in
    "$api/shibui-runtime/versions/$id" | "$api/shibui-runtime-operator/versions/$id") ;;
    *) echo "gh: unexpected $*" >&2; exit 2 ;;
  esac
  if [[ " $REFUSED " == *" $id "* ]]; then
    echo "$REFUSAL"
    echo "$REFUSAL_ERROR" >&2
    exit 1
  fi
  exit 0
fi
echo "gh: unexpected $*" >&2
exit 2
"""

# curl for the cleanup's step, each URL logged: the chart's pull token, and its manifests and blobs from $REGISTRY, a
# manifest only with the token and OCI's manifest type in Accept, a blob only with the token; anything else not found
STUB_CURL = """#!/bin/bash
url=${!#}
echo "$url" >> "$CURL_LOG"
chart=https://ghcr.io/v2/christianrichter/charts/shibui-runtime
authorized= accepted=
for arg in "$@"; do
  case "$arg" in
    'Authorization: Bearer anonymous-pull-token') authorized=yes ;;
    'Accept: application/vnd.oci.image.manifest.v1+json') accepted=yes ;;
  esac
done
case "$url" in
  'https://ghcr.io/token?scope=repository:christianrichter/charts/shibui-runtime:pull&service=ghcr.io')
    file=$REGISTRY/token ;;
  "$chart/manifests/"*)
    file=$REGISTRY/manifests/${url#"$chart/manifests/"}
    [ "$authorized$accepted" = yesyes ] || file= ;;
  "$chart/blobs/"*)
    file=$REGISTRY/blobs/${url#"$chart/blobs/"}
    [ -n "$authorized" ] || file= ;;
  *) echo "curl: unexpected $*" >&2; exit 2 ;;
esac
if [ -z "$file" ] || [ ! -f "$file" ]; then
  echo 'curl: (22) The requested URL returned error: 404' >&2
  exit 22
fi
exec cat "$file"
"""


def at(hour: int) -> str:
    """A version's `created_at`, `hour` hours after Dec 1 2026."""
    return (datetime(2026, 12, 1, tzinfo=UTC) + timedelta(hours=hour)).strftime('%Y-%m-%dT%H:%M:%SZ')


def package_version(version_id: int, created_at: str, *tags: str) -> dict[str, Any]:
    """A container package's version as GitHub's REST API lists it, with its tags (D55)."""
    return {
        'id': version_id,
        'name': f'sha256:{hashlib.sha256(str(version_id).encode()).hexdigest()}',
        'created_at': created_at,
        'updated_at': created_at,
        'metadata': {'package_type': 'container', 'container': {'tags': list(tags)}},
    }


def chart_listing(apps: Mapping[str, str | None]) -> list[dict[str, Any]]:
    """The chart package's versions: one per version of `apps`, pushed in its order, and an untagged one (D55)."""
    tagged = [package_version(3000 + n, at(n), version) for n, version in enumerate(apps)]
    return [*tagged, package_version(3100, at(len(apps)))]


def write_listing(path: Path, versions: list[dict[str, Any]]) -> None:
    """A package's versions as the stub gh prints them, in two pages, neither in the order they were pushed."""
    ordered = versions[1::2] + versions[::2][::-1]
    half = len(ordered) // 2
    path.write_text(''.join(f'{json.dumps(page)}\n' for page in (ordered[:half], ordered[half:])))


def write_chart(world: Path, version: str, app: str | None) -> None:
    """The chart version's manifest and config blob in the stub registry, its `appVersion` `app`, or none (D55)."""
    config = {'name': 'shibui-runtime', 'version': version, 'apiVersion': 'v2', 'type': 'application'}
    if app is not None:
        config['appVersion'] = app
    blob = json.dumps(config)
    digest = f'sha256:{hashlib.sha256(blob.encode()).hexdigest()}'
    manifest = {
        'schemaVersion': 2,
        'config': {'mediaType': 'application/vnd.cncf.helm.config.v1+json', 'digest': digest, 'size': len(blob)},
        'layers': [],
    }
    (world / 'registry' / 'manifests' / version).write_text(json.dumps(manifest))
    (world / 'registry' / 'blobs' / digest).write_text(blob)


def config_of(world: Path, version: str) -> Path:
    """The chart version's config blob in the stub registry."""
    manifest = json.loads((world / 'registry' / 'manifests' / version).read_text())
    return world / 'registry' / 'blobs' / manifest['config']['digest']


def run_cleanup(
    tmp_path: Path,
    listings: Mapping[str, list[dict[str, Any]]],
    apps: Mapping[str, str | None],
    *,
    event: str = 'schedule',
    dry_run: str = '',
    refused: str = '',
    damage: Callable[[Path], object] | None = None,
) -> tuple[subprocess.CompletedProcess[str], list[str], list[str]]:
    """k8s A4: D55: the cleanup's step, run as GitHub runs it with the stub gh and curl and the real jq, on the
    packages' `listings` and the chart versions' `apps` (each one's `appVersion`), after `damage` broke them, if
    given; the run, the gh calls and the URLs curl was given."""
    assert shutil.which('jq'), "jq is not on PATH: the cleanup's step reads the listings with it (k8s D55)"
    world = tmp_path / 'world'
    (world / 'listings').mkdir(parents=True)
    for package, versions in listings.items():
        write_listing(world / 'listings' / package, versions)
    (world / 'registry' / 'manifests').mkdir(parents=True)
    (world / 'registry' / 'blobs').mkdir()
    (world / 'registry' / 'token').write_text(json.dumps({'token': PULL_TOKEN}))
    for version, app in apps.items():
        write_chart(world, version, app)
    if damage is not None:
        damage(world)
    gh_log, curl_log = tmp_path / 'gh.log', tmp_path / 'curl.log'
    done = run_step(
        CLEANUP_STEP,
        tmp_path,
        tmp_path,
        {'gh': STUB_GH, 'curl': STUB_CURL},
        workflow=CLEANUP_WORKFLOW,
        job='cleanup',
        timeout=60,
        GH_LOG=str(gh_log),
        CURL_LOG=str(curl_log),
        LISTINGS=str(world / 'listings'),
        REGISTRY=str(world / 'registry'),
        REFUSED=refused,
        REFUSAL=REFUSAL,
        REFUSAL_ERROR=REFUSAL_ERROR,
        EVENT_NAME=event,
        DRY_RUN=dry_run,
    )
    logged = [log.read_text().splitlines() if log.exists() else [] for log in (gh_log, curl_log)]
    return done, *logged


def deletes(gh_calls: list[str]) -> list[str]:
    return sorted(call for call in gh_calls if call.startswith('api --method DELETE '))


def delete_calls(versions: set[tuple[str, int, str]]) -> list[str]:
    return sorted(f'api --method DELETE {PACKAGES}/{package}/versions/{version}' for package, version, _ in versions)


# The cleanup's main scenario (D55): the commits, oldest first, each with a runtime image; the 20 newest kept
OLD_COMMITS = (
    '0bf7d628',
    'c0ffee00',
    'c0ffee01',
    'c0ffee02',
    'c0ffee03',
    'c0ffee04',
    'c0ffee05',
    'c0ffee06a',  # 9 hex digits: a commit tag too (R5)
    'c0ffee07',
    'c0ffee08',
    'c0ffee09',
)
NEW_COMMITS = tuple(f'ab0000{n:02d}' for n in range(20))
COMMITS = OLD_COMMITS + NEW_COMMITS
WITHOUT_OPERATOR = ('0bf7d628', 'c0ffee07')  # the commits with no operator image
HAND_TAGS = {('shibui-runtime', 'c0ffee04'): 'keep-prod', ('shibui-runtime-operator', 'c0ffee05'): 'keep-old'}
OPERATOR_ONLY = (2100, 'deadbeef')  # an operator image with no runtime image, kept by nothing
UNTAGGED = {'shibui-runtime': (1100, 1101), 'shibui-runtime-operator': (2101,)}  # the newest versions
FIRST_ID = {'shibui-runtime': 1000, 'shibui-runtime-operator': 2000}
# The chart's versions, pushed in this order, and the commit each runs: the 5 highest are 0.10.0 to 0.13.0
CHART_APPS: dict[str, str | None] = {
    '0.10.0': 'c0ffee01',
    '0.1.0': '0bf7d628',
    '0.13.0': 'ab000019',
    '0.9.0': 'c0ffee00',
    '0.12.1': 'ab000010',
    '0.11.0': 'c0ffee02',
    '0.12.0': 'c0ffee03',
}


def version_id(package: str, commit: str) -> int:
    return FIRST_ID[package] + COMMITS.index(commit)


def pushed(commit: str) -> str:
    """When the commit's images were pushed: an hour after the one before, but the oldest new commit at the same time
    as the newest old one, c0ffee09, which has the lower id, so loses the tie (D55)."""
    index = COMMITS.index(commit)
    return at(index - 1 if commit == NEW_COMMITS[0] else index)


def main_scenario() -> dict[str, list[dict[str, Any]]]:
    """The main scenario's listings of the two images and of the chart."""
    listings: dict[str, list[dict[str, Any]]] = {}
    for package in CLEANED:
        versions = []
        for tag in COMMITS:
            if package == 'shibui-runtime' or tag not in WITHOUT_OPERATOR:
                hand = [HAND_TAGS[(package, tag)]] if (package, tag) in HAND_TAGS else []
                versions.append(package_version(version_id(package, tag), pushed(tag), tag, *hand))
        for n, untagged in enumerate(UNTAGGED[package]):
            versions.append(package_version(untagged, at(len(COMMITS) + n)))
        listings[package] = versions
    listings['shibui-runtime-operator'].append(package_version(OPERATOR_ONLY[0], at(9), OPERATOR_ONLY[1]))
    listings[CHART_PACKAGE] = chart_listing(CHART_APPS)
    return listings


# The main scenario's deleted versions (D55), each its package, its id and its tags as the log names them: in both
# images c0ffee00 (0.9.0's, below the 5 highest), c0ffee06a, c0ffee08, c0ffee09 (the tie lost) and the untagged ones;
# in the runtime image 0bf7d628 (0.1.0's) and c0ffee07 too; in the operator's deadbeef. Kept: the 20 new commits,
# c0ffee01 to c0ffee03 (the charts 0.10.0 to 0.12.0), and c0ffee04 and c0ffee05, in both images by one hand tag
DELETED_COMMITS = ('0bf7d628', 'c0ffee00', 'c0ffee06a', 'c0ffee07', 'c0ffee08', 'c0ffee09')
MAIN_DELETED = {
    *(
        (package, version_id(package, commit), commit)
        for package in CLEANED
        for commit in DELETED_COMMITS
        if package == 'shibui-runtime' or commit not in WITHOUT_OPERATOR
    ),
    *((package, untagged, 'untagged') for package in CLEANED for untagged in UNTAGGED[package]),
    ('shibui-runtime-operator', *OPERATOR_ONLY),
}

# The runs of the main scenario: the event, the input `dry_run`, which a scheduled run doesn't have, and whether the run
# deletes (D55); a run of any other event is a dry run, whatever its `dry_run`
CLEANUP_RUNS = {
    'scheduled': ('schedule', '', True),
    'by-hand': ('workflow_dispatch', 'false', True),
    'dry-run': ('workflow_dispatch', 'true', False),
    'another-event': ('push', 'false', False),
}


@pytest.mark.parametrize('run', CLEANUP_RUNS)
def test_the_cleanup_keeps_d55s_commits_and_deletes_every_other_version(tmp_path: Path, run: str) -> None:
    """k8s A4: D55: in the main scenario a scheduled run, and a run by hand with `dry_run` false, delete exactly
    MAIN_DELETED's versions, naming each with its tags, and a dry run, by hand with `dry_run` true or of any other
    event, lists them and deletes nothing; each reads the appVersion of the 5 highest chart versions alone, in
    semantic-version order."""
    event, dry_run, deleting = CLEANUP_RUNS[run]
    done, gh_calls, curl_calls = run_cleanup(tmp_path, main_scenario(), CHART_APPS, event=event, dry_run=dry_run)
    assert done.returncode == 0, done.stdout + done.stderr
    lines = done.stdout.splitlines()
    read = [url.removeprefix(f'{CHART_REGISTRY}/manifests/') for url in curl_calls if '/manifests/' in url]
    assert read == ['0.10.0', '0.11.0', '0.12.0', '0.12.1', '0.13.0']
    for version in read:
        assert f'The chart {version} runs {CHART_APPS[version]}' in lines, version
    if not deleting:
        assert not deletes(gh_calls)
        assert 'A dry run: it lists what it would delete, and deletes nothing' in lines
        listed = {line for line in lines if ': would delete ' in line}
        assert listed == {f'{package}: would delete {version} ({tags})' for package, version, tags in MAIN_DELETED}
        assert 'shibui-runtime: 25 kept, 8 would be deleted' in lines
        assert 'shibui-runtime-operator: 25 kept, 6 would be deleted' in lines
    else:
        assert deletes(gh_calls) == delete_calls(MAIN_DELETED)
        deleted = {line for line in lines if ': deleted ' in line}
        assert deleted == {f'{package}: deleted {version} ({tags})' for package, version, tags in MAIN_DELETED}
        assert 'shibui-runtime: 25 kept, 8 deleted' in lines
        assert 'shibui-runtime-operator: 25 kept, 6 deleted' in lines
        assert not [line for line in lines if 'dry run' in line]


def test_a_kept_commit_without_an_operator_image_is_no_failure(tmp_path: Path) -> None:
    """k8s A4: D55: the chart 0.1.0's commit 0bf7d628, kept by the chart alone, has no operator image."""
    commits = ('c0ffee00', '0bf7d628', *NEW_COMMITS)
    listings = {
        'shibui-runtime': [package_version(1000 + n, at(n), commit) for n, commit in enumerate(commits)],
        'shibui-runtime-operator': [
            package_version(2000 + n, at(n), commit) for n, commit in enumerate(commits) if commit != '0bf7d628'
        ],
        CHART_PACKAGE: chart_listing({'0.1.0': '0bf7d628'}),
    }
    done, gh_calls, _ = run_cleanup(tmp_path, listings, {'0.1.0': '0bf7d628'})
    assert done.returncode == 0, done.stdout + done.stderr
    lines = done.stdout.splitlines()
    assert 'The chart 0.1.0 runs 0bf7d628' in lines
    assert deletes(gh_calls) == delete_calls({('shibui-runtime', 1000, ''), ('shibui-runtime-operator', 2000, '')})
    assert 'shibui-runtime: 21 kept, 1 deleted' in lines
    assert 'shibui-runtime-operator: 20 kept, 1 deleted' in lines


# The reads that fail (D55): each case's damage to the main scenario's packages and registry
FAILED_READS: dict[str, Callable[[Path], object]] = {
    'runtime-unlisted': lambda world: (world / 'listings' / 'shibui-runtime').unlink(),
    'operator-unlisted': lambda world: (world / 'listings' / 'shibui-runtime-operator').unlink(),
    'chart-unlisted': lambda world: (world / 'listings' / CHART_PACKAGE).unlink(),
    'runtime-second-page': lambda world: (world / 'listings' / 'shibui-runtime.fails').touch(),
    'runtime-empty': lambda world: (world / 'listings' / 'shibui-runtime').write_text('[]\n'),
    'chart-empty': lambda world: (world / 'listings' / CHART_PACKAGE).write_text('[]\n'),
    'chart-untagged': lambda world: write_listing(world / 'listings' / CHART_PACKAGE, chart_listing({})),
    'no-pull-token': lambda world: (world / 'registry' / 'token').unlink(),
    'manifest-unread': lambda world: (world / 'registry' / 'manifests' / '0.10.0').unlink(),
    'config-unread': lambda world: config_of(world, '0.10.0').unlink(),
    'no-app-version': lambda world: write_chart(world, '0.10.0', None),
    'empty-app-version': lambda world: write_chart(world, '0.10.0', ''),
    'app-version-not-a-commit': lambda world: write_chart(world, '0.10.0', '0.15.0'),
}


@pytest.mark.parametrize('case', FAILED_READS)
def test_a_failed_read_fails_the_cleanup_before_any_delete(tmp_path: Path, case: str) -> None:
    """k8s A4: D55: a listing of either image or of the chart that can't be read, or is empty (the runtime image's,
    the chart's), and a chart version's appVersion that can't be read or isn't a commit, each fail a scheduled run of
    the main scenario, naming why, with no DELETE made; 0.10.0 is the last of the 5 chart versions read."""
    done, gh_calls, _ = run_cleanup(tmp_path, main_scenario(), CHART_APPS, damage=FAILED_READS[case])
    assert done.returncode != 0, done.stdout
    assert [line for line in done.stdout.splitlines() if line.startswith('::error::')], done.stdout
    assert not deletes(gh_calls)


def test_a_refused_delete_fails_the_cleanup_after_the_others_were_tried(tmp_path: Path) -> None:
    """k8s A4: D55: GitHub refuses one delete in each image of the main scenario's scheduled run: every other version
    is still deleted, and the run fails, naming each refused version, its tags and GitHub's answer, the body gh prints
    on stdout and its message on stderr."""
    refused = {
        ('shibui-runtime', version_id('shibui-runtime', 'c0ffee06a'), 'c0ffee06a'),
        ('shibui-runtime-operator', UNTAGGED['shibui-runtime-operator'][0], 'untagged'),
    }
    ids = ' '.join(str(version) for _, version, _ in refused)
    done, gh_calls, _ = run_cleanup(tmp_path, main_scenario(), CHART_APPS, refused=ids)
    assert done.returncode != 0, done.stdout
    assert deletes(gh_calls) == delete_calls(MAIN_DELETED)
    lines = done.stdout.splitlines()
    errors = [line for line in lines if line.startswith('::error::')]
    assert len(errors) == len(refused)
    for package, version, tags in refused:
        [error] = [line for line in errors if line.startswith(f'::error::{package} {version} ({tags}) refused: ')]
        assert REFUSAL in error
        assert REFUSAL_ERROR in error
    assert 'shibui-runtime: 25 kept, 7 deleted, 1 refused' in lines
    assert 'shibui-runtime-operator: 25 kept, 5 deleted, 1 refused' in lines


# --- A5: R7, R8 ---


def test_the_two_ingresses_and_nothing_published(rendered: list[dict[str, Any]]) -> None:
    """k8s A5: R7, R8."""
    ingresses = by_kind(rendered, 'Ingress')
    assert set(ingresses) == {'factory-hooks', 'factory-api'}
    for ingress in ingresses.values():
        assert ingress['spec']['ingressClassName'] == 'tailscale'
    hooks = ingresses['factory-hooks']
    api = ingresses['factory-api']
    funnel = 'tailscale.com/funnel'
    assert hooks['metadata'].get('annotations', {}).get(funnel) == 'true'
    assert funnel not in api['metadata'].get('annotations', {})
    [rule] = hooks['spec']['rules']
    [path] = rule['http']['paths']
    assert (path['path'], path['pathType']) == ('/hooks/linear', 'Prefix')
    assert path['backend']['service'] == {'name': 'linear', 'port': {'number': 8010}}
    assert 'defaultBackend' not in hooks['spec']
    assert 'rules' not in api['spec']
    assert api['spec']['defaultBackend']['service']['name'] == 'api'
    services = by_kind(rendered, 'Service')
    for name, service in services.items():
        assert service['spec'].get('type', 'ClusterIP') == 'ClusterIP', name
        assert all('nodePort' not in port for port in service['spec'].get('ports', [])), name
    backends = [api['spec']['defaultBackend'], path['backend']]
    for backend in backends:  # each a port of its Service
        target = backend['service']
        assert target['port']['number'] in [port['port'] for port in services[target['name']]['spec']['ports']]


# --- A6: R9, R10 ---


def test_each_pod_gets_r10s_secrets_and_no_other(rendered: list[dict[str, Any]]) -> None:
    """k8s A6: R10 (A12: `orchestrator` without `factory-env-docker`), the sync call's token by key and not optional
    (D40), no Secret in the chart (R9, D35), and R9's `docker/.env`, by `.dockerignore`'s exclusion and its place."""
    for name, pod in pods(rendered).items():
        assert secret_refs(pod['spec']) == SECRETS[name], name
    for path in CHART.rglob('*'):
        if path.is_file():
            assert not re.search(r'^\s*kind:\s*Secret\s*$', path.read_text(), re.MULTILINE), path
    # the exclusion after `!docker`, which admits the folder again
    lines = (ROOT / '.dockerignore').read_text().splitlines()
    assert lines.index('!docker') < lines.index('docker/.env*')


# --- A7: D13 ---


def test_without_node_selectors_no_pod_names_a_node(tmp_path: Path) -> None:
    """k8s A7: D13: rendered without `postgres.nodeSelector`, the chart sets no nodeSelector on any pod;
    `linear.enabled` on, so the adapter's pod is among them (D36)."""
    found = pods(helm_template(write_values(tmp_path, MINIMAL | LINEAR_ON)))
    assert set(found) == {*WORKLOADS, WORKER}
    for name, pod in found.items():
        assert 'nodeSelector' not in pod['spec'], name


# --- A9: D35, the chart ---

MINIMAL = {'image': {'repository': RUNTIME_IMAGE, 'tag': 'unset'}}  # D54: no `workspace`
LINEAR_ON = {'linear': {'enabled': True}}  # D36
# The Linear adapter's objects, which the chart renders only with `linear.enabled` (D36)
ADAPTER = {('StatefulSet', 'linear'), ('Service', 'linear'), ('Service', 'linear-pods'), ('Ingress', 'factory-hooks')}


def write_values(tmp_path: Path, values: Mapping[str, Any]) -> Path:
    path = tmp_path / 'values.yaml'
    path.write_text(yaml.safe_dump(dict(values)))
    return path


def claims(name: str) -> list[dict[str, Any]]:
    """A hostpath StatefulSet's claim templates, as a deployment's running objects have them: the claim `data`, R1's
    labels, R3's spec."""
    return [{'metadata': {'name': 'data', 'labels': {NAME: name, PART_OF: 'factory'}}, 'spec': CLAIM}]


def test_the_chart_keeps_the_running_objects_selectors_and_claims(rendered: list[dict[str, Any]]) -> None:
    """k8s A9: D35's takeover: the chart's objects, and each workload's selector, serviceName and claim templates,
    which Kubernetes doesn't let change, as a deployment's running objects have them, written out; A10: the operator's
    Role and RoleBinding (R2); A12: the operator's `jobresults`, and the workers' Role and RoleBinding (R2, D42); A13:
    the operator's rights for the runs and their messages (R2), `delete` on `playbookruns` and not on `playbooks`
    (operator D36), factory-api's Role, `playbookruns` and `runmessages` create and get alone, and its RoleBinding (R2,
    D43), and from M9's cleanup no Role of the orchestrator's (R2; orchestrator D49); A14: the operator's `playbooks` and
    `playbooks/status`, which no other Role names (R2, D47); A16: the operator's `workspaces` and `workspaces/status`,
    which no other Role names either (R2, D52)."""
    assert {(item['kind'], item['metadata']['name']) for item in rendered} == set(OBJECTS)
    immutable = {
        'api': {'selector': {'matchLabels': {NAME: 'api'}}},
        'operator': {'selector': {'matchLabels': {NAME: 'operator'}}},
        'linear': {'selector': {'matchLabels': {NAME: 'linear'}}, 'serviceName': 'linear-pods'},
        'orchestrator': {'selector': {'matchLabels': {NAME: 'orchestrator'}}, 'serviceName': 'orchestrator-pods'},
        'postgres': {
            'selector': {'matchLabels': {NAME: 'postgres'}},
            'serviceName': 'postgres-pods',
            'volumeClaimTemplates': claims('postgres'),
        },
    }
    fields = ('selector', 'serviceName', 'volumeClaimTemplates')
    found = {
        name: {field: workload['spec'][field] for field in fields if field in workload['spec']}
        for name, workload in workloads(rendered).items()
    }
    assert found == immutable
    roles = {
        'factory-operator': [
            {
                'apiGroups': ['shibui-runtime.crichter.io'],
                'resources': ['factoryjobs', 'factoryjobs/status'],
                'verbs': ['get', 'list', 'watch', 'create', 'update', 'patch', 'delete'],
            },
            {'apiGroups': ['batch'], 'resources': ['jobs'], 'verbs': ['get', 'list', 'watch', 'create', 'delete']},
            {'apiGroups': [''], 'resources': ['configmaps'], 'verbs': ['get', 'list', 'watch', 'create', 'delete']},
            {'apiGroups': ['shibui-runtime.crichter.io'], 'resources': ['jobresults'], 'verbs': ['create', 'get']},
            {  # A13: R2, from M9; `delete`: operator D36
                'apiGroups': ['shibui-runtime.crichter.io'],
                'resources': ['playbookruns'],
                'verbs': ['get', 'list', 'watch', 'update', 'patch', 'delete'],
            },
            {  # A14: `playbooks` from M10; A16: `workspaces` from M12
                'apiGroups': ['shibui-runtime.crichter.io'],
                'resources': ['playbooks', 'workspaces'],
                'verbs': ['get', 'list', 'watch', 'update', 'patch'],
            },
            {
                'apiGroups': ['shibui-runtime.crichter.io'],
                'resources': ['runmessages'],
                'verbs': ['get', 'list', 'watch', 'patch', 'delete'],
            },
            {
                'apiGroups': ['shibui-runtime.crichter.io'],
                'resources': ['playbookruns/status', 'runmessages/status', 'playbooks/status', 'workspaces/status'],
                'verbs': ['update', 'patch'],
            },
            {'apiGroups': [''], 'resources': ['pods'], 'verbs': ['get', 'list', 'watch']},
            {
                'apiGroups': ['coordination.k8s.io'],
                'resources': ['leases'],
                'verbs': ['get', 'create', 'update', 'patch'],
            },
            {'apiGroups': ['', 'events.k8s.io'], 'resources': ['events'], 'verbs': ['create', 'patch']},
        ],
        'factory-api': [  # A13: R2, D43
            {'apiGroups': ['shibui-runtime.crichter.io'], 'resources': ['playbookruns'], 'verbs': ['create', 'get']},
            {'apiGroups': ['shibui-runtime.crichter.io'], 'resources': ['runmessages'], 'verbs': ['create', 'get']},
        ],
        'factory-worker': [  # A12: R2, D42
            {'apiGroups': ['shibui-runtime.crichter.io'], 'resources': ['jobresults'], 'verbs': ['patch']},
        ],
    }
    assert {name: role['rules'] for name, role in by_kind(rendered, 'Role').items()} == roles
    assert {  # A14: D47
        name
        for name, role in by_kind(rendered, 'Role').items()
        for rule in role['rules']
        if {'playbooks', 'playbooks/status'} & set(rule['resources'])
    } == {'factory-operator'}
    assert {  # A16: D52
        name
        for name, role in by_kind(rendered, 'Role').items()
        for rule in role['rules']
        if {'workspaces', 'workspaces/status'} & set(rule['resources'])
    } == {'factory-operator'}
    for name in roles:
        binding = by_kind(rendered, 'RoleBinding')[name]
        assert binding['roleRef'] == {'apiGroup': 'rbac.authorization.k8s.io', 'kind': 'Role', 'name': name}
        assert binding['subjects'] == [{'kind': 'ServiceAccount', 'name': name, 'namespace': 'factory'}]


def test_the_checksum_annotations(rendered: list[dict[str, Any]]) -> None:
    """k8s A9: D35: the operator carries the checksum of the rendered workers' template; no other pod an annotation;
    A14: D49: no `checksum/playbooks`; A16: D54: no `checksum/repos.toml`."""

    def sha256(text: str) -> str:
        return hashlib.sha256(text.encode()).hexdigest()

    expected = {'operator': {'checksum/worker-job.yaml': sha256(template_text(rendered))}}
    for name, workload in workloads(rendered).items():
        assert workload['spec']['template']['metadata'].get('annotations', {}) == expected.get(name, {}), name


def without(path: str) -> dict[str, Any]:
    """MINIMAL without the value at the dotted `path`."""
    values = json.loads(json.dumps(MINIMAL))
    *parents, last = path.split('.')
    parent = values
    for key in parents:
        parent = parent[key]
    del parent[last]
    return values


def ingress(name: str, **fields: str) -> dict[str, Any]:
    """MINIMAL with the Ingress `name` enabled and the fields given."""
    return MINIMAL | {'ingress': {name: {'enabled': True, **fields}}}


@pytest.mark.parametrize(
    ('values', 'named'),
    [
        (MINIMAL | {'image': {'repository': '', 'tag': 'unset'}}, 'image.repository is required'),
        (without('image.tag'), 'image.tag is required'),
        (ingress('hooks', host='factory-hooks') | LINEAR_ON, 'ingress.hooks.className is required'),
        (ingress('hooks', className='tailscale') | LINEAR_ON, 'ingress.hooks.host is required'),
        (ingress('api', host='factory-api'), 'ingress.api.className is required'),
        (ingress('api', className='tailscale'), 'ingress.api.host is required'),
    ],
    ids=[
        'empty-repository',
        'no-tag',
        'hooks-class',
        'hooks-host',
        'api-class',
        'api-host',
    ],
)
def test_a_missing_value_fails_the_render_naming_it(tmp_path: Path, values: dict[str, Any], named: str) -> None:
    """k8s A9: D35's required values: the image's repository set empty and its tag in a chart without an appVersion
    (the clone's), an enabled Ingress's class and host; A16: D54: not the workspace's repos."""
    done = helm('template', 'factory', str(CHART), '-n', 'factory', '-f', str(write_values(tmp_path, values)))
    assert done.returncode != 0
    assert named in done.stderr, done.stderr


def test_without_linear_the_chart_renders_no_adapter(rendered: list[dict[str, Any]], tmp_path: Path) -> None:
    """k8s A9: D36: the test values without `linear` (the default) and with `ingress.hooks` off render none of the
    adapter's objects, and `factory-env-linear` nowhere; every other object as the test values render it."""
    values = yaml.safe_load(CHART_VALUES.read_text())
    del values['linear']
    values['ingress']['hooks']['enabled'] = False
    done = helm('template', 'factory', str(CHART), '-n', 'factory', '-f', str(write_values(tmp_path, values)))
    assert done.returncode == 0, done.stderr
    assert 'factory-env-linear' not in done.stdout
    found = {(item['kind'], item['metadata']['name']): item for item in yaml.safe_load_all(done.stdout) if item}
    assert not {name for _, name in found} & {'linear', 'linear-pods', 'factory-hooks'}
    on = {(item['kind'], item['metadata']['name']): item for item in rendered}
    assert set(found) == set(on) - ADAPTER
    for key, item in found.items():
        assert item == on[key], key


def test_the_hooks_ingress_without_linear_fails_the_render(tmp_path: Path) -> None:
    """k8s A9: D36: an enabled `ingress.hooks` without `linear.enabled` fails the render, naming both."""
    values = ingress('hooks', className='tailscale', host='factory-hooks')
    done = helm('template', 'factory', str(CHART), '-n', 'factory', '-f', str(write_values(tmp_path, values)))
    assert done.returncode != 0
    assert 'linear.enabled' in done.stderr, done.stderr
    assert 'ingress.hooks.enabled' in done.stderr, done.stderr


def test_helm_lint_passes_with_the_test_values() -> None:
    """k8s A9: D35."""
    done = helm('lint', str(CHART), '-f', str(CHART_VALUES))
    assert done.returncode == 0, done.stdout + done.stderr


def test_the_example_values_render() -> None:
    """k8s A9: D35: examples/values.yaml renders; without `orchestrator.linearKeys` FACTORY_LINEAR_KEYS is left out,
    without `git` neither of worker D40's variables is anywhere, and without the Ingresses enabled there is none;
    D36; R5, operator R21."""
    rendered = helm_template(EXAMPLE_VALUES)
    runtime = only_container(workloads(rendered)['api']['spec']['template'])['image']
    operator = only_container(workloads(rendered)['operator']['spec']['template'])['image']
    registry_and_scope, tag = runtime.rsplit('/', 1)[0], runtime.rsplit(':', 1)[1]
    assert operator == f'{registry_and_scope}/shibui-runtime-operator:{tag}'
    assert 'FACTORY_LINEAR_KEYS' not in k8s_env(only_container(workloads(rendered)['orchestrator']['spec']['template']))
    for variable in GIT_IDENTITY:
        assert variable not in yaml.safe_dump_all(rendered), variable
    assert not by_kind(rendered, 'Ingress')
    assert not {(item['kind'], item['metadata']['name']) for item in rendered} & ADAPTER


def test_without_helm_the_charts_tests_fail_naming_it(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """k8s A9."""
    monkeypatch.setenv('PATH', str(tmp_path / 'nothing'))
    with pytest.raises(pytest.fail.Exception, match='helm is not on PATH'):
        helm('version')


# --- A9: D51, the built-in playbooks ---

NO_PLAYBOOK = ('no built-in playbook was found under playbooks/', 'an upgrade would delete')  # D51's failure


def test_the_chart_renders_the_built_in_playbooks_as_srt_playbook_render_prints_them(
    rendered: list[dict[str, Any]],
) -> None:
    """k8s A9: D51, R1: exactly the four built-in playbooks, each as `srt playbook render` prints its folder
    (clients R14), in the release's namespace with R1's labels and no annotation."""
    playbooks = by_kind(rendered, 'Playbook')
    assert sorted(playbooks) == list(BUILT_IN)
    for name, item in playbooks.items():
        printed = yaml.safe_load(render_playbooks([str(PLAYBOOKS / name)]))
        assert {key: item[key] for key in ('apiVersion', 'kind', 'spec')} == {
            key: printed[key] for key in ('apiVersion', 'kind', 'spec')
        }, name
        assert item['metadata'] == {
            'name': name,
            'namespace': 'factory',
            'labels': {NAME: 'factory', PART_OF: 'factory'},
        }


def test_each_built_in_playbooks_version_is_its_folders(rendered: list[dict[str, Any]]) -> None:
    """k8s A9: D51: each rendered `Playbook`'s files, as the orchestrator checks and loads them (orchestrator R58), give
    its folder's version (playbooks R6)."""
    for name, item in by_kind(rendered, 'Playbook').items():
        loaded = check_playbook_files(name, item['spec']['files'])
        assert not isinstance(loaded, str), loaded
        assert loaded.version == version_of(PLAYBOOKS / name), name


def test_the_packaged_chart_renders_the_same_objects(rendered: list[dict[str, Any]], tmp_path: Path) -> None:
    """k8s A9: D51: the chart packaged with `helm package` holds the playbooks' files, and renders what the folder
    renders, the `Playbook`s included."""
    done = helm('package', str(CHART), '-d', str(tmp_path))
    assert done.returncode == 0, done.stderr
    [packaged] = tmp_path.glob('*.tgz')
    found = helm_template(CHART_VALUES, chart=packaged)
    assert sorted(by_kind(found, 'Playbook')) == list(BUILT_IN)
    assert found == rendered


@pytest.mark.parametrize('case', ['missing', 'empty'])
def test_without_the_playbooks_the_render_fails_naming_why(tmp_path: Path, case: str) -> None:
    """k8s A9: D51: a chart whose `playbooks` is missing or empty fails the render, with D51's message."""
    chart = tmp_path / 'factory'
    shutil.copytree(CHART, chart, ignore=shutil.ignore_patterns('playbooks'))
    if case == 'empty':
        (chart / 'playbooks').mkdir()
    done = helm('template', 'factory', str(chart), '-n', 'factory', '-f', str(CHART_VALUES))
    assert done.returncode != 0
    for text in NO_PLAYBOOK:
        assert text in done.stderr, done.stderr


def test_a_dot_file_in_a_built_in_playbooks_folder_is_left_out(tmp_path: Path) -> None:
    """k8s A9: D51, playbooks D60: a dot file in the `job` folder of a copy of the chart, which Helm's glob would
    take."""
    chart = tmp_path / 'factory'
    shutil.copytree(CHART, chart)  # the link followed: a copy of the playbooks
    folder = chart / 'playbooks' / 'job'
    (folder / '.hidden.md').write_text('x\n')
    files = by_kind(helm_template(CHART_VALUES, chart=chart), 'Playbook')['job']['spec']['files']
    assert '.hidden.md' not in files
    assert files == yaml.safe_load(render_playbooks([str(folder)]))['spec']['files']


# --- A10: the operator's build (operator R21) and its definition (operator R22) ---

OPERATOR = ROOT / 'operator'
CRDS = CHART / 'crds'
CRD = 'factoryjobs.shibui-runtime.crichter.io'
JOB_RESULT_CRD = 'jobresults.shibui-runtime.crichter.io'
RUN_CRD = 'playbookruns.shibui-runtime.crichter.io'
MESSAGE_CRD = 'runmessages.shibui-runtime.crichter.io'
PLAYBOOK_CRD = 'playbooks.shibui-runtime.crichter.io'
WORKSPACE_CRD = 'workspaces.shibui-runtime.crichter.io'


def test_the_operators_build_is_pinned() -> None:
    """k8s A10: operator R21's wrapper checksum, Java 25, and fixed versions, every one in the version catalog."""
    properties = (OPERATOR / 'gradle' / 'wrapper' / 'gradle-wrapper.properties').read_text().splitlines()
    wrapper = dict(line.split('=', 1) for line in properties if '=' in line and not line.startswith('#'))
    assert re.fullmatch(r'[0-9a-f]{64}', wrapper['distributionSha256Sum'])
    script = (OPERATOR / 'build.gradle.kts').read_text()
    assert '    options.release = 25\n' in script
    assert not re.search(r'"[\w.-]+:[\w.-]+:[^"]*"| version "', script)  # no version but the catalog's
    catalog = tomllib.loads((OPERATOR / 'gradle' / 'libs.versions.toml').read_text())
    for name, version in catalog['versions'].items():
        assert isinstance(version, str), name
        assert re.fullmatch(r'\d+(\.\d+)*', version), (name, version)  # no `+`, `latest.*`, range or `-SNAPSHOT`
    for name, entry in {**catalog['libraries'], **catalog['plugins']}.items():
        assert entry['version'].keys() == {'ref'}, name
        assert entry['version']['ref'] in catalog['versions'], name
    modules = {entry['module'] for entry in catalog['libraries'].values()}
    assert 'io.javaoperatorsdk:operator-framework' in modules
    assert [module for module in modules if module.startswith('io.fabric8:')]


def test_the_operators_image() -> None:
    """k8s A10; operator R21's image, which runs as a non-root user with a numeric uid (Dec 7 2026), at worker D44's
    JDK, the root Dockerfile's JDK_VERSION, with its `+` written `_`; operator R20: no variable of RabbitMQ, Postgres, S3
    or AWS."""
    dockerfile = (OPERATOR / 'Dockerfile').read_text()
    [jdk] = re.findall(r'^ARG JDK_VERSION=(\S+)$', (ROOT / 'Dockerfile').read_text(), re.MULTILINE)
    assert re.findall(r'^ARG TEMURIN_VERSION=(\S+)$', dockerfile, re.MULTILINE) == [jdk.replace('+', '_')]
    assert re.findall(r'^FROM (\S+)', dockerfile, re.MULTILINE) == [
        'eclipse-temurin:${TEMURIN_VERSION}-jdk-noble',
        'eclipse-temurin:${TEMURIN_VERSION}-jre-noble',
    ]
    for variable in ('AMQP_URL', 'DATABASE_URL', 'FACTORY_S3_BUCKET', 'AWS_'):
        assert variable not in dockerfile, variable
    assert not re.findall(r'^ENV\b', dockerfile, re.MULTILINE)
    run_stage = dockerfile.split('\nFROM ')[-1]
    *_, user = re.findall(r'^USER (\S+)$', run_stage, re.MULTILINE)
    assert re.fullmatch(r'\d+:\d+', user), user
    assert int(user.split(':')[0]) != 0


def test_the_operators_check_runs_its_gates() -> None:
    """operator A4: `./gradlew check` runs R22's check of the committed definitions, and D19's lint fails the build on
    a warning of the operator's own code."""
    script = (OPERATOR / 'build.gradle.kts').read_text().splitlines()
    assert 'tasks.check { dependsOn(checkCrd) }' in script
    for task in ('compileJava', 'compileTestJava'):
        assert f'tasks.{task} {{ options.compilerArgs.addAll(listOf("-Xlint:all", "-Werror")) }}' in script, task


def test_the_factoryjob_definition(rendered: list[dict[str, Any]]) -> None:
    """k8s A10, D40; operator D4, R4's `job` (D5), R5's `outcome` (D21), R22: the committed definitions, `FactoryJob`'s,
    from M8b `JobResult`'s (D24), from M9 `PlaybookRun`'s and `RunMessage`'s (k8s A13, D45), from M10 `Playbook`'s
    (k8s A14, D48) and from M12 `Workspace`'s (k8s A16, D53), which `helm template` doesn't render."""
    assert sorted(path.name for path in CRDS.iterdir()) == [
        f'{CRD}-v1.yml',
        f'{JOB_RESULT_CRD}-v1.yml',
        f'{RUN_CRD}-v1.yml',
        f'{PLAYBOOK_CRD}-v1.yml',
        f'{MESSAGE_CRD}-v1.yml',
        f'{WORKSPACE_CRD}-v1.yml',
    ]
    [crd] = [document for document in yaml.safe_load_all((CRDS / f'{CRD}-v1.yml').read_text()) if document]
    assert (crd['apiVersion'], crd['kind'], crd['metadata']['name']) == (
        'apiextensions.k8s.io/v1',
        'CustomResourceDefinition',
        CRD,
    )
    spec = crd['spec']
    assert (spec['group'], spec['scope']) == ('shibui-runtime.crichter.io', 'Namespaced')
    assert (spec['names']['kind'], spec['names']['plural'], spec['names']['shortNames']) == (
        'FactoryJob',
        'factoryjobs',
        ['fj'],
    )
    [version] = spec['versions']
    assert (version['name'], version['served'], version['storage']) == ('v1alpha1', True, True)
    assert version['subresources'] == {'status': {}}
    properties = version['schema']['openAPIV3Schema']['properties']
    any_object = {'type': 'object', 'x-kubernetes-preserve-unknown-fields': True}
    assert properties['spec']['properties']['job'] == any_object
    assert properties['status']['properties']['outcome'] == any_object
    assert 'outcome' not in properties['status'].get('required', [])
    assert not by_kind(rendered, 'CustomResourceDefinition')


def test_the_jobresult_definition() -> None:
    """operator D24, R22: `JobResult`'s committed definition."""
    [crd] = [document for document in yaml.safe_load_all((CRDS / f'{JOB_RESULT_CRD}-v1.yml').read_text()) if document]
    assert (crd['apiVersion'], crd['kind'], crd['metadata']['name']) == (
        'apiextensions.k8s.io/v1',
        'CustomResourceDefinition',
        JOB_RESULT_CRD,
    )
    spec = crd['spec']
    assert (spec['group'], spec['scope']) == ('shibui-runtime.crichter.io', 'Namespaced')
    assert (spec['names']['kind'], spec['names']['plural'], spec['names']['shortNames']) == (
        'JobResult',
        'jobresults',
        ['jr'],
    )
    [version] = spec['versions']
    assert (version['name'], version['served'], version['storage']) == ('v1alpha1', True, True)
    assert not version.get('subresources')
    assert not version.get('additionalPrinterColumns')
    properties = version['schema']['openAPIV3Schema']['properties']
    assert properties['spec'] == {'properties': {'result': {'type': 'string'}}, 'type': 'object'}
    assert properties['status'] == {'type': 'object'}  # the generator's for a `Void` status: no field


NAME_RULE = {
    'message': 'the name must be a UUID in its lower-case form',
    'rule': "self.metadata.name.matches('^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$')",
}
SPEC_RULE = {'message': "the spec can't change after the creation", 'rule': 'self == oldSelf'}


def run_definition(name: str, kind: str, plural: str, short: str) -> dict[str, Any]:
    """k8s A13, D45; operator D27, R22, O5: a committed definition of M9's, its names, scope and version, the `status`
    subresource, the spec's rule on `spec`, and the name rule at the root of the schema, where fabric8's generator
    writes a rule on the resource's class (operator "as found", O5); its version returned."""
    [crd] = [document for document in yaml.safe_load_all((CRDS / f'{name}-v1.yml').read_text()) if document]
    assert (crd['apiVersion'], crd['kind'], crd['metadata']['name']) == (
        'apiextensions.k8s.io/v1',
        'CustomResourceDefinition',
        name,
    )
    spec = crd['spec']
    assert (spec['group'], spec['scope']) == ('shibui-runtime.crichter.io', 'Namespaced')
    assert (spec['names']['kind'], spec['names']['plural'], spec['names']['shortNames']) == (kind, plural, [short])
    [version] = spec['versions']
    assert (version['name'], version['served'], version['storage']) == ('v1alpha1', True, True)
    assert version['subresources'] == {'status': {}}
    schema = version['schema']['openAPIV3Schema']
    assert schema['x-kubernetes-validations'] == [NAME_RULE]
    assert schema['properties']['spec']['x-kubernetes-validations'] == [SPEC_RULE]
    status = schema['properties']['status']['properties']
    assert status['phase'] == {'type': 'string'}  # no enum on a status phase
    return version


def columns(version: dict[str, Any]) -> dict[str, tuple[str, str]]:
    return {column['name']: (column['jsonPath'], column['type']) for column in version['additionalPrinterColumns']}


def enums(schema: Any) -> list[Any]:
    """Every `enum` in a schema, at any depth."""
    if isinstance(schema, dict):
        return ([schema['enum']] if 'enum' in schema else []) + [e for value in schema.values() for e in enums(value)]
    if isinstance(schema, list):
        return [e for value in schema for e in enums(value)]
    return []


RUN_FILE_SCHEMA = {
    'items': {
        'properties': {
            'bytes': {'format': 'int64', 'type': 'integer'},
            'key': {'type': 'string'},
            'name': {'type': 'string'},
            'sha256': {'type': 'string'},
        },
        'type': 'object',
    },
    'type': 'array',
}


def test_the_playbookrun_definition() -> None:
    """k8s A13, D45; operator D27, R23: `PlaybookRun`'s committed definition, its printer columns, its spec's fields
    with their JSON types and no constraint, `template` kept whole, and no enum."""
    version = run_definition(RUN_CRD, 'PlaybookRun', 'playbookruns', 'pbr')
    assert columns(version) == {
        'Playbook': ('.spec.playbook', 'string'),
        'Repo': ('.spec.repo', 'string'),
        'Phase': ('.status.phase', 'string'),
        'Step': ('.status.playbookPhase', 'string'),
        'Cost': ('.status.costUsd', 'number'),
        'Age': ('.metadata.creationTimestamp', 'date'),
    }
    schema = version['schema']['openAPIV3Schema']
    assert schema['required'] == ['spec']  # so `playbook` always (contracts R22)
    spec = schema['properties']['spec']
    string = {'type': 'string'}
    assert spec['properties'] == {
        'playbook': string,
        'repo': string,
        'ref': string,
        'prompt': string,
        'template': {'type': 'object', 'x-kubernetes-preserve-unknown-fields': True},
        'linearIssue': string,
        'source': string,
        'files': RUN_FILE_SCHEMA,
    }
    assert spec['required'] == ['playbook']
    status = schema['properties']['status']['properties']
    assert set(status) == {
        'phase',
        'playbookPhase',
        'question',
        'costUsd',
        'reason',
        'message',
        'observedGeneration',
        'conditions',
    }
    assert status['costUsd'] == {'type': 'number'}
    assert enums(schema) == []


def test_the_runmessage_definition() -> None:
    """k8s A13, D45; operator D27, R24: `RunMessage`'s committed definition, its printer columns, `type` its one enum."""
    version = run_definition(MESSAGE_CRD, 'RunMessage', 'runmessages', 'rmsg')
    assert columns(version) == {
        'Run': ('.spec.run', 'string'),
        'Type': ('.spec.type', 'string'),
        'Phase': ('.status.phase', 'string'),
        'Age': ('.metadata.creationTimestamp', 'date'),
    }
    schema = version['schema']['openAPIV3Schema']
    spec = schema['properties']['spec']
    string = {'type': 'string'}
    assert spec['properties'] == {
        'run': string,
        'type': {'enum': ['approval', 'cancel', 'reply'], 'type': 'string'},
        'text': string,
        'approved': {'type': 'boolean'},
        'files': RUN_FILE_SCHEMA,
        'source': string,
    }
    assert spec['required'] == ['run', 'type']
    assert schema['properties']['status']['properties'] == {'phase': string, 'reason': string}
    assert enums(schema) == [['approval', 'cancel', 'reply']]


def test_the_playbook_definition() -> None:
    """k8s A14, D48; operator D32, R32: `Playbook`'s committed definition, its names, the `status` subresource, its
    printer columns, `spec.files` an object of strings, required, its status's fields, and no rule on the name, the
    keys or the size."""
    [crd] = [document for document in yaml.safe_load_all((CRDS / f'{PLAYBOOK_CRD}-v1.yml').read_text()) if document]
    assert (crd['apiVersion'], crd['kind'], crd['metadata']['name']) == (
        'apiextensions.k8s.io/v1',
        'CustomResourceDefinition',
        PLAYBOOK_CRD,
    )
    spec = crd['spec']
    assert (spec['group'], spec['scope']) == ('shibui-runtime.crichter.io', 'Namespaced')
    assert (spec['names']['kind'], spec['names']['plural'], spec['names']['shortNames']) == (
        'Playbook',
        'playbooks',
        ['pb'],
    )
    [version] = spec['versions']
    assert (version['name'], version['served'], version['storage']) == ('v1alpha1', True, True)
    assert version['subresources'] == {'status': {}}
    assert columns(version) == {
        'Ready': ('.status.conditions[?(@.type=="Ready")].status', 'string'),
        'Version': ('.status.version', 'string'),
        'Age': ('.metadata.creationTimestamp', 'date'),
    }
    schema = version['schema']['openAPIV3Schema']
    assert schema['required'] == ['spec']
    assert schema['properties']['spec'] == {
        'properties': {'files': {'additionalProperties': {'type': 'string'}, 'type': 'object'}},
        'required': ['files'],
        'type': 'object',
    }
    status = schema['properties']['status']['properties']
    assert set(status) == {'version', 'observedGeneration', 'conditions'}
    assert status['version'] == {'type': 'string'}
    assert 'x-kubernetes-validations' not in json.dumps(schema)
    assert enums(schema) == []


def test_the_workspace_definition() -> None:
    """k8s A16, D53; operator D37, R37: `Workspace`'s committed definition, its names, the `status` subresource, its
    printer columns with integer counts, the spec's fields with their JSON types and required fields, the catalog's
    entries each kept whole, the status's fields with integer counts, and no rule on the name, the keys, the URLs or the
    size."""
    [crd] = [document for document in yaml.safe_load_all((CRDS / f'{WORKSPACE_CRD}-v1.yml').read_text()) if document]
    assert (crd['apiVersion'], crd['kind'], crd['metadata']['name']) == (
        'apiextensions.k8s.io/v1',
        'CustomResourceDefinition',
        WORKSPACE_CRD,
    )
    spec = crd['spec']
    assert (spec['group'], spec['scope']) == ('shibui-runtime.crichter.io', 'Namespaced')
    assert (spec['names']['kind'], spec['names']['plural'], spec['names']['shortNames']) == (
        'Workspace',
        'workspaces',
        ['ws'],
    )
    [version] = spec['versions']
    assert (version['name'], version['served'], version['storage']) == ('v1alpha1', True, True)
    assert version['subresources'] == {'status': {}}
    assert columns(version) == {
        'Ready': ('.status.conditions[?(@.type=="Ready")].status', 'string'),
        'Repos': ('.status.repos', 'integer'),
        'Context': ('.status.contextRepos', 'integer'),
        'MCP': ('.status.mcpServers', 'integer'),
        'Version': ('.status.version', 'string'),
        'Age': ('.metadata.creationTimestamp', 'date'),
    }
    schema = version['schema']['openAPIV3Schema']
    assert schema['required'] == ['spec']
    string = {'type': 'string'}
    names = {'items': string, 'type': 'array'}
    assert schema['properties']['spec'] == {
        'properties': {
            'repos': {
                'additionalProperties': {
                    'properties': {'url': string, 'context': names, 'mcpServers': names},
                    'required': ['url'],
                    'type': 'object',
                },
                'type': 'object',
            },
            'contextRepos': {
                'additionalProperties': {'properties': {'url': string}, 'required': ['url'], 'type': 'object'},
                'type': 'object',
            },
            'mcpServers': {
                'additionalProperties': {'type': 'object', 'x-kubernetes-preserve-unknown-fields': True},
                'type': 'object',
            },
            'rules': string,
        },
        'required': ['repos'],
        'type': 'object',
    }
    status = schema['properties']['status']['properties']
    assert set(status) == {'version', 'repos', 'contextRepos', 'mcpServers', 'observedGeneration', 'conditions'}
    assert status['version'] == string
    for count in ('repos', 'contextRepos', 'mcpServers'):
        assert status[count]['type'] == 'integer', count
    text = json.dumps(schema)
    sizes = ('minLength', 'maxLength', 'minItems', 'maxItems', 'minProperties', 'maxProperties')
    for rule in ('x-kubernetes-validations', 'pattern', 'minimum', 'maximum', *sizes):
        assert rule not in text, rule
    assert enums(schema) == []


def undeclared(value: Any, schema: dict[str, Any], path: str) -> list[str]:
    """The fields of `value` its structural schema neither declares nor keeps under `x-kubernetes-preserve-unknown-fields`
    (the API server's pruning), which a JSON Schema check alone allows."""
    if schema.get('x-kubernetes-preserve-unknown-fields'):
        return []
    if isinstance(value, dict):
        properties = schema.get('properties', {})
        found = []
        for key, item in value.items():
            if key in properties:
                found += undeclared(item, properties[key], f'{path}.{key}')
            else:
                found.append(f'{path}.{key}')
        return found
    if isinstance(value, list):
        return [field for item in value for field in undeclared(item, schema.get('items', {}), f'{path}[]')]
    return []


def test_the_apis_run_and_message_validate_against_their_definitions() -> None:
    """api A12, R27, R28; operator R23, R24, R22: the API's `PlaybookRun` and `RunMessage`, every field set, validate
    against the committed definitions and hold no field a definition neither declares nor keeps under
    `x-kubernetes-preserve-unknown-fields` (`spec.template`'s), their `apiVersion`, `kind` and `metadata` aside."""
    task_id, message_id = uuid4(), uuid4()
    files = [{'name': 'a.txt', 'key': f'inputs/{task_id}/{task_id}/a.txt', 'sha256': 'a' * 64, 'bytes': 3}]
    spec = {
        'playbook': 'job',
        'repo': 'alpha',
        'ref': 'master',
        'prompt': 'Fix it.',
        'template': TEMPLATE,
        'linearIssue': 'ENG-7',
        'source': 'linear',
        'files': files,
    }
    run = playbook_run(task_id, spec)
    stored = run | {'metadata': run['metadata'] | {'uid': str(uuid4())}}
    message = run_message(
        message_id, stored, {'type': 'approval', 'text': 'Yes.', 'approved': True, 'files': files, 'source': 'tui'}
    )
    for name, body in ((RUN_CRD, run), (MESSAGE_CRD, message)):
        [crd] = [document for document in yaml.safe_load_all((CRDS / f'{name}-v1.yml').read_text()) if document]
        [version] = crd['spec']['versions']
        schema = version['schema']['openAPIV3Schema']
        assert body['apiVersion'] == f'{crd["spec"]["group"]}/{version["name"]}'
        assert body['kind'] == crd['spec']['names']['kind']
        jsonschema.validate(body, schema)
        assert (
            undeclared({k: v for k, v in body.items() if k not in ('apiVersion', 'kind', 'metadata')}, schema, '') == []
        )
