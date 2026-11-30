"""The factory on k8s (docs/specs/k8s.md A1 to A9): what `kubectl kustomize` renders of k8s/base through the test's
overlay (D33's list, its ConfigMaps from the fixture workspace, D34), and what `helm template` renders of the chart
charts/factory/ with the test values (D35), each shared check run on both renders, checked directly; the Dockerfile and
.gitlab-ci.yml; k8s_secrets against a fake `kubectl`. Nothing reaches a cluster."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import posixpath
import re
import subprocess
import sys
import tomllib
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest
import yaml

from shibui_runtime.factory import k8s_secrets
from shibui_runtime.factory import repos
from shibui_runtime.factory.envfile import parse_env
from shibui_runtime.factory.orchestrator import main as orchestrator_main
from shibui_runtime.factory.starter import main as starter_main
from shibui_runtime.factory.starter.k8s import load_template
from shibui_runtime.factory.worker.command import select_mcp_servers

ROOT = Path(__file__).resolve().parents[1]
OVERLAY = ROOT / 'tests' / 'fixtures' / 'factory' / 'k8s-overlay'
FIXTURE_CONF = ROOT / 'tests' / 'fixtures' / 'factory' / 'conf'  # the fixture workspace the overlay's ConfigMaps hold
CHART = ROOT / 'charts' / 'factory'
CHART_VALUES = (
    ROOT / 'tests' / 'fixtures' / 'factory' / 'chart-values.yaml'
)  # the fixture workspace and x500's settings
EXAMPLE_VALUES = ROOT / 'examples' / 'values.yaml'
NAME = 'app.kubernetes.io/name'
PART_OF = 'app.kubernetes.io/part-of'
RUNTIME_IMAGE = 'registry.matheplus.ninja/stock2market/runtime'
DEPLOYED = f'{RUNTIME_IMAGE}:unset'  # the overlay's tag (D33)
WORKER = 'factory-worker'
WORKLOADS = ('rabbitmq', 'postgres', 'api', 'orchestrator', 'linear', 'starter')
SINGLETONS = ('orchestrator', 'linear', 'starter')  # D23
TINI = ['tini', '--']  # D18
REF = re.compile(r'\$\(([A-Za-z_][A-Za-z0-9_]*)\)')  # k8s's $(X)
ALL = '(all of it)'  # a Secret taken by envFrom
MOUNTED = '(mounted)'  # a Secret mounted as files

# R3's table and A2
KINDS = dict.fromkeys(WORKLOADS, 'StatefulSet') | {'api': 'Deployment'}
RUNTIME = ('api', 'orchestrator', 'linear', 'starter')  # on the runtime image, each its module's entrypoint (R5)
IMAGES = {'rabbitmq': 'rabbitmq:4-management', 'postgres': 'postgres:16'}  # R5
CLAIMED = {'rabbitmq': '/var/lib/rabbitmq', 'postgres': '/var/lib/postgresql/data'}  # D13, R3's table: the data's path
SERVED = ('rabbitmq', 'postgres', 'api', 'linear')  # a ClusterIP Service of the name
READY_ON_PORT = ('api', 'linear')  # D24
READY_ON_FILE = {'orchestrator': orchestrator_main.READY_FILE, 'starter': starter_main.READY_FILE}  # D29
CLAIM = {'accessModes': ['ReadWriteOnce'], 'resources': {'requests': {'storage': '5Gi'}}}  # D13
WORKER2 = {'kubernetes.io/hostname': 'worker2'}
# worker R24, k8s R4
WORKER_ENV = {
    'AMQP_URL': 'amqp://factory-worker:factory-worker@rabbitmq/',
    'FACTORY_POOL': 'default',
    'AWS_REGION': 'eu-central-1',
}
# D33, D34: where the code reads the workspace's files with FACTORY_CONF_DIR unset, and the two ConfigMaps' keys
CONF = repos.DEFAULT_CONF_DIR.as_posix()
WORKSPACE_KEYS = ('repos.toml',)  # factory-workspace's
CONF_KEYS = ('repos.toml', 'mcp-servers.json', 'workspace.md')  # factory-conf's
PLAYBOOK = 'sample'  # the test overlay's playbook, the fixture workspace's

# R10
RABBITMQ_PASSWORD = ('factory-env', 'FACTORY_RABBITMQ_PASSWORD')
POSTGRES_PASSWORD = ('factory-env', 'FACTORY_POSTGRES_PASSWORD')
API_TOKEN = ('factory-env', 'FACTORY_API_TOKEN')
# inputs R2, D3: the bucket and the workers' credentials, by key, and nothing else of the workers' Secret
API_S3 = {('factory-env-docker', key) for key in ('FACTORY_S3_BUCKET', 'AWS_ACCESS_KEY_ID', 'AWS_SECRET_ACCESS_KEY')}
SECRETS = {
    'rabbitmq': {RABBITMQ_PASSWORD},
    'postgres': {POSTGRES_PASSWORD},
    'api': {RABBITMQ_PASSWORD, POSTGRES_PASSWORD, API_TOKEN, *API_S3},
    'orchestrator': {RABBITMQ_PASSWORD, POSTGRES_PASSWORD, ('factory-env-docker-file', MOUNTED)},
    'linear': {POSTGRES_PASSWORD, API_TOKEN, ('factory-env-linear', ALL)},
    'starter': {RABBITMQ_PASSWORD},
    WORKER: {('factory-env-docker', ALL)},
}


@pytest.fixture(scope='module')
def kustomized() -> list[dict[str, Any]]:
    """`kubectl kustomize` of k8s/base through the test's overlay, once (A7: it renders offline); its generators read
    the fixture workspace outside the overlay's directory, which kustomize's default load restrictor refuses (D34)."""
    try:
        done = subprocess.run(  # noqa: S603 (the args are the test's)
            ['kubectl', 'kustomize', '--load-restrictor=LoadRestrictionsNone', str(OVERLAY)],  # noqa: S607 (from PATH)
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )
    except FileNotFoundError:
        pytest.fail(
            "kubectl is not on PATH: these tests render k8s/base through the test's overlay with `kubectl kustomize`"
            ' (k8s A7)'
        )
    assert done.returncode == 0, (
        f"`kubectl kustomize` of k8s/base through the test's overlay exited {done.returncode}: {done.stderr}"
    )
    return [document for document in yaml.safe_load_all(done.stdout) if document is not None]


def helm(*args: str) -> subprocess.CompletedProcess[str]:
    """`helm` from PATH with the args; without it the test fails naming helm (A9, as A7 for kubectl)."""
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
def charted() -> list[dict[str, Any]]:
    """The chart rendered with the test values, once (A9, D35)."""
    return helm_template(CHART_VALUES)


@pytest.fixture(scope='module', params=['kustomized', 'charted'])
def rendered(request: pytest.FixtureRequest) -> list[dict[str, Any]]:
    """Each render a shared check runs on: k8s/base through the test's overlay, and the chart with the test values,
    which give x500's settings as the overlay does (D35)."""
    return request.getfixturevalue(request.param)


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
    """The Secrets a pod references, with the key or how: by key, all of it (envFrom), mounted."""
    refs = set()
    for container in spec['containers'] + spec.get('initContainers', []):
        for item in container.get('env', []):
            source = item.get('valueFrom', {})
            assert set(source) <= {'secretKeyRef'}, item['name']
            if 'secretKeyRef' in source:
                refs.add((source['secretKeyRef']['name'], source['secretKeyRef']['key']))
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


def test_the_namespaces_default_account_mounts_no_token(kustomized: list[dict[str, Any]]) -> None:
    """k8s A1: R2, D8, in k8s/base; the chart holds no namespace and no `default` (D35): `make -C k8s secrets` sets it
    (A8)."""
    assert by_kind(kustomized, 'ServiceAccount')['default']['automountServiceAccountToken'] is False


# --- A2: R3, R1, R6, R10 ---


def test_every_object_carries_r1s_labels(rendered: list[dict[str, Any]]) -> None:
    """k8s A2: R1's two labels on every object, its name label a workload's or `factory`, each namespaced one in
    `factory`; no Job (R4) and no Secret (R9) among them. The Ingresses are A5's."""
    found = set()
    for item in rendered:
        metadata = item['metadata']
        key = (item['kind'], metadata['name'])
        assert key not in found, key
        found.add(key)
        assert metadata['labels'] == {NAME: metadata['labels'].get(NAME), PART_OF: 'factory'}, key
        assert metadata['labels'][NAME] in {*WORKLOADS, 'factory'}, key
        if item['kind'] != 'Namespace':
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

    # the claims, on worker2 by the overlay (D13), the orchestrator's .env.docker, the starter's template (R4); the
    # mounts under the conf directory are D34's files and the overlay's playbooks (D33), which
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
        assert spec['nodeSelector'] == WORKER2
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
    """k8s A2: the variables a requirement makes load-bearing, by name (contracts R5a, starter R9a, D17, R10,
    orchestrator R23, linear R45); the other variables' values go unchecked."""
    env = {name: k8s_env(only_container(pod)) for name, pod in pods(rendered).items()}
    for variable in ('RABBITMQ_SERVER_ADDITIONAL_ERL_ARGS', 'RABBITMQ_CTL_ERL_ARGS'):
        assert env['rabbitmq'][variable].startswith('-setcookie $(FACTORY_RABBITMQ_PASSWORD)'), variable
    assert env['starter']['FACTORY_WORKER_AMQP_URL'] == env[WORKER]['AMQP_URL']
    assert env['starter']['FACTORY_STARTER_MAX_CONTAINERS'] == '4'
    assert 'FACTORY_STARTER_BACKEND' not in env['starter']  # k8s D30: the starter has one backend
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
    """k8s A3: R4; worker R24, R25, D25; starter R12's check of the template."""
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
    assert k8s_env(container) == WORKER_ENV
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


def test_the_bases_worker_job_configmap_is_its_file(kustomized: list[dict[str, Any]]) -> None:
    """k8s A3: R4, k8s/base/worker-job.yaml as the ConfigMap's data."""
    assert template_text(kustomized) == (ROOT / 'k8s' / 'base' / 'worker-job.yaml').read_text()


# --- A2, A3: R3, R4, D34; A7: D33 ---


def test_the_workspaces_files_are_mounted_at_their_paths(kustomized: list[dict[str, Any]]) -> None:
    """k8s A2, A3: R3, R4, D34; A7: D33: factory-workspace's repos.toml and the overlay's playbook in the base."""
    configmaps = by_kind(kustomized, 'ConfigMap')
    [workspace] = [name for name in configmaps if name.startswith('factory-workspace-')]
    [playbook] = [name for name in configmaps if name.startswith(f'factory-playbook-{PLAYBOOK}-')]
    assert_conf_mounts(kustomized, workspace, playbook)


def test_the_charts_workspace_files_are_mounted_at_their_paths(charted: list[dict[str, Any]]) -> None:
    """k8s A9: D35, R3, R4: factory-conf's repos.toml and the playbook of `workspace.playbooks` in the chart."""
    assert_conf_mounts(charted, 'factory-conf', f'factory-playbook-{PLAYBOOK}')


def assert_conf_mounts(rendered: list[dict[str, Any]], workspace: str, playbook: str) -> None:
    """The mounts under the conf directory (D34, D35): `workspace`'s repos.toml in api, orchestrator and linear, the
    playbook's ConfigMap as its folder in api and orchestrator, factory-conf's three files in the workers; each
    read-only, from a ConfigMap volume that isn't optional, and none at the directory or at playbooks/."""
    assert 'factory-conf' in by_kind(rendered, 'ConfigMap')

    def files(configmap: str, keys: tuple[str, ...]) -> dict[str, tuple[str, str | None]]:
        return {f'{CONF}/{key}': (configmap, key) for key in keys}

    playbooks = {f'{CONF}/playbooks/{PLAYBOOK}': (playbook, None)}
    expected = {
        'api': files(workspace, WORKSPACE_KEYS) | playbooks,
        'orchestrator': files(workspace, WORKSPACE_KEYS) | playbooks,
        'linear': files(workspace, WORKSPACE_KEYS),
        WORKER: files('factory-conf', CONF_KEYS),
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
    """R5: kubectl from the Kubernetes apt repository of v1.36, the cluster's minor version (kubectl supports one minor
    version of skew); D18: `tini`, the first process on k8s, installed with the other apt packages."""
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
    """k8s A4: R5, D9, D10, D33; A9: D35: the four runtime workloads and the worker on the runtime image, RabbitMQ and
    Postgres on theirs; the overlay's tag `unset`, the test values' too, nowhere but as the four runtime workloads'
    image."""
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


def test_the_base_names_the_image_without_a_tag() -> None:
    """k8s A4: R5, D33: an overlay's `images:` sets the tag."""
    base = [
        document
        for path in sorted((ROOT / 'k8s' / 'base').glob('*.yaml'))
        for document in yaml.safe_load_all(path.read_text())
        if document is not None and document.get('kind') in ('Deployment', 'StatefulSet')
    ]
    images = sorted(document['spec']['template']['spec']['containers'][0]['image'] for document in base)
    assert images == sorted([RUNTIME_IMAGE] * len(RUNTIME) + list(IMAGES.values()))  # untagged in the base


def test_ci_pushes_and_deploys_only_master() -> None:
    """k8s A4: R5's CI, D9, D33."""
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
    """k8s A5: R7, R8, D6."""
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
    """k8s A6: R10, and no Secret in k8s/ or in the chart (R9, D35); docker/.env, the admin password's file, stays out
    of the image (contracts R5a)."""
    for name, pod in pods(rendered).items():
        assert secret_refs(pod['spec']) == SECRETS[name], name
    for path in [*(ROOT / 'k8s').rglob('*'), *CHART.rglob('*')]:
        if path.is_file():
            text = path.read_text()
            assert not re.search(r'^\s*kind:\s*Secret\s*$', text, re.MULTILINE), path
            assert 'secretGenerator' not in text, path
    assert 'docker/.env*' in (ROOT / '.dockerignore').read_text().splitlines()


# --- A7: R1, D13, D33, D34 ---


def test_the_overlay_supplies_d33s_list_and_nothing_else(kustomized: list[dict[str, Any]]) -> None:
    """k8s A7: R1, D13, D33, D34."""
    overlay = yaml.safe_load((OVERLAY / 'kustomization.yaml').read_text())
    assert set(overlay) == {
        'apiVersion',
        'kind',
        'namespace',
        'resources',
        'images',
        'generatorOptions',
        'configMapGenerator',
        'patches',
    }
    assert overlay['namespace'] == 'factory'
    assert overlay['resources'] == ['../../../../k8s/base']
    assert overlay['images'] == [{'name': RUNTIME_IMAGE, 'newTag': 'unset'}]
    assert overlay['generatorOptions'] == {'labels': {PART_OF: 'factory', NAME: 'factory'}}  # R1's labels test
    sample = sorted((FIXTURE_CONF / 'playbooks' / PLAYBOOK).iterdir())
    assert overlay['configMapGenerator'] == [
        {'name': 'factory-workspace', 'files': [f'../conf/{key}' for key in WORKSPACE_KEYS]},
        {
            'name': 'factory-conf',
            'files': [f'../conf/{key}' for key in CONF_KEYS],
            'options': {'disableNameSuffixHash': True},
        },
        {'name': f'factory-playbook-{PLAYBOOK}', 'files': [f'../conf/playbooks/{PLAYBOOK}/{p.name}' for p in sample]},
    ]
    assert all(set(patch) == {'patch'} for patch in overlay['patches'])
    patches = [yaml.safe_load(patch['patch']) for patch in overlay['patches']]
    pinned = {'spec': {'template': {'spec': {'nodeSelector': WORKER2}}}}  # D13
    expected = [
        {'apiVersion': 'apps/v1', 'kind': 'StatefulSet', 'metadata': {'name': name}, **pinned}
        for name in ('postgres', 'rabbitmq')
    ]
    for kind, name, patch in zip(('Deployment', 'StatefulSet'), ('api', 'orchestrator'), patches[2:], strict=True):
        volume = patch['spec']['template']['spec']['volumes'][0]['name']
        mount = {'name': volume, 'mountPath': f'{CONF}/playbooks/{PLAYBOOK}', 'readOnly': True}
        spec = {
            'containers': [{'name': name, 'volumeMounts': [mount]}],
            'volumes': [{'name': volume, 'configMap': {'name': f'factory-playbook-{PLAYBOOK}'}}],
        }
        expected.append(
            {'apiVersion': 'apps/v1', 'kind': kind, 'metadata': {'name': name}, 'spec': {'template': {'spec': spec}}}
        )
    assert patches == expected

    configmaps = by_kind(kustomized, 'ConfigMap')
    [workspace] = [name for name in configmaps if name.startswith('factory-workspace-')]
    [playbook] = [name for name in configmaps if name.startswith(f'factory-playbook-{PLAYBOOK}-')]
    assert set(configmaps) == {'factory-worker-job', workspace, 'factory-conf', playbook}
    assert configmaps[workspace]['data'] == {key: (FIXTURE_CONF / key).read_text() for key in WORKSPACE_KEYS}
    assert configmaps['factory-conf']['data'] == {key: (FIXTURE_CONF / key).read_text() for key in CONF_KEYS}
    assert configmaps[playbook]['data'] == {path.name: path.read_text() for path in sample}


def test_the_base_names_no_node() -> None:
    """k8s A7: R1, D13."""
    for path in sorted((ROOT / 'k8s' / 'base').iterdir()):
        assert not re.search(r'^\s*nodeSelector:', path.read_text(), re.MULTILINE), path


# --- A9: D35, the chart ---

WORKSPACE_VALUES = yaml.safe_load(CHART_VALUES.read_text())['workspace']
MINIMAL = {'image': {'repository': RUNTIME_IMAGE, 'tag': 'unset'}, 'workspace': {'repos': {'alpha': {'url': 'u'}}}}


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


def test_the_rendered_workspace_reads_back_as_the_values(charted: list[dict[str, Any]], tmp_path: Path) -> None:
    """k8s A9: D35: factory-conf's repos.toml, read by `repos.load_repos`, and its mcp-servers.json, read as
    `select_mcp_servers` reads it, equal the values; its workspace.md is `rules`."""
    data = by_kind(charted, 'ConfigMap')['factory-conf']['data']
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


def test_the_charts_objects_keep_the_bases_names_selectors_and_claims(
    kustomized: list[dict[str, Any]], charted: list[dict[str, Any]]
) -> None:
    """k8s A9: D35: the chart renders the base's objects, with their kinds and names, selectors, serviceNames and
    claim templates, but the namespace, its `default` ServiceAccount and the overlay's ConfigMaps (factory-workspace,
    the playbook's); its Services, the starter's account, Role and binding, and with x500's settings its Ingresses
    are the base's."""
    base = {(item['kind'], item['metadata']['name']): item for item in kustomized}
    chart = {(item['kind'], item['metadata']['name']): item for item in charted}
    configmaps = by_kind(kustomized, 'ConfigMap')
    [workspace] = [name for name in configmaps if name.startswith('factory-workspace-')]
    [playbook] = [name for name in configmaps if name.startswith(f'factory-playbook-{PLAYBOOK}-')]
    only_base = {
        ('Namespace', 'factory'),
        ('ServiceAccount', 'default'),
        ('ConfigMap', workspace),
        ('ConfigMap', playbook),
    }
    assert set(base) - set(chart) == only_base
    assert set(chart) - set(base) == set()
    for key, item in chart.items():
        kind = key[0]
        if kind in ('Deployment', 'StatefulSet'):
            for field in ('selector', 'serviceName', 'volumeClaimTemplates'):
                assert item['spec'].get(field) == base[key]['spec'].get(field), (key, field)
        elif kind != 'ConfigMap':
            assert item == base[key], key


def test_the_checksum_annotations(charted: list[dict[str, Any]]) -> None:
    """k8s A9: D35: api, orchestrator and linear carry the checksum of the rendered repos.toml, api and orchestrator
    the playbooks' checksum, the starter the checksum of the rendered workers' template; no other pod an annotation."""
    configmaps = by_kind(charted, 'ConfigMap')

    def sha256(text: str) -> str:
        return hashlib.sha256(text.encode()).hexdigest()

    workspace = {'checksum/repos.toml': sha256(configmaps['factory-conf']['data']['repos.toml'])}
    playbooks = {'checksum/playbooks': WORKSPACE_VALUES['playbooksChecksum']}
    expected = {
        'api': workspace | playbooks,
        'orchestrator': workspace | playbooks,
        'linear': workspace,
        'starter': {'checksum/worker-job.yaml': sha256(template_text(charted))},
    }
    for name, workload in workloads(charted).items():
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
        (ingress('hooks', host='factory-hooks'), 'ingress.hooks.className is required'),
        (ingress('hooks', className='tailscale'), 'ingress.hooks.host is required'),
        (ingress('api', host='factory-api'), 'ingress.api.className is required'),
        (ingress('api', className='tailscale'), 'ingress.api.host is required'),
    ],
    ids=['no-repos', 'empty-repos', 'no-repository', 'no-tag', 'hooks-class', 'hooks-host', 'api-class', 'api-host'],
)
def test_a_missing_value_fails_the_render_naming_it(tmp_path: Path, values: dict[str, Any], named: str) -> None:
    """k8s A9: D35's required values: the workspace's repos, the image, an enabled Ingress's class and host."""
    done = helm('template', 'factory', str(CHART), '-n', 'factory', '-f', str(write_values(tmp_path, values)))
    assert done.returncode != 0
    assert named in done.stderr, done.stderr


def test_helm_lint_passes_with_the_test_values() -> None:
    """k8s A9: D35."""
    done = helm('lint', str(CHART), '-f', str(CHART_VALUES))
    assert done.returncode == 0, done.stdout + done.stderr


def test_the_example_values_render() -> None:
    """k8s A9: D35: examples/values.yaml renders; without `orchestrator.linearKeys` FACTORY_LINEAR_KEYS is left out, and
    without the Ingresses enabled there is none."""
    rendered = helm_template(EXAMPLE_VALUES)
    assert 'FACTORY_LINEAR_KEYS' not in k8s_env(only_container(workloads(rendered)['orchestrator']['spec']['template']))
    assert not by_kind(rendered, 'Ingress')


def test_without_helm_the_charts_tests_fail_naming_it(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """k8s A9, as A7 for kubectl."""
    monkeypatch.setenv('PATH', str(tmp_path / 'nothing'))
    with pytest.raises(pytest.fail.Exception, match='helm is not on PATH'):
        helm('version')


# --- A8: R9, D31, k8s_secrets with a fake kubectl ---

DOCKER_ENV = {
    'GITHUB_TOKEN': 'v-docker-github-31f7',
    'GITLAB_TOKEN': 'v-docker-gitlab-82c1',
    'CLAUDE_CODE_OAUTH_TOKEN': 'v-docker-claude-5e09',
    'FACTORY_S3_BUCKET': 'v-docker-bucket-d4a2',
    'AWS_ACCESS_KEY_ID': 'v-docker-key-id-7b3e',
    'AWS_SECRET_ACCESS_KEY': 'v-docker-secret/key+9c6a',
    'X_EMAIL_PASSWORD': 'v-docker-email-0f18 with spaces',
    'EMPTY_ONE': '',
}
X500_ENV = {
    'AWS_ACCESS_KEY_ID': 'v-x500-key-id-6a2d',
    'FACTORY_S3_BUCKET': 'v-x500-bucket-1b8f',
    'AWS_SECRET_ACCESS_KEY': 'v-x500-secret/key+4e5c',
}
LINEAR_ENV = {
    'LINEAR_CLIENT_ID': 'v-linear-client-id-2c7b',
    'LINEAR_CLIENT_SECRET': 'v-linear-client-secret-8d1a',
    'LINEAR_WEBHOOK_SECRET': 'lin_wh_v-linear-webhook-3f6e',
    'LINEAR_OWNER_ID': 'v-linear-owner-9a0c',
}
DOTENV = {
    'FACTORY_RABBITMQ_PASSWORD': 'v-dotenv-rabbitmq-5d2b',
    'FACTORY_POSTGRES_PASSWORD': 'v-dotenv-postgres-1e9f',
    'FACTORY_API_TOKEN': 'v-dotenv-api-token-7c4a-0123456789abcdef',
    'OTHER_SETTING': 'v-dotenv-other-6b3d',
}
FACTORY_ENV = {name: DOTENV[name] for name in k8s_secrets.FACTORY_ENV_KEYS}
FILES = {'docker': '.env.docker', 'x500': '.env.x500', 'linear': '.env.linear', 'factory': 'docker/.env'}
SECRET_NAMES = ('factory-env-docker', 'factory-env-docker-file', 'factory-env-linear', 'factory-env')
APPLY = ['-n', 'factory', 'apply', '--server-side', '--field-manager=factory-k8s-secrets', '-f', '-']
# D31: a run's last line, as the decision gives it
RESTART_LINE = (
    'restart what reads the Secrets: kubectl --context {context} -n factory rollout restart deployment/api '
    'statefulset/orchestrator statefulset/linear statefulset/starter; after a new FACTORY_RABBITMQ_PASSWORD or '
    'FACTORY_POSTGRES_PASSWORD, set first in the running broker and database, statefulset/rabbitmq statefulset/postgres '
    'too (docs/RUNTIME.md, "The Secrets")'
)

FAKE_KUBECTL = r"""#!{python}
import base64, json, os, sys

state = os.environ['FAKE_KUBECTL_STATE']
args = sys.argv[1:]
stdin = sys.stdin.read()
with open(os.path.join(state, 'calls.jsonl'), 'a') as calls:
    calls.write(json.dumps({'args': args, 'stdin': stdin}) + '\n')


def load(name, default):
    try:
        with open(os.path.join(state, name)) as f:
            return json.load(f)
    except FileNotFoundError:
        return default


def save(name, value):
    with open(os.path.join(state, name), 'w') as f:
        json.dump(value, f)


control = load('control.json', {})
cluster = load('cluster.json', {'namespace': False, 'secrets': {}, 'accounts': {}})
if args[:2] != ['--context', control.get('context', 'microk8s')]:
    print('fake kubectl: not the context: %s' % args[:2], file=sys.stderr)
    sys.exit(2)
rest = args[2:]
namespace = None
if rest[:2] == ['-n', 'factory']:
    namespace, rest = 'factory', rest[2:]
called = 'apply ' + json.loads(stdin)['kind'] if rest[:1] == ['apply'] else ' '.join(rest[:2])
fail = control.get('fail', {}).get(called)
if fail:
    print(fail[1], file=sys.stderr)
    sys.exit(fail[0])
if rest == ['get', 'namespace', 'factory'] and namespace is None:
    if not cluster['namespace']:
        print('Error from server (NotFound): namespaces "factory" not found', file=sys.stderr)
        sys.exit(1)
    print('NAME      STATUS   AGE')
    print('factory   Active   3d')
elif rest == ['create', 'namespace', 'factory'] and namespace is None:
    cluster['namespace'] = True
    save('cluster.json', cluster)
    print('namespace/factory created')
elif rest == ['apply', '--server-side', '--field-manager=factory-k8s-secrets', '-f', '-'] and namespace == 'factory':
    if not cluster['namespace']:
        print('Error from server (NotFound): namespaces "factory" not found', file=sys.stderr)
        sys.exit(1)
    secret = json.loads(stdin)
    if secret['kind'] == 'ServiceAccount':
        cluster['accounts'][secret['metadata']['name']] = secret
        save('cluster.json', cluster)
        print('serviceaccount/%s serverside-applied' % secret['metadata']['name'])
        sys.exit(0)
    if secret['metadata']['name'] == control.get('fail_apply'):
        decoded = [base64.b64decode(value).decode() for value in secret['data'].values()]
        for text in [*control.get('echo', []), *decoded, stdin]:
            encoded = base64.b64encode(text.encode()).decode()
            for form in (text, encoded, json.dumps(text)[1:-1], json.dumps(text, ensure_ascii=False)[1:-1]):
                print(form)
                print(form, file=sys.stderr)
        print('Error from server (InternalError): etcdserver: request timed out', file=sys.stderr)
        sys.exit(1)
    cluster['secrets'][secret['metadata']['name']] = secret
    save('cluster.json', cluster)
    print('secret/%s serverside-applied' % secret['metadata']['name'])
else:
    print('fake kubectl: an unknown call: %s' % args, file=sys.stderr)
    sys.exit(2)
"""


class FakeKubectl:
    """`kubectl` on PATH, with a namespace, ServiceAccounts and Secrets of its own under `state` (outside the root),
    recording every call and its stdin; a call named in `fail` by its first two words (an apply by `apply` and the kind
    it was given) fails with a code and a message, and so does the apply of the Secret `fail_apply` names, which stores
    nothing and first writes every text of `echo`, each value of the Secret it was given and its stdin to stdout and
    stderr, as they are, in base64 and JSON-escaped (with and without `ensure_ascii`)."""

    def __init__(self, state: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.state = state
        (state / 'bin').mkdir(parents=True)
        kubectl = state / 'bin' / 'kubectl'
        kubectl.write_text(FAKE_KUBECTL.replace('{python}', sys.executable))
        kubectl.chmod(0o755)
        monkeypatch.setenv('PATH', f'{kubectl.parent}:{os.environ["PATH"]}')
        monkeypatch.setenv('FAKE_KUBECTL_STATE', str(state))

    def set(self, **control: Any) -> None:
        (self.state / 'control.json').write_text(json.dumps(control))

    def calls(self) -> list[dict[str, Any]]:
        path = self.state / 'calls.jsonl'
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []

    def forget_calls(self) -> None:
        (self.state / 'calls.jsonl').unlink(missing_ok=True)

    def cluster(self) -> dict[str, Any]:
        path = self.state / 'cluster.json'
        return json.loads(path.read_text()) if path.exists() else {'namespace': False, 'secrets': {}, 'accounts': {}}

    def secret(self, name: str) -> dict[str, Any]:
        return self.cluster()['secrets'][name]

    def data(self, name: str) -> dict[str, str]:
        """The Secret's values, decoded, in their order."""
        return {key: base64.b64decode(value).decode() for key, value in self.secret(name)['data'].items()}


def env_text(values: Mapping[str, str]) -> str:
    """An env file with a comment and a blank line before its variables."""
    return '\n'.join(['# made by the test', '', *(f'{name}={value}' for name, value in values.items())]) + '\n'


def write_files(root: Path, **files: str) -> None:
    for key, text in files.items():
        path = root / FILES[key]
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding='utf-8')
        path.chmod(0o600)


def snapshot(root: Path) -> dict[str, tuple[bytes, int]]:
    return {
        str(path.relative_to(root)): (path.read_bytes() if path.is_file() else b'', path.stat().st_mode)
        for path in sorted(root.rglob('*'))
    }


def b64(value: str) -> str:
    return base64.b64encode(value.encode()).decode()


def merged(docker: Mapping[str, str] = DOCKER_ENV, x500: Mapping[str, str] = X500_ENV) -> dict[str, str]:
    return {**docker, **x500}


class Secrets:
    """k8s_secrets.main in-process (so that coverage counts it), on a root of the test's own env files, against the
    fake; after every run: no value in its output (as it is, in base64 or JSON-escaped) or in kubectl's arguments, no
    call that would print or read a Secret's values, and no file written under the root."""

    def __init__(self, root: Path, fake: FakeKubectl, capsys: pytest.CaptureFixture[str]) -> None:
        self.root = root
        self.fake = fake
        self.capsys = capsys
        self.values: list[str] = []
        self.files(docker=DOCKER_ENV, x500=X500_ENV, linear=LINEAR_ENV, factory=DOTENV)

    def files(self, **files: Mapping[str, str]) -> None:
        for values in files.values():
            self.values += [value for value in values.values() if value]
        write_files(self.root, **{key: env_text(values) for key, values in files.items()})

    def text(self, key: str, text: str, *values: str) -> None:
        """A file of the given text, whose `values` must reach no output."""
        self.values += [value for value in values if value]
        write_files(self.root, **{key: text})

    def run(self, context: str = 'microk8s') -> tuple[int, str, str]:
        before = snapshot(self.root)
        code = k8s_secrets.main(['--env', 'x500', '--root', str(self.root), '--context', context])
        out, err = self.capsys.readouterr()
        assert snapshot(self.root) == before  # no file written
        for value in self.values:
            # as it is, as a Secret's manifest holds it, and JSON-escaped as kubectl may quote it
            for form in (value, b64(value), json.dumps(value)[1:-1], json.dumps(value, ensure_ascii=False)[1:-1]):
                assert form not in out, value
                assert form not in err, value
        for call in self.fake.calls():
            argv = ' '.join(call['args'])
            for value in self.values:
                assert value not in argv, value
            assert not re.search(r'-o ?(json|yaml)\b|\.data|describe|from-env-file|get secret', argv), argv
        return code, out, err


@pytest.fixture
def fake(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> FakeKubectl:
    return FakeKubectl(tmp_path / 'kubectl', monkeypatch)


@pytest.fixture
def secrets(tmp_path: Path, fake: FakeKubectl, capsys: pytest.CaptureFixture[str]) -> Secrets:
    root = tmp_path / 'root'
    root.mkdir()
    return Secrets(root, fake, capsys)


def test_the_first_run_makes_the_namespace_and_the_four_secrets(secrets: Secrets, fake: FakeKubectl) -> None:
    """k8s A8: R9, D31, the namespace made when missing, its `default` ServiceAccount applied with only
    automountServiceAccountToken: false (D8) before the four Secrets, applied server-side, x500's three variables in
    place of .env.docker's, factory-env exactly its three keys; each Secret labelled (R1) and without an annotation;
    then the fixed line, with the context given, naming R3's workloads."""
    code, out, err = secrets.run()
    assert code == 0, err
    calls = [call['args'][2:] for call in fake.calls()]
    assert calls == [['get', 'namespace', 'factory'], ['create', 'namespace', 'factory'], *[APPLY] * 5]
    assert [json.loads(call['stdin'])['kind'] for call in fake.calls()[2:]] == ['ServiceAccount'] + ['Secret'] * 4
    assert fake.cluster()['accounts'] == {
        'default': {
            'apiVersion': 'v1',
            'kind': 'ServiceAccount',
            'metadata': {'name': 'default', 'namespace': 'factory'},
            'automountServiceAccountToken': False,
        }
    }
    expected = merged()
    assert list(expected) == list(DOCKER_ENV)  # in place, in .env.docker's order
    assert fake.data('factory-env-docker') == expected
    assert list(fake.data('factory-env-docker-file')) == ['.env.docker']
    file = fake.data('factory-env-docker-file')['.env.docker']
    assert file == ''.join(f'{name}={value}\n' for name, value in expected.items())
    assert parse_env(file) == expected  # as the orchestrator reads it (orchestrator R40)
    assert fake.data('factory-env-linear') == LINEAR_ENV
    assert fake.data('factory-env') == FACTORY_ENV
    for name in SECRET_NAMES:
        secret = fake.secret(name)
        assert secret['type'] == 'Opaque'
        assert secret['metadata'] == {'name': name, 'namespace': 'factory', 'labels': {PART_OF: 'factory'}}
    assert out.splitlines() == ['made the namespace factory', RESTART_LINE.format(context='microk8s')]
    named = {f'{kind}/{name}' for kind, name in re.findall(r'\b(deployment|statefulset)/([a-z]+)', out)}
    assert named == {f'{KINDS[name].lower()}/{name}' for name in WORKLOADS}


def test_a_second_run_keeps_the_namespace_and_applies_again(secrets: Secrets, fake: FakeKubectl) -> None:
    """k8s A8: R9, D31: no change detected or reported; the namespace kept, the `default` ServiceAccount and the four
    Secrets applied again, and the same fixed line."""
    secrets.run()
    before = fake.cluster()
    fake.forget_calls()
    code, out, err = secrets.run()
    assert code == 0, err
    assert [call['args'][2:] for call in fake.calls()] == [['get', 'namespace', 'factory'], *[APPLY] * 5]
    assert json.loads(fake.calls()[1]['stdin'])['kind'] == 'ServiceAccount'
    assert out.splitlines() == [RESTART_LINE.format(context='microk8s')]
    assert fake.cluster() == before


def test_x500s_variables_are_appended_when_env_docker_lacks_one(secrets: Secrets, fake: FakeKubectl) -> None:
    """k8s A8: R9, D15: .env.x500's variables in place of .env.docker's where it has them, else after its own."""
    docker = {name: value for name, value in DOCKER_ENV.items() if name != 'AWS_SECRET_ACCESS_KEY'}
    secrets.files(docker=docker)
    code, _, err = secrets.run()
    assert code == 0, err
    expected = merged(docker)
    assert list(expected)[-1] == 'AWS_SECRET_ACCESS_KEY'
    assert list(fake.data('factory-env-docker').items()) == list(expected.items())
    assert fake.data('factory-env-docker-file')['.env.docker'] == ''.join(f'{n}={v}\n' for n, v in expected.items())


def test_a_name_given_twice_takes_its_last_value(secrets: Secrets, fake: FakeKubectl) -> None:
    """k8s A8: R9, as envfile.parse_env reads it: the last value, in the first one's place."""
    again = 'v-docker-github-again-4d2e'
    secrets.text('docker', env_text(DOCKER_ENV) + f'GITHUB_TOKEN={again}\n', again)
    code, _, err = secrets.run()
    assert code == 0, err
    data = fake.data('factory-env-docker')
    assert next(iter(data.items())) == ('GITHUB_TOKEN', again)
    assert list(data) == list(merged())


BREAK = 'a line break other than \\n'
# the line breaks str.splitlines() splits on, but \n and \r (R9)
LINE_BREAKS = ('\x0b', '\x0c', '\x1c', '\x1d', '\x1e', '\x85', '\N{LINE SEPARATOR}', '\N{PARAGRAPH SEPARATOR}')
REFUSED_LINES = [
    ("REFUSED_SQ='v-refused-quote-1a'", 'a quote in its value'),
    ('REFUSED_DQ="v-refused-quote-2b"', 'a quote in its value'),
    ('export REFUSED_EXPORT=v-refused-export-3c', '`export` is not allowed'),
    ('REFUSED_HASH=v-refused-hash-4d # a comment', 'a # in its value'),
    ('REFUSED_HASH2=v-refused-hash-5e#x', 'a # in its value'),
    ('REFUSED_DOLLAR=v-refused-$dollar-6f', 'a $ in its value'),
    ('REFUSED_TRAIL=v-refused-trail-7a ', 'white space at the start or the end of its value'),
    ('REFUSED_TAB=v-refused-tab-8b\t', 'white space at the start or the end of its value'),
    ('REFUSED_LEAD= v-refused-lead-9c', 'white space at the start or the end of its value'),
    ('REFUSED_SPACED = v-refused-spaced-1e', 'not NAME=value'),
    ('  REFUSED_INDENT=v-refused-indent-2f', 'not NAME=value'),
    ('9REFUSED=v-refused-digit-3a', 'not NAME=value'),
    ('v-refused-no-equals-4b', 'not NAME=value'),
    # the line breaks str.splitlines() splits on, which envfile.parse_env uses, but \n: a CRLF line's \r among them
    ('REFUSED_CR=v-refused-cr-0d\r', BREAK),
    *((f'REFUSED_BREAK=v-refused-before-5c{mark}v-refused-after-6d', BREAK) for mark in LINE_BREAKS),
    ('# a comment\x0bREFUSED_AFTER_COMMENT=v-refused-after-comment-7e', BREAK),
    ('\x0c', BREAK),
]


@pytest.mark.parametrize('key', list(FILES))
@pytest.mark.parametrize(('line', 'problem'), REFUSED_LINES)
def test_a_line_kubectl_would_read_otherwise_is_refused(
    secrets: Secrets, fake: FakeKubectl, key: str, line: str, problem: str
) -> None:
    """k8s A8: R9's check of every line, before any kubectl call: the file and the line's number, never the line's
    text, its name or its value."""
    values = {'docker': DOCKER_ENV, 'x500': X500_ENV, 'linear': LINEAR_ENV, 'factory': DOTENV}[key]
    text = env_text(values) + line + '\n'
    number = text.count('\n')
    name, _, value = line.strip().removeprefix('export ').partition('=')
    words = value.strip().strip('\'"').split()
    secrets.text(key, text, line.strip(), name.strip(), value.strip(), value.strip().strip('\'"'), *words[:1])
    code, out, err = secrets.run()
    assert code == 1
    assert not out
    assert f'{FILES[key]}: line {number}: {problem}' in err
    assert fake.calls() == []


def test_the_line_breaks_are_the_ones_parse_env_splits_on() -> None:
    """k8s A8: R9."""
    for mark in LINE_BREAKS:
        assert f'a{mark}b'.splitlines() == ['a', 'b'], repr(mark)
    assert parse_env('# a comment\x0bNAME=value\n') == {'NAME': 'value'}


def test_indented_comments_and_lines_of_white_space_pass(secrets: Secrets, fake: FakeKubectl) -> None:
    """k8s A8: R9's whole-line comments, indented too, as envfile.parse_env reads them and kubectl does, and
    blank lines of white space."""
    commented = 'v-commented-out-4c1d'
    text = '  # indented\n\t# after a tab\n \t \n' + env_text(LINEAR_ENV) + f'   #  NOT_A_VARIABLE={commented}\n'
    secrets.text('linear', text, commented)
    code, _, err = secrets.run()
    assert code == 0, err
    assert fake.data('factory-env-linear') == LINEAR_ENV == parse_env(text)


def test_every_refused_line_of_every_file_is_named(secrets: Secrets, fake: FakeKubectl) -> None:
    """k8s A8: R9, all the problems at once, and a file that isn't UTF-8 refused whole, by its name."""
    secrets.text('docker', env_text(DOCKER_ENV) + "A_QUOTED='v-quoted-7e3a'\n", 'v-quoted-7e3a')
    (secrets.root / '.env.linear').write_bytes(b'LINEAR_A=v-linear-a-5f2c\nLINEAR_B=\xff\xfe\n')
    secrets.values.append('v-linear-a-5f2c')
    code, _, err = secrets.run()
    assert code == 1
    assert err.splitlines()[1:] == [
        f'.env.docker: line {len(DOCKER_ENV) + 3}: a quote in its value',
        '.env.linear: not UTF-8',
    ]
    assert fake.calls() == []


@pytest.mark.parametrize(
    ('change', 'message'),
    [
        ({'x500': None}, '.env.x500 is missing'),
        ({'docker': None}, '.env.docker is missing'),
        ({'linear': None}, '.env.linear is missing'),
        ({'factory': None}, 'docker/.env is missing'),
        ({'x500': {**X500_ENV, 'GITHUB_TOKEN': 'v-x500-extra-5d1c'}}, '.env.x500: holds a variable other than'),
        (
            {'x500': {'FACTORY_S3_BUCKET': 'v-a-1b2c', 'AWS_ACCESS_KEY_ID': 'v-a-3d4e'}},
            '.env.x500: AWS_SECRET_ACCESS_KEY',
        ),
        ({'x500': {**X500_ENV, 'AWS_ACCESS_KEY_ID': ''}}, '.env.x500: AWS_ACCESS_KEY_ID is missing or empty'),
        ({'factory': {'FACTORY_RABBITMQ_PASSWORD': 'v-b-1c2d', 'FACTORY_API_TOKEN': 'v-b-3e4f'}}, 'FACTORY_POSTGRES'),
        ({'factory': {**DOTENV, 'FACTORY_API_TOKEN': ''}}, 'docker/.env: FACTORY_API_TOKEN is missing or empty'),
    ],
)
def test_a_missing_file_or_variable_is_refused(
    secrets: Secrets, fake: FakeKubectl, change: dict[str, dict[str, str] | None], message: str
) -> None:
    """k8s A8: R9, .env.x500 missing, with another variable or without one of its three; docker/.env without one of
    its three, named; any of the four files missing. Before any kubectl call."""
    for key, values in change.items():
        if values is None:
            (secrets.root / FILES[key]).unlink()
        else:
            secrets.files(**{key: values})
    code, out, err = secrets.run()
    assert code == 1
    assert not out
    assert message in err
    assert fake.calls() == []


def test_an_env_other_than_x500_is_refused_by_k8s_secrets(secrets: Secrets, fake: FakeKubectl) -> None:
    """k8s A8: R9, R11: the overlays it knows."""
    with pytest.raises(SystemExit) as exited:
        k8s_secrets.main(['--env', 'prod', '--root', str(secrets.root), '--context', 'microk8s'])
    assert exited.value.code == 2
    assert fake.calls() == []


UNAUTHORIZED = 'error: You must be logged in to the server (Unauthorized)'


@pytest.mark.parametrize(
    ('call', 'named', 'shown'),
    [
        ('get namespace', '`kubectl --context microk8s get namespace factory` exited 1:', True),
        ('create namespace', '`kubectl --context microk8s create namespace factory` exited 1:', True),
        ('apply ServiceAccount', 'the ServiceAccount default: its apply exited 1:', True),
        ('apply Secret', 'factory-env-docker: its apply exited 1', False),
    ],
)
def test_a_failing_call_stops_and_names_it(
    secrets: Secrets, fake: FakeKubectl, call: str, named: str, shown: bool
) -> None:
    """k8s A8: R9, a call that fails otherwise than with NotFound stops the target, naming the call, or what an apply
    applies, and its exit code; kubectl's stderr only for the probe, create namespace and the ServiceAccount's apply,
    after which no Secret is applied."""
    fake.set(fail={call: [1, UNAUTHORIZED]})
    code, out, err = secrets.run()
    assert code == 1
    assert not out
    assert err.splitlines()[:2] == ['k8s secrets: stopped:', named]
    assert (UNAUTHORIZED in err) == shown
    assert not fake.cluster()['secrets']


# kubectl 1.36.6's stderr for a server that answers 401 and for an unknown context, as it wrote them (Nov 11 2026)
KLOG_401 = (
    'E1111 10:48:36.669501     196 memcache.go:265] "Unhandled Error" err="couldn\'t get current server API group list:'
    ' the server has asked for the client to provide credentials"'
)
LOGGED_IN = 'error: You must be logged in to the server (the server has asked for the client to provide credentials)'
NO_CONTEXT = 'Error in configuration: context was not found for specified context: nope'
REFUSED = (
    'E1111 10:02:02.871137     209 memcache.go:265] "Unhandled Error" err="couldn\'t get current server API group'
    ' list"\nThe connection to the server 127.0.0.1:16443 was refused - did you specify the right host or port?'
)
MIXED = 'v-\xe9&<>\x01\x7f\b\U0001f511\\-41'  # non-ASCII, HTML's three, control characters, astral


# a blank first line, indented lines and spaces at its end, all kept (only trailing newlines are dropped)
INDENTED = f'\n  {NO_CONTEXT}\n\t{LOGGED_IN}  '


@pytest.mark.parametrize(
    'stderr',
    [NO_CONTEXT, '\n'.join([KLOG_401] * 5 + [LOGGED_IN]), REFUSED, INDENTED, ''],
    ids=['context', 'logged-in', 'refused', 'indented', 'empty'],
)
def test_a_failing_probe_shows_its_stderr_and_calls_nothing_else(
    secrets: Secrets, fake: FakeKubectl, stderr: str
) -> None:
    """k8s A8: R9's probe: its call, its exit code and its stderr in full, every line of it, and no other call."""
    fake.set(fail={'get namespace': [1, stderr]})
    code, out, err = secrets.run()
    assert code == 1
    assert not out
    named = '`kubectl --context microk8s get namespace factory` exited 1'
    shown = f'{named}:\n{stderr}' if stderr else f'{named}: nothing on stderr'
    assert err == f'k8s secrets: stopped:\n{shown}\n'
    assert [call['args'][2:] for call in fake.calls()] == [['get', 'namespace', 'factory']]


def test_a_failing_create_namespace_shows_its_stderr(secrets: Secrets, fake: FakeKubectl) -> None:
    """k8s A8: R9, create namespace as the probe: its call, its exit code and its stderr in full, and no other call
    after it."""
    forbidden = (
        'Error from server (Forbidden): namespaces is forbidden: User "u" cannot create resource "namespaces"\n'
        'a second line'
    )
    fake.set(fail={'create namespace': [1, forbidden]})
    code, out, err = secrets.run()
    assert code == 1
    assert not out
    named = '`kubectl --context microk8s create namespace factory` exited 1'
    assert err == f'k8s secrets: stopped:\n{named}:\n{forbidden}\n'
    calls = [call['args'][2:] for call in fake.calls()]
    assert calls == [['get', 'namespace', 'factory'], ['create', 'namespace', 'factory']]


@pytest.mark.parametrize('failed', SECRET_NAMES)
def test_a_failing_apply_shows_no_value(secrets: Secrets, fake: FakeKubectl, failed: str) -> None:
    """k8s A8: R9, a failed apply whose kubectl writes every value, the Secret it was given and its stdin to stdout and
    stderr, as they are, in base64 and JSON-escaped: only the Secret's name and the exit code, and no apply after it."""
    secrets.text('docker', env_text({**DOCKER_ENV, 'MIXED': MIXED}), MIXED)
    fake.set(fail_apply=failed, echo=secrets.values)
    code, out, err = secrets.run()
    assert code == 1
    assert not out
    assert err.splitlines() == ['k8s secrets: stopped:', f'{failed}: its apply exited 1']
    assert 'etcdserver' not in err
    assert 'apiVersion' not in err
    applied = [json.loads(call['stdin']) for call in fake.calls() if 'apply' in call['args']]
    names = [manifest['metadata']['name'] for manifest in applied if manifest['kind'] == 'Secret']
    assert names == list(SECRET_NAMES[: SECRET_NAMES.index(failed) + 1])


def test_an_apply_that_does_not_end_names_its_secret(
    secrets: Secrets, fake: FakeKubectl, monkeypatch: pytest.MonkeyPatch
) -> None:
    """k8s A8: R9, an apply that doesn't end within its timeout: only the Secret and the timeout."""
    real = subprocess.run

    def timing_out(command: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        if 'apply' in command and json.loads(kwargs['input'])['metadata']['name'] == 'factory-env-linear':
            raise subprocess.TimeoutExpired(command, kwargs['timeout'])
        return real(command, **kwargs)

    monkeypatch.setattr(k8s_secrets.subprocess, 'run', timing_out)
    code, out, err = secrets.run()
    assert code == 1
    assert not out
    assert err.splitlines() == ['k8s secrets: stopped:', 'factory-env-linear: its apply did not end within 60 s']
    assert set(fake.cluster()['secrets']) == {'factory-env-docker', 'factory-env-docker-file'}


def test_the_context_is_the_one_given(secrets: Secrets, fake: FakeKubectl) -> None:
    """k8s A8: R9's K8S_CONTEXT, every call with it, and the fixed line naming it (D31)."""
    fake.set(context='other')
    code, out, err = secrets.run(context='other')
    assert code == 0, err
    assert {tuple(call['args'][:2]) for call in fake.calls()} == {('--context', 'other')}
    assert out.splitlines()[-1] == RESTART_LINE.format(context='other')


def test_without_kubectl_it_stops(secrets: Secrets, monkeypatch: pytest.MonkeyPatch) -> None:
    """k8s A8: R9, kubectl named when it isn't on PATH."""
    monkeypatch.setenv('PATH', str(secrets.root / 'nothing'))
    code, _, err = secrets.run()
    assert code == 1
    assert 'kubectl is not on PATH' in err
