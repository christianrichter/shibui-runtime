"""The factory on k8s (docs/specs/k8s.md A1 to A7 and A9): what `helm template` renders of the chart charts/factory/
with the test values (D35), and with other values, checked directly; the Dockerfile and .gitlab-ci.yml. Nothing reaches
a cluster."""

from __future__ import annotations

import hashlib
import json
import posixpath
import re
import subprocess
import tomllib
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest
import yaml

from shibui_runtime.factory import repos
from shibui_runtime.factory.orchestrator import main as orchestrator_main
from shibui_runtime.factory.starter import main as starter_main
from shibui_runtime.factory.starter.k8s import load_template
from shibui_runtime.factory.worker.command import select_mcp_servers

ROOT = Path(__file__).resolve().parents[1]
FIXTURE_CONF = ROOT / 'tests' / 'fixtures' / 'factory' / 'conf'  # the fixture workspace, which the test values hold
CHART = ROOT / 'charts' / 'factory'
CHART_VALUES = (
    ROOT / 'tests' / 'fixtures' / 'factory' / 'chart-values.yaml'
)  # the fixture workspace and a deployment's settings
EXAMPLE_VALUES = ROOT / 'examples' / 'values.yaml'
NAME = 'app.kubernetes.io/name'
PART_OF = 'app.kubernetes.io/part-of'
RUNTIME_IMAGE = 'registry.matheplus.ninja/stock2market/runtime'
DEPLOYED = f'{RUNTIME_IMAGE}:unset'  # the test values' tag (R5, D35)
WORKER = 'factory-worker'
WORKLOADS = ('rabbitmq', 'postgres', 'api', 'orchestrator', 'linear', 'starter')
SINGLETONS = ('orchestrator', 'linear', 'starter')  # D23
TINI = ['tini', '--']  # D18
REF = re.compile(r'\$\(([A-Za-z_][A-Za-z0-9_]*)\)')  # k8s's $(X)
ALL = '(all of it)'  # a Secret taken by envFrom
MOUNTED = '(mounted)'  # a Secret mounted as files
OPTIONAL = '(optional)'  # a key taken with `optional: true`, after its name

# R3's table and A2
KINDS = dict.fromkeys(WORKLOADS, 'StatefulSet') | {'api': 'Deployment'}
RUNTIME = ('api', 'orchestrator', 'linear', 'starter')  # on the runtime image, each its module's entrypoint (R5)
IMAGES = {'rabbitmq': 'rabbitmq:4-management', 'postgres': 'postgres:16'}  # R5
CLAIMED = {'rabbitmq': '/var/lib/rabbitmq', 'postgres': '/var/lib/postgresql/data'}  # D13, R3's table: the data's path
SERVED = ('rabbitmq', 'postgres', 'api', 'linear')  # a ClusterIP Service of the name
READY_ON_PORT = ('api', 'linear')  # D24
READY_ON_FILE = {'orchestrator': orchestrator_main.READY_FILE, 'starter': starter_main.READY_FILE}  # D29
CLAIM = {'accessModes': ['ReadWriteOnce'], 'resources': {'requests': {'storage': '5Gi'}}}  # D13
DATA_NODE = {'kubernetes.io/hostname': 'node-a'}
# worker R24, k8s R4, in this order; the commit identity from the test values' `git` (worker D40)
WORKER_ENV = {
    'AMQP_URL': 'amqp://factory-worker:factory-worker@rabbitmq/',
    'FACTORY_POOL': 'default',
    'AWS_REGION': 'eu-central-1',
    'FACTORY_GIT_NAME': 'Factory Bot',
    'FACTORY_GIT_EMAIL': 'bot@example.com',
}
GIT_IDENTITY = ('FACTORY_GIT_NAME', 'FACTORY_GIT_EMAIL')  # only the workers' (worker D40)
# D34, D35: where the code reads the workspace's files with FACTORY_CONF_DIR unset, and factory-conf's keys
CONF = repos.DEFAULT_CONF_DIR.as_posix()
CONF_KEYS = ('repos.toml', 'mcp-servers.json', 'workspace.md')
PLAYBOOK = 'sample'  # the test values' playbook, the fixture workspace's

# The objects the chart renders with the test values, as (kind, name): a deployment's running objects (D35's
# takeover); and each one's name label, as R1 gives it
OBJECTS = {
    ('Deployment', 'api'): 'api',
    ('Service', 'api'): 'api',
    ('StatefulSet', 'linear'): 'linear',
    ('Service', 'linear'): 'linear',
    ('Service', 'linear-pods'): 'linear',
    ('StatefulSet', 'orchestrator'): 'orchestrator',
    ('Service', 'orchestrator-pods'): 'orchestrator',
    ('StatefulSet', 'postgres'): 'postgres',
    ('Service', 'postgres'): 'postgres',
    ('Service', 'postgres-pods'): 'postgres',
    ('StatefulSet', 'rabbitmq'): 'rabbitmq',
    ('Service', 'rabbitmq'): 'rabbitmq',
    ('Service', 'rabbitmq-pods'): 'rabbitmq',
    ('StatefulSet', 'starter'): 'starter',
    ('Service', 'starter-pods'): 'starter',
    ('ServiceAccount', 'factory-starter'): 'starter',
    ('Role', 'factory-starter'): 'starter',
    ('RoleBinding', 'factory-starter'): 'starter',
    ('ConfigMap', 'factory-worker-job'): 'starter',
    ('ConfigMap', 'factory-conf'): 'factory',
    ('Ingress', 'factory-hooks'): 'linear',
    ('Ingress', 'factory-api'): 'api',
}

# R10
RABBITMQ_PASSWORD = ('factory-env', 'FACTORY_RABBITMQ_PASSWORD')
POSTGRES_PASSWORD = ('factory-env', 'FACTORY_POSTGRES_PASSWORD')
API_TOKEN = ('factory-env', 'FACTORY_API_TOKEN')
# inputs R2, D3, worker D41: the bucket by key, the workers' keys and their role by key when the Secret holds them, and
# nothing else of the workers' Secret
API_S3 = {('factory-env-docker', 'FACTORY_S3_BUCKET')} | {
    ('factory-env-docker', f'{key} {OPTIONAL}')
    for key in ('AWS_ACCESS_KEY_ID', 'AWS_SECRET_ACCESS_KEY', 'FACTORY_AWS_ROLE_ARN')
}
SECRETS = {
    'rabbitmq': {RABBITMQ_PASSWORD},
    'postgres': {POSTGRES_PASSWORD},
    'api': {RABBITMQ_PASSWORD, POSTGRES_PASSWORD, API_TOKEN, *API_S3},
    'orchestrator': {RABBITMQ_PASSWORD, POSTGRES_PASSWORD, ('factory-env-docker-file', MOUNTED)},
    'linear': {POSTGRES_PASSWORD, API_TOKEN, ('factory-env-linear', ALL)},
    'starter': {RABBITMQ_PASSWORD},
    WORKER: {('factory-env-docker', ALL)},
}


def helm(*args: str) -> subprocess.CompletedProcess[str]:
    """`helm` from PATH with the args; without it the test fails naming helm (A9)."""
    try:
        return subprocess.run(  # noqa: S603 (the args are the test's)
            ['helm', *args],  # noqa: S607 (from PATH)
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )
    except FileNotFoundError:
        pytest.fail('helm is not on PATH: these tests render the chart charts/factory with `helm template` (k8s A9)')


def helm_template(values: Path) -> list[dict[str, Any]]:
    """`helm template -n factory` of the chart with a values file (A9, D35)."""
    done = helm('template', 'factory', str(CHART), '-n', 'factory', '-f', str(values))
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
    """Each pod has one container (starter R13 reads the starter pod's first)."""
    assert 'initContainers' not in pod['spec']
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
            assert set(source) <= {'secretKeyRef'}, item['name']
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


def test_no_pod_but_the_starters_mounts_a_token(rendered: list[dict[str, Any]]) -> None:
    """k8s A1: R2, D8."""
    found = pods(rendered)
    assert set(found) == {*WORKLOADS, WORKER}
    for name, pod in found.items():
        spec = pod['spec']
        assert spec['enableServiceLinks'] is False, name
        assert spec['securityContext'] == {'seccompProfile': {'type': 'RuntimeDefault'}}, name
        assert spec['terminationGracePeriodSeconds'] == 10, name
        if name == 'starter':
            assert spec['serviceAccountName'] == 'factory-starter'
            assert spec['automountServiceAccountToken'] is True
        else:
            assert spec['automountServiceAccountToken'] is False, name
            assert 'serviceAccountName' not in spec, name
            assert 'serviceAccount' not in spec, name


IRSA = 'eks.amazonaws.com/role-arn'  # the annotation of EKS's IRSA (worker D41)


@pytest.mark.parametrize(
    ('account', 'name', 'annotations'),
    [
        ({'enabled': True, 'annotations': {IRSA: 'arn:aws:iam::123456789012:role/factory'}}, 'factory', True),
        ({'enabled': True, 'name': 'factory-s3'}, 'factory-s3', False),
    ],
    ids=['irsa', 'pod-identity'],
)
def test_with_the_service_account_api_and_the_workers_run_as_it(
    tmp_path: Path, account: dict[str, Any], name: str, annotations: bool
) -> None:
    """k8s A1: R2 and D8, with D35's ServiceAccount on; A2: R1; A3: R4."""
    rendered = helm_template(
        write_values(tmp_path, yaml.safe_load(CHART_VALUES.read_text()) | {'serviceAccount': account})
    )
    accounts = by_kind(rendered, 'ServiceAccount')
    assert set(accounts) == {'factory-starter', name}
    metadata = {'name': name, 'namespace': 'factory', 'labels': {NAME: 'factory', PART_OF: 'factory'}}
    if annotations:
        metadata['annotations'] = account['annotations']
    assert accounts[name] == {
        'apiVersion': 'v1',
        'kind': 'ServiceAccount',
        'metadata': metadata,
        'automountServiceAccountToken': False,
    }
    found = pods(rendered)
    assert set(found) == {*WORKLOADS, WORKER}
    for pod_name, pod in found.items():
        spec = pod['spec']
        assert spec['automountServiceAccountToken'] is (pod_name == 'starter'), pod_name
        assert spec.get('serviceAccountName') == {'starter': 'factory-starter', 'api': name, WORKER: name}.get(pod_name)
        assert 'serviceAccount' not in spec, pod_name
        for volume in spec.get('volumes', []):
            for source in volume.get('projected', {}).get('sources', []):
                assert 'serviceAccountToken' not in source, pod_name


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
    """k8s A2: R3, read from the rendered objects alone; D13, D18, D23, D24, D28, D29; R6."""
    workload = workloads(rendered)[name]
    pod = workload['spec']['template']
    spec = pod['spec']
    container = only_container(pod)
    env = k8s_env(container)
    services = by_kind(rendered, 'Service')
    assert container['name'] == name
    assert workload['kind'] == KINDS[name]
    assert workload['spec']['replicas'] == 1

    # the entrypoint: the module of the workload's name, `tini --` first on the long-running ones (D18); RabbitMQ and
    # Postgres run their image's own command
    if name in RUNTIME:
        module = ['python3', '-m', f'shibui_runtime.factory.{name}']
        assert container['command'] == (TINI if name in SINGLETONS else []) + module
    else:
        assert 'command' not in container
    assert 'args' not in container

    # readiness: a port of the workload's own Service for api and linear (D24), the ready file for the orchestrator and
    # the starter (D29), the image's check for RabbitMQ and Postgres; no liveness or startup probe
    assert 'livenessProbe' not in container
    assert 'startupProbe' not in container
    probe = container['readinessProbe']
    if name in READY_ON_PORT:
        assert 'exec' not in probe
        assert probe['tcpSocket']['port'] in [port['port'] for port in services[name]['spec']['ports']]
    elif name in READY_ON_FILE:
        assert str(READY_ON_FILE[name]) == '/tmp/ready'  # the file the process writes (orchestrator R42, starter R19)
        assert probe == {'exec': {'command': ['test', '-f', '/tmp/ready']}}
    else:
        assert probe['exec']['command']

    # the claims, on the test values' node (D13), the orchestrator's .env.docker, the starter's template (R4); the
    # mounts under the conf directory are D34's files and the playbooks of `workspace.playbooks` (D35), which
    # test_the_workspaces_files_are_mounted_at_their_paths checks; every volume mounted
    every = container.get('volumeMounts', [])
    mounts = {mount['mountPath']: mount for mount in every if not under_conf(mount['mountPath'])}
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
    if name == 'starter':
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
        assert workload['spec']['strategy'] == {
            'type': 'RollingUpdate',
            'rollingUpdate': {'maxSurge': 1, 'maxUnavailable': 0},
        }
        assert f'{name}-pods' not in services

    # RabbitMQ's node is rabbit@rabbitmq-0, the pod's name (R3); nothing published on a node (R8)
    assert 'hostname' not in spec
    assert 'subdomain' not in spec
    assert not spec.get('hostNetwork')
    assert all('hostPort' not in port for port in container.get('ports', []))

    assert_resources(container)  # R6


def test_the_workloads_are_r3s(rendered: list[dict[str, Any]]) -> None:
    """k8s A2: R3's workloads and no other, no third-party queue UI among them (D19); the worker is R4's template."""
    assert set(workloads(rendered)) == set(WORKLOADS)


def test_the_variables_a_requirement_names(rendered: list[dict[str, Any]]) -> None:
    """k8s A2: the variables a requirement makes load-bearing, by name (contracts R5a, starter R9a, k8s D35, R10,
    orchestrator R23, linear R45); the other variables' values go unchecked."""
    env = {name: k8s_env(only_container(pod)) for name, pod in pods(rendered).items()}
    for variable in ('RABBITMQ_SERVER_ADDITIONAL_ERL_ARGS', 'RABBITMQ_CTL_ERL_ARGS'):
        assert env['rabbitmq'][variable].startswith('-setcookie $(FACTORY_RABBITMQ_PASSWORD)'), variable
    assert env['starter']['FACTORY_WORKER_AMQP_URL'] == env[WORKER]['AMQP_URL']
    assert env['starter']['FACTORY_STARTER_MAX_CONTAINERS'] == '4'
    assert 'FACTORY_STARTER_BACKEND' not in env['starter']  # starter D8: the starter has one backend
    assert set(env['orchestrator']) == {  # orchestrator R23, R10's table: these and no other
        'FACTORY_RABBITMQ_PASSWORD',
        'FACTORY_POSTGRES_PASSWORD',
        'DATABASE_URL',
        'AMQP_URL',
        'FACTORY_ENV_FILE',
        'FACTORY_LINEAR_KEYS',
    }
    assert 'AMQP_URL' not in env['linear']
    assert not any('amqp' in value for value in env['linear'].values())  # it never connects to the broker
    assert env['api']['AWS_REGION'] == 'eu-central-1'  # inputs R2


def test_every_reference_names_a_variable_above_it(rendered: list[dict[str, Any]]) -> None:
    """k8s A2's last sentence: R10. The keys an envFrom brings aren't known offline, so a reference has to name an
    `env` entry above it."""
    for name, pod in pods(rendered).items():
        for container in pod['spec']['containers']:
            defined: set[str] = set()
            for item in container.get('env', []):
                value = str(item.get('value', ''))
                assert value.count('$(') == len(REF.findall(value)), (name, item['name'])
                for variable in REF.findall(value):
                    assert variable in defined, (name, item['name'], variable)
                defined.add(item['name'])
    assert '${' not in yaml.safe_dump_all(rendered)


# --- A3: R4 ---


def test_the_worker_job_template(rendered: list[dict[str, Any]], tmp_path: Path) -> None:
    """k8s A3: R4; worker R24, R25, D25, D40; starter R12's check of the template."""
    configmap = by_kind(rendered, 'ConfigMap')['factory-worker-job']
    assert list(configmap['data']) == ['worker-job.yaml']
    text = template_text(rendered)
    job = yaml.safe_load(text)
    assert (job['apiVersion'], job['kind']) == ('batch/v1', 'Job')
    assert job['metadata'] == {'labels': {NAME: WORKER, PART_OF: 'factory'}}  # the starter names it (starter R14)
    assert job['spec']['template']['metadata'] == {'labels': {NAME: WORKER, PART_OF: 'factory'}}
    assert job['spec']['backoffLimit'] == 0
    assert job['spec']['ttlSecondsAfterFinished'] == 3600  # k8s deletes a finished Job after an hour (starter D5)
    assert 'activeDeadlineSeconds' not in job['spec']  # the starter's (starter R14, D8)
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
    assert 'image' not in container  # the starter's own (starter R13, D10)
    assert container['command'] == [*TINI, 'python3', '-m', 'shibui_runtime.factory.worker']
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
    # its only mounts are D34's, under the conf directory (test_the_workspaces_files_are_mounted_at_their_paths)
    assert all(under_conf(mount['mountPath']) for mount in container['volumeMounts'])
    assert {volume['name'] for volume in spec['volumes']} == {mount['name'] for mount in container['volumeMounts']}
    path = tmp_path / 'worker-job.yaml'
    path.write_text(text)
    assert load_template(str(path)) == job


# --- A2, A3: R3, R4, D34; A9: D35 ---


def test_the_workspaces_files_are_mounted_at_their_paths(rendered: list[dict[str, Any]]) -> None:
    """k8s A2, A3: R3, R4, D34; A9: D35: factory-conf's repos.toml in api, orchestrator and linear, the ConfigMap of
    the playbook `workspace.playbooks` names as its folder in api and orchestrator, factory-conf's three files in the
    workers; each read-only, from a ConfigMap volume that isn't optional, and none at the directory or at playbooks/."""
    assert 'factory-conf' in by_kind(rendered, 'ConfigMap')

    def files(keys: tuple[str, ...]) -> dict[str, tuple[str, str | None]]:
        return {f'{CONF}/{key}': ('factory-conf', key) for key in keys}

    playbooks = {f'{CONF}/playbooks/{PLAYBOOK}': (f'factory-playbook-{PLAYBOOK}', None)}
    expected = {
        'api': files(('repos.toml',)) | playbooks,
        'orchestrator': files(('repos.toml',)) | playbooks,
        'linear': files(('repos.toml',)),
        WORKER: files(CONF_KEYS),
    }
    for name, pod in pods(rendered).items():
        container = only_container(pod)
        volumes = {volume['name']: volume for volume in pod['spec'].get('volumes', [])}
        found = {}
        for mount in container.get('volumeMounts', []):
            path = mount['mountPath']
            assert path.rstrip('/') not in (CONF, f'{CONF}/playbooks'), (name, path)
            if not under_conf(path):
                continue
            assert mount['readOnly'] is True, (name, path)
            assert set(mount) <= {'name', 'mountPath', 'subPath', 'readOnly'}, (name, path)
            volume = volumes[mount['name']]
            assert set(volume) == {'name', 'configMap'}, (name, path)
            assert set(volume['configMap']) == {'name'}, (name, path)  # D34: not optional, all its keys
            found[path] = (volume['configMap']['name'], mount.get('subPath'))
        assert found == expected.get(name, {}), name


# --- A4: R5 ---


def test_the_image_has_tini_and_kubectl_from_v1_36() -> None:
    """R5: kubectl from the Kubernetes apt repository of v1.36; D18: `tini`, the first process on k8s, installed with
    the other apt packages."""
    dockerfile = (ROOT / 'Dockerfile').read_text()
    install = dockerfile[dockerfile.index('apt-get install -y --no-install-recommends \\') :]
    packages = install[: install.index('apt-get clean')].split()
    assert 'tini' in packages
    assert 'kubectl' in packages
    assert 'curl -fsSL https://pkgs.k8s.io/core:/stable:/v1.36/deb/Release.key | gpg --dearmor' in dockerfile
    source = (
        'deb [signed-by=/etc/apt/keyrings/kubernetes-apt-keyring.gpg] https://pkgs.k8s.io/core:/stable:/v1.36/deb/ /'
    )
    assert source in dockerfile
    assert re.findall(r'pkgs\.k8s\.io/core:/stable:/(v[\d.]+)/', dockerfile) == ['v1.36', 'v1.36']


def test_every_runtime_container_runs_the_deployed_tag(rendered: list[dict[str, Any]]) -> None:
    """k8s A4: R5, D9, D10; A9: D35: the four runtime workloads and the worker on the runtime image, RabbitMQ and
    Postgres on theirs; the test values' tag `unset` nowhere but as the four runtime workloads' image."""
    assert yaml.safe_dump_all(rendered).count(DEPLOYED) == len(RUNTIME)
    found = pods(rendered)
    assert set(found) == {*RUNTIME, *IMAGES, WORKER}
    for name, pod in found.items():
        container = only_container(pod)
        if name in IMAGES:
            assert container['image'] == IMAGES[name], name
            assert 'imagePullPolicy' not in container, name
        else:
            assert container.get('image') == (None if name == WORKER else DEPLOYED), name
            assert container['imagePullPolicy'] == 'IfNotPresent', name


def test_ci_pushes_and_deploys_only_master() -> None:
    """k8s A4: R5's CI, D9."""
    text = (ROOT / '.gitlab-ci.yml').read_text()
    ci = yaml.safe_load(text)
    assert ci['stages'] == ['test', 'build', 'upload', 'release', 'deploy']
    assert not {'only', 'except', 'rules'} & set(ci['build'])  # every branch builds
    assert ci['upload']['only'] == ['master']
    assert not {'except', 'rules'} & set(ci['upload'])
    assert ci['upload-prod']['only'] == ['tags']
    assert ci['release']['only'] == ['tags']
    assert ci['version']['when'] == 'manual'
    assert '.common' not in ci
    assert 'K8S_CONFIG' not in text
    assert ci['deploy-k8s'] == {
        'stage': 'deploy',
        'rules': [{'if': '$CI_COMMIT_BRANCH == "master"'}],
        'trigger': {'project': 'stock2market/shibui-factory', 'branch': 'master', 'strategy': 'depend'},
    }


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
    """k8s A6: R10, and no Secret in the chart (R9, D35); docker/.env, the admin password's file, stays out of the
    image (contracts R5a)."""
    for name, pod in pods(rendered).items():
        assert secret_refs(pod['spec']) == SECRETS[name], name
    for path in CHART.rglob('*'):
        if path.is_file():
            assert not re.search(r'^\s*kind:\s*Secret\s*$', path.read_text(), re.MULTILINE), path
    assert 'docker/.env*' in (ROOT / '.dockerignore').read_text().splitlines()


# --- A7: D13 ---


def test_without_node_selectors_no_pod_names_a_node(tmp_path: Path) -> None:
    """k8s A7: D13: rendered without `postgres.nodeSelector` and `rabbitmq.nodeSelector`, the chart sets no
    nodeSelector on any pod; `linear.enabled` on, so the adapter's pod is among them (D36)."""
    found = pods(helm_template(write_values(tmp_path, MINIMAL | LINEAR_ON)))
    assert set(found) == {*WORKLOADS, WORKER}
    for name, pod in found.items():
        assert 'nodeSelector' not in pod['spec'], name


# --- A9: D35, the chart ---

WORKSPACE_VALUES = yaml.safe_load(CHART_VALUES.read_text())['workspace']
MINIMAL = {'image': {'repository': RUNTIME_IMAGE, 'tag': 'unset'}, 'workspace': {'repos': {'alpha': {'url': 'u'}}}}
LINEAR_ON = {'linear': {'enabled': True}}  # D36
# The Linear adapter's objects, which the chart renders only with `linear.enabled` (D36)
ADAPTER = {('StatefulSet', 'linear'), ('Service', 'linear'), ('Service', 'linear-pods'), ('Ingress', 'factory-hooks')}


def write_values(tmp_path: Path, values: Mapping[str, Any]) -> Path:
    path = tmp_path / 'values.yaml'
    path.write_text(yaml.safe_dump(dict(values)))
    return path


def test_the_test_values_hold_the_fixture_workspace() -> None:
    """k8s A9: D35: the test values' workspace is the fixture workspace's files, as the factory reads them."""
    assert WORKSPACE_VALUES['repos'] == tomllib.loads((FIXTURE_CONF / 'repos.toml').read_text())['repos']
    assert {'mcpServers': WORKSPACE_VALUES['mcpServers']} == json.loads((FIXTURE_CONF / 'mcp-servers.json').read_text())
    assert WORKSPACE_VALUES['rules'] == (FIXTURE_CONF / 'workspace.md').read_text()
    assert WORKSPACE_VALUES['playbooks'] == sorted(path.name for path in (FIXTURE_CONF / 'playbooks').iterdir())


def test_the_rendered_workspace_reads_back_as_the_values(rendered: list[dict[str, Any]], tmp_path: Path) -> None:
    """k8s A9: D35: factory-conf's repos.toml, read by `repos.load_repos`, and its mcp-servers.json, read as
    `select_mcp_servers` reads it, equal the values; its workspace.md is `rules`."""
    data = by_kind(rendered, 'ConfigMap')['factory-conf']['data']
    assert set(data) == set(CONF_KEYS)
    tables = WORKSPACE_VALUES['repos']
    assert tomllib.loads(data['repos.toml']) == {'repos': tables}
    assert repos.load_repos(data['repos.toml']) == (
        {name: table['url'] for name, table in tables.items()},
        {name: tuple(table.get('context', ())) for name, table in tables.items()},
        {name: tuple(table.get('mcp_servers', ())) for name, table in tables.items()},
    )
    catalog = tmp_path / 'mcp-servers.json'
    catalog.write_text(data['mcp-servers.json'])
    servers = WORKSPACE_VALUES['mcpServers']
    assert select_mcp_servers(tuple(servers), catalog) == {'mcpServers': servers}
    assert data['workspace.md'] == WORKSPACE_VALUES['rules']


def test_without_servers_or_rules_the_catalog_and_the_rules_are_empty(tmp_path: Path) -> None:
    """k8s A9: D35: without `mcpServers` the catalog is `{"mcpServers": {}}`, without `rules` workspace.md is empty,
    and without `playbooks` no playbook is mounted."""
    rendered = helm_template(write_values(tmp_path, MINIMAL))
    data = by_kind(rendered, 'ConfigMap')['factory-conf']['data']
    assert json.loads(data['mcp-servers.json']) == {'mcpServers': {}}
    assert data['workspace.md'] == ''
    for name in ('api', 'orchestrator'):
        spec = workloads(rendered)[name]['spec']['template']['spec']
        assert not [volume for volume in spec['volumes'] if 'playbook' in volume['name']], name


def claims(name: str) -> list[dict[str, Any]]:
    """A hostpath StatefulSet's claim templates, as a deployment's running objects have them: the claim `data`, R1's
    labels, R3's spec."""
    return [{'metadata': {'name': 'data', 'labels': {NAME: name, PART_OF: 'factory'}}, 'spec': CLAIM}]


def test_the_chart_keeps_the_running_objects_selectors_and_claims(rendered: list[dict[str, Any]]) -> None:
    """k8s A9: D35's takeover: the chart's objects, and each workload's selector, serviceName and claim templates,
    which Kubernetes doesn't let change, as a deployment's running objects have them, written out; R2: the starter's
    Role and RoleBinding."""
    assert {(item['kind'], item['metadata']['name']) for item in rendered} == set(OBJECTS)
    immutable = {
        'api': {'selector': {'matchLabels': {NAME: 'api'}}},
        'linear': {'selector': {'matchLabels': {NAME: 'linear'}}, 'serviceName': 'linear-pods'},
        'orchestrator': {'selector': {'matchLabels': {NAME: 'orchestrator'}}, 'serviceName': 'orchestrator-pods'},
        'starter': {'selector': {'matchLabels': {NAME: 'starter'}}, 'serviceName': 'starter-pods'},
        'postgres': {
            'selector': {'matchLabels': {NAME: 'postgres'}},
            'serviceName': 'postgres-pods',
            'volumeClaimTemplates': claims('postgres'),
        },
        'rabbitmq': {
            'selector': {'matchLabels': {NAME: 'rabbitmq'}},
            'serviceName': 'rabbitmq-pods',
            'volumeClaimTemplates': claims('rabbitmq'),
        },
    }
    fields = ('selector', 'serviceName', 'volumeClaimTemplates')
    found = {
        name: {field: workload['spec'][field] for field in fields if field in workload['spec']}
        for name, workload in workloads(rendered).items()
    }
    assert found == immutable
    assert by_kind(rendered, 'Role')['factory-starter']['rules'] == [
        {'apiGroups': ['batch'], 'resources': ['jobs'], 'verbs': ['create', 'get', 'list', 'delete']},
        {'apiGroups': [''], 'resources': ['pods', 'pods/log'], 'verbs': ['get', 'list']},
    ]
    binding = by_kind(rendered, 'RoleBinding')['factory-starter']
    assert binding['roleRef'] == {'apiGroup': 'rbac.authorization.k8s.io', 'kind': 'Role', 'name': 'factory-starter'}
    assert binding['subjects'] == [{'kind': 'ServiceAccount', 'name': 'factory-starter', 'namespace': 'factory'}]


def test_the_checksum_annotations(rendered: list[dict[str, Any]]) -> None:
    """k8s A9: D35: api, orchestrator and linear carry the checksum of the rendered repos.toml, api and orchestrator
    the playbooks' checksum, the starter the checksum of the rendered workers' template; no other pod an annotation."""
    configmaps = by_kind(rendered, 'ConfigMap')

    def sha256(text: str) -> str:
        return hashlib.sha256(text.encode()).hexdigest()

    workspace = {'checksum/repos.toml': sha256(configmaps['factory-conf']['data']['repos.toml'])}
    playbooks = {'checksum/playbooks': WORKSPACE_VALUES['playbooksChecksum']}
    expected = {
        'api': workspace | playbooks,
        'orchestrator': workspace | playbooks,
        'linear': workspace,
        'starter': {'checksum/worker-job.yaml': sha256(template_text(rendered))},
    }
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
        (without('workspace.repos'), 'workspace.repos is required'),
        (MINIMAL | {'workspace': {'repos': {}}}, 'workspace.repos is required'),
        (without('image.repository'), 'image.repository is required'),
        (without('image.tag'), 'image.tag is required'),
        (ingress('hooks', host='factory-hooks') | LINEAR_ON, 'ingress.hooks.className is required'),
        (ingress('hooks', className='tailscale') | LINEAR_ON, 'ingress.hooks.host is required'),
        (ingress('api', host='factory-api'), 'ingress.api.className is required'),
        (ingress('api', className='tailscale'), 'ingress.api.host is required'),
        (MINIMAL | {'serviceAccount': {'enabled': True, 'name': ''}}, 'serviceAccount.name is required'),
    ],
    ids=[
        'no-repos',
        'empty-repos',
        'no-repository',
        'no-tag',
        'hooks-class',
        'hooks-host',
        'api-class',
        'api-host',
        'sa-name',
    ],
)
def test_a_missing_value_fails_the_render_naming_it(tmp_path: Path, values: dict[str, Any], named: str) -> None:
    """k8s A9: D35's required values: the workspace's repos, the image, an enabled Ingress's class and host, an enabled
    ServiceAccount's name."""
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
    D36."""
    rendered = helm_template(EXAMPLE_VALUES)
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
