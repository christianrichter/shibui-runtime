"""The factory on k8s (docs/specs/k8s.md A1 to A8): what `kubectl kustomize k8s/x500` renders, read against
docker/docker-compose.yml as R3 reads it; the Dockerfile and .gitlab-ci.yml; k8s/Makefile's recipes as `make -n`
prints them, run with stub commands; k8s_secrets against a fake `kubectl`. Nothing reaches a cluster."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import posixpath
import re
import subprocess
import sys
from collections.abc import Mapping
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest
import yaml

from shibui_runtime.factory import k8s_secrets
from shibui_runtime.factory.envfile import parse_env
from shibui_runtime.factory.starter.k8s import load_template

ROOT = Path(__file__).resolve().parents[1]
NAME = 'app.kubernetes.io/name'
PART_OF = 'app.kubernetes.io/part-of'
RUNTIME_IMAGE = 'registry.matheplus.ninja/stock2market/runtime'
DEPLOYED = f'{RUNTIME_IMAGE}:unset'  # the committed overlay's tag (R11)
WORKER = 'factory-worker'
WORKLOADS = ('rabbitmq', 'postgres', 'api', 'orchestrator', 'linear', 'starter')
SINGLETONS = ('orchestrator', 'linear', 'starter')  # D23
TINI = ['tini', '--']  # D18
REF = re.compile(r'\$\(([A-Za-z_][A-Za-z0-9_]*)\)')  # k8s's $(X)
INTERPOLATION = re.compile(r'\$\{([A-Za-z_][A-Za-z0-9_]*)[^}]*\}')  # Compose's ${X…}
ALL = '(all of it)'  # a Secret taken by envFrom
MOUNTED = '(mounted)'  # a Secret mounted as files

# R3's table: the kinds, and the k8s side of the differences A2 checks
KINDS = dict.fromkeys(WORKLOADS, 'StatefulSet') | {'api': 'Deployment'}
STARTER_COMPOSE_ONLY = ('FACTORY_COMPOSE_FILE',)  # "The starter's settings"
STARTER_K8S_ONLY = {
    'FACTORY_STARTER_BACKEND': 'k8s',
    'FACTORY_K8S_JOB_TEMPLATE': '/home/richter/factory/k8s/worker-job.yaml',
    'FACTORY_STARTER_MAX_CONTAINERS': '4',  # D17
}
READY_ON_PORT = {'api': 8000, 'linear': 8010}  # "Readiness" (D24)
CLAIM = {'accessModes': ['ReadWriteOnce'], 'resources': {'requests': {'storage': '5Gi'}}}  # "The volumes" (D13)
WORKER2 = {'kubernetes.io/hostname': 'worker2'}
ENV_FILES = {'../.env.linear': 'factory-env-linear', '../.env.docker': 'factory-env-docker'}  # "Credentials" (R9)
# every key of a Compose service, and what reads it: A2 itself, or the row of R3's table it is a difference of
COMPOSE_KEYS = {
    'image': 'A4; "The image"',
    'container_name': 'D12: the workloads and Services take the services names',
    'hostname': '"RabbitMQ\'s node"',
    'ports': 'the Services; "Published ports"',
    'environment': 'A2',
    'env_file': '"Credentials"',
    'volumes': '"The volumes", "The orchestrator\'s .env.docker", "The starter\'s settings"',
    'networks': '"The workers\' reach"',
    'healthcheck': '"Readiness"',
    'restart': '"Start order": k8s restarts a pod that exits',
    'entrypoint': 'A2',
    'init': '"The first process"',
    'depends_on': '"Start order"',
    'group_add': '"The starter\'s settings"',
    'profiles': '"Starting workers"',
    'cap_drop': 'A3',
}

# R6
RESOURCES = {
    WORKER: {'requests': {'cpu': '500m', 'memory': '1Gi'}, 'limits': {'cpu': '2', 'memory': '2Gi'}},
    'rabbitmq': {'requests': {'cpu': '100m', 'memory': '256Mi'}, 'limits': {'memory': '1Gi'}},
    'postgres': {'requests': {'cpu': '100m', 'memory': '256Mi'}, 'limits': {'memory': '1Gi'}},
    'api': {'requests': {'cpu': '100m', 'memory': '128Mi'}, 'limits': {'memory': '512Mi'}},
    'orchestrator': {'requests': {'cpu': '100m', 'memory': '256Mi'}, 'limits': {'memory': '1Gi'}},
    'linear': {'requests': {'cpu': '50m', 'memory': '128Mi'}, 'limits': {'memory': '512Mi'}},
    'starter': {'requests': {'cpu': '50m', 'memory': '128Mi'}, 'limits': {'memory': '512Mi'}},
}

# R10
RABBITMQ_PASSWORD = ('factory-env', 'FACTORY_RABBITMQ_PASSWORD')
POSTGRES_PASSWORD = ('factory-env', 'FACTORY_POSTGRES_PASSWORD')
API_TOKEN = ('factory-env', 'FACTORY_API_TOKEN')
SECRETS = {
    'rabbitmq': {RABBITMQ_PASSWORD},
    'postgres': {POSTGRES_PASSWORD},
    'api': {RABBITMQ_PASSWORD, POSTGRES_PASSWORD, API_TOKEN},
    'orchestrator': {RABBITMQ_PASSWORD, POSTGRES_PASSWORD, ('factory-env-docker-file', MOUNTED)},
    'linear': {POSTGRES_PASSWORD, API_TOKEN, ('factory-env-linear', ALL)},
    'starter': {RABBITMQ_PASSWORD},
    WORKER: {('factory-env-docker', ALL)},
}

# every object rendered, with its app.kubernetes.io/name (R1): nothing else, no Job (R4), no Secret (R9), no other
# Ingress (R8)
OBJECTS = {
    ('Namespace', 'factory'): 'factory',
    ('ServiceAccount', 'default'): 'factory',
    ('ServiceAccount', 'factory-starter'): 'starter',
    ('Role', 'factory-starter'): 'starter',
    ('RoleBinding', 'factory-starter'): 'starter',
    ('ConfigMap', 'factory-worker-job'): 'starter',
    ('StatefulSet', 'rabbitmq'): 'rabbitmq',
    ('Service', 'rabbitmq'): 'rabbitmq',
    ('Service', 'rabbitmq-pods'): 'rabbitmq',
    ('StatefulSet', 'postgres'): 'postgres',
    ('Service', 'postgres'): 'postgres',
    ('Service', 'postgres-pods'): 'postgres',
    ('Deployment', 'api'): 'api',
    ('Service', 'api'): 'api',
    ('StatefulSet', 'orchestrator'): 'orchestrator',
    ('Service', 'orchestrator-pods'): 'orchestrator',
    ('StatefulSet', 'linear'): 'linear',
    ('Service', 'linear'): 'linear',
    ('Service', 'linear-pods'): 'linear',
    ('StatefulSet', 'starter'): 'starter',
    ('Service', 'starter-pods'): 'starter',
    ('Ingress', 'factory-hooks'): 'linear',
    ('Ingress', 'factory-api'): 'api',
}


@pytest.fixture(scope='module')
def rendered() -> list[dict[str, Any]]:
    """`kubectl kustomize k8s/x500`, once (A7: it renders offline)."""
    try:
        done = subprocess.run(  # noqa: S603 (the args are the test's)
            ['kubectl', 'kustomize', str(ROOT / 'k8s' / 'x500')],  # noqa: S607 (kubectl from PATH)
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )
    except FileNotFoundError:
        pytest.fail('kubectl is not on PATH: these tests render k8s/x500 with `kubectl kustomize` (k8s A7)')
    assert done.returncode == 0, f'`kubectl kustomize k8s/x500` exited {done.returncode}: {done.stderr}'
    return [document for document in yaml.safe_load_all(done.stdout) if document is not None]


def compose() -> dict[str, Any]:
    return yaml.safe_load((ROOT / 'docker' / 'docker-compose.yml').read_text())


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


def compose_env(service: dict[str, Any]) -> dict[str, str]:
    """A service's variables, Compose's `${X…}` read as the variable X, written `$(X)` (R3)."""
    pairs = (item.split('=', 1) for item in service.get('environment', []))
    return {name: INTERPOLATION.sub(r'$(\1)', value) for name, value in pairs}


def k8s_env(container: dict[str, Any]) -> dict[str, str]:
    """A container's variables, a `secretKeyRef` of key X read as `$(X)` (R3, R10)."""
    env = {}
    for item in container.get('env', []):
        if 'valueFrom' in item:
            env[item['name']] = f'$({item["valueFrom"]["secretKeyRef"]["key"]})'
        else:
            env[item['name']] = str(item['value'])
    return env


def seconds(duration: str) -> int:
    assert re.fullmatch(r'\d+s', duration), duration
    return int(duration[:-1])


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
    accounts = by_kind(rendered, 'ServiceAccount')
    assert accounts['default']['automountServiceAccountToken'] is False
    assert by_kind(rendered, 'Role')['factory-starter']['rules'] == [
        {'apiGroups': ['batch'], 'resources': ['jobs'], 'verbs': ['create', 'get', 'list', 'delete']},
        {'apiGroups': [''], 'resources': ['pods', 'pods/log'], 'verbs': ['get', 'list']},
    ]
    binding = by_kind(rendered, 'RoleBinding')['factory-starter']
    assert binding['roleRef'] == {'apiGroup': 'rbac.authorization.k8s.io', 'kind': 'Role', 'name': 'factory-starter'}
    assert binding['subjects'] == [{'kind': 'ServiceAccount', 'name': 'factory-starter', 'namespace': 'factory'}]


# --- A2: R3, R1, R6, R10 ---


def test_every_object_carries_r1s_labels(rendered: list[dict[str, Any]]) -> None:
    """k8s A2: R1's labels on every object, no Job among them (R4); and nothing but these objects (R8, R9), each
    namespaced one in `factory`."""
    found = {}
    for item in rendered:
        metadata = item['metadata']
        key = (item['kind'], metadata['name'])
        assert key not in found, key
        found[key] = metadata['labels'].get(NAME)
        assert metadata['labels'] == {NAME: found[key], PART_OF: 'factory'}, key
        if item['kind'] != 'Namespace':
            assert metadata['namespace'] == 'factory', key
    assert found == OBJECTS


def test_pods_claims_and_selectors_carry_only_their_workloads_name(rendered: list[dict[str, Any]]) -> None:
    """k8s A2: R1's labels on every pod and claim; the selectors take only app.kubernetes.io/name."""
    for name, workload in workloads(rendered).items():
        assert workload['spec']['selector'] == {'matchLabels': {NAME: name}}
        assert workload['spec']['template']['metadata']['labels'] == {NAME: name, PART_OF: 'factory'}
        for claim in workload['spec'].get('volumeClaimTemplates', []):
            assert claim['metadata']['labels'] == {NAME: name, PART_OF: 'factory'}
    for name, service in by_kind(rendered, 'Service').items():
        assert service['spec']['selector'] == {NAME: OBJECTS[('Service', name)]}


@pytest.mark.parametrize('name', WORKLOADS)
def test_each_workload_is_its_compose_service(rendered: list[dict[str, Any]], name: str) -> None:
    """k8s A2: R3 (D2), with the differences R3 lists and each one's k8s side; D13, D18, D23, D24; R6; R10's
    variables."""
    service = compose()['services'][name]
    workload = workloads(rendered)[name]
    pod = workload['spec']['template']
    spec = pod['spec']
    container = only_container(pod)
    assert set(service) <= set(COMPOSE_KEYS), set(service) - set(COMPOSE_KEYS)
    assert container['name'] == name
    assert workload['kind'] == KINDS[name]
    assert workload['spec']['replicas'] == 1

    # the entrypoint, through `tini --` exactly where Compose has init: true (D18)
    if 'entrypoint' in service:
        assert container['command'] == (TINI if service.get('init') else []) + service['entrypoint']
    else:
        assert not service.get('init')
        assert 'command' not in container
    assert 'args' not in container

    # the variables and their values, and the Secret's variables they use (R10); the starter's own (R3)
    expected = compose_env(service)
    for value in list(expected.values()):
        for variable in REF.findall(value):
            expected.setdefault(variable, f'$({variable})')
    if name == 'starter':
        for variable in STARTER_COMPOSE_ONLY:
            del expected[variable]
        expected |= STARTER_K8S_ONLY
    assert k8s_env(container) == expected
    env_files = service.get('env_file', [])
    env_files = [env_files] if isinstance(env_files, str) else env_files
    assert container.get('envFrom', []) == [{'secretRef': {'name': ENV_FILES[file]}} for file in env_files]

    # readiness: Compose's checks, but the port for api and linear (D24); no liveness probe
    assert 'livenessProbe' not in container
    assert 'startupProbe' not in container
    check = service.get('healthcheck')
    timing = {}
    if check:
        timing = {
            'periodSeconds': seconds(check['interval']),
            'timeoutSeconds': seconds(check['timeout']),
            'failureThreshold': check['retries'],
        }
    if name in READY_ON_PORT:
        assert container['readinessProbe'] == {'tcpSocket': {'port': READY_ON_PORT[name]}} | timing
    elif check:
        test = check['test']
        command = test[1:] if test[0] == 'CMD' else test[1].split()
        delay = {'initialDelaySeconds': seconds(check['start_period'])} if 'start_period' in check else {}
        assert container['readinessProbe'] == {'exec': {'command': command}} | timing | delay
    else:
        assert 'readinessProbe' not in container

    # the volumes (D13), the orchestrator's .env.docker, the starter's template (R4)
    mounts = {mount['mountPath']: mount for mount in container.get('volumeMounts', [])}
    volumes = {volume['name']: volume for volume in spec.get('volumes', [])}
    claims = {claim['metadata']['name']: claim for claim in workload['spec'].get('volumeClaimTemplates', [])}
    if name in ('rabbitmq', 'postgres'):
        [volume] = service['volumes']
        [mount] = mounts.values()
        assert mount['mountPath'] == volume.split(':')[1]
        assert set(claims) == {mount['name']}
        assert claims[mount['name']]['spec'] == CLAIM
        assert spec['nodeSelector'] == WORKER2
        assert not volumes
    else:
        assert not claims
        assert 'nodeSelector' not in spec
    if name == 'orchestrator':
        [volume] = service['volumes']
        source, target, mode = volume.split(':')
        assert (source, mode) == ('../.env.docker', 'ro')
        assert target == expected['FACTORY_ENV_FILE']
        [mount] = mounts.values()
        assert mount == {'name': mount['name'], 'mountPath': target, 'subPath': '.env.docker', 'readOnly': True}
        assert volumes == {mount['name']: {'name': mount['name'], 'secret': {'secretName': 'factory-env-docker-file'}}}
    if name == 'starter':
        [mount] = mounts.values()
        assert mount['readOnly'] is True
        assert volumes == {mount['name']: {'name': mount['name'], 'configMap': {'name': 'factory-worker-job'}}}
        [key] = by_kind(rendered, 'ConfigMap')['factory-worker-job']['data']
        assert posixpath.join(mount['mountPath'], key) == k8s_env(container)['FACTORY_K8S_JOB_TEMPLATE']
    if name in ('api', 'linear'):
        assert not mounts
        assert not volumes

    # the Services of the name, Compose's ports, and the headless one of each StatefulSet; the kinds (D23)
    services = by_kind(rendered, 'Service')
    ports = sorted(int(str(port).rsplit(':', 1)[1]) for port in service.get('ports', []))
    if ports:
        own = services[name]['spec']
        assert set(own) == {'selector', 'ports'}  # a ClusterIP Service
        assert sorted(port['port'] for port in own['ports']) == ports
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
        assert workload['spec']['strategy'] == {'type': 'Recreate'}
        assert f'{name}-pods' not in services

    # RabbitMQ's node is rabbit@rabbitmq-0, the pod's name (R3); nothing published on a node (R3, R8)
    assert ('hostname' in service) == (name == 'rabbitmq')
    assert 'hostname' not in spec
    assert 'subdomain' not in spec
    assert not spec.get('hostNetwork')
    assert all('hostPort' not in port for port in container.get('ports', []))

    assert container['resources'] == RESOURCES[name]  # R6


def test_only_the_compose_services_r3_names_run(rendered: list[dict[str, Any]]) -> None:
    """k8s A2: R3's workloads, and the worker's template (R4); no rabbitscout (D19)."""
    assert set(compose()['services']) == {*WORKLOADS, WORKER, 'rabbitscout'}
    assert set(workloads(rendered)) == set(WORKLOADS)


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
    assert text == (ROOT / 'k8s' / 'base' / 'worker-job.yaml').read_text()
    job = yaml.safe_load(text)
    assert (job['apiVersion'], job['kind']) == ('batch/v1', 'Job')
    assert job['metadata'] == {'labels': {NAME: WORKER, PART_OF: 'factory'}}  # the starter names it (starter R14)
    assert job['spec']['template']['metadata'] == {'labels': {NAME: WORKER, PART_OF: 'factory'}}
    assert job['spec']['backoffLimit'] == 0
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
    worker = compose()['services'][WORKER]
    assert container['name'] == WORKER
    assert 'image' not in container  # the starter's own (starter R13, D10)
    assert worker['init'] is True
    assert container['command'] == [*TINI, *worker['entrypoint']]
    assert worker['env_file'] == '../.env.docker'
    assert container['envFrom'] == [{'secretRef': {'name': 'factory-env-docker'}}]
    assert k8s_env(container) == compose_env(worker)
    assert compose_env(worker) == {
        'AMQP_URL': 'amqp://factory-worker:factory-worker@rabbitmq/',
        'FACTORY_POOL': 'default',
        'AWS_REGION': 'eu-central-1',
    }
    assert 'DATABASE_URL' not in text
    assert 'secretKeyRef' not in text
    assert 'factory-env-linear' not in text
    assert not re.search(r'name: factory-env$', text, re.MULTILINE)
    assert worker['cap_drop'] == ['NET_RAW']
    assert container['securityContext'] == {'capabilities': {'drop': ['NET_RAW']}}
    assert container['resources'] == RESOURCES[WORKER]
    assert 'volumes' not in spec
    assert 'volumeMounts' not in container
    path = tmp_path / 'worker-job.yaml'
    path.write_text(text)
    assert load_template(str(path)) == job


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
    assert 'v1.32' not in dockerfile


def test_every_runtime_container_runs_the_deployed_tag(rendered: list[dict[str, Any]]) -> None:
    """k8s A4: R5, D9, D10."""
    services = compose()['services']
    for name, pod in pods(rendered).items():
        container = only_container(pod)
        image = services[name]['image']
        if image == 'shibui-runtime':
            assert container.get('image') == (None if name == WORKER else DEPLOYED), name
            assert container['imagePullPolicy'] == 'IfNotPresent', name
        else:
            assert container['image'] == image, name
            assert 'imagePullPolicy' not in container, name
    base = [
        document
        for path in sorted((ROOT / 'k8s' / 'base').glob('*.yaml'))
        for document in yaml.safe_load_all(path.read_text())
        if document is not None and document.get('kind') in ('Deployment', 'StatefulSet')
    ]
    images = sorted(document['spec']['template']['spec']['containers'][0]['image'] for document in base)
    assert images == sorted([RUNTIME_IMAGE] * 4 + ['rabbitmq:4-management', 'postgres:16'])  # untagged in the base
    overlay = yaml.safe_load((ROOT / 'k8s' / 'x500' / 'kustomization.yaml').read_text())
    assert overlay['namespace'] == 'factory'
    assert overlay['resources'] == ['../base']
    assert overlay['images'] == [{'name': RUNTIME_IMAGE, 'newTag': 'unset'}]


def test_ci_pushes_and_deploys_only_master() -> None:
    """k8s A4: R5's CI, D9."""
    ci = yaml.safe_load((ROOT / '.gitlab-ci.yml').read_text())
    assert ci['stages'] == ['test', 'build', 'upload', 'release', 'deploy']
    assert not {'only', 'except', 'rules'} & set(ci['build'])  # every branch builds
    assert ci['upload']['only'] == ['master']
    assert not {'except', 'rules'} & set(ci['upload'])
    assert ci['upload-prod']['only'] == ['tags']
    assert ci['release']['only'] == ['tags']
    assert ci['version']['when'] == 'manual'
    [kubeconfig] = [line for line in ci['.common']['before_script'] if 'K8S_CONFIG' in line]
    assert 'base64 -d' in kubeconfig
    assert kubeconfig.endswith('> /kubeconfig')
    assert ci['deploy-k8s'] == {
        'extends': '.common',
        'stage': 'deploy',
        'environment': 'x500',
        'resource_group': 'x500',
        'rules': [{'if': '$CI_COMMIT_BRANCH == "master" && $K8S_CONFIG'}],
        'script': ['make -C k8s apply env=x500'],
    }
    jobs = {name: job for name, job in ci.items() if isinstance(job, dict)}
    assert [name for name, job in jobs.items() if job.get('extends') == '.common'] == ['deploy-k8s']
    assert [name for name, job in jobs.items() if 'K8S_CONFIG' in json.dumps(job)] == ['.common', 'deploy-k8s']


# --- A5: R7, R8 ---


def test_the_two_ingresses_and_nothing_published(rendered: list[dict[str, Any]]) -> None:
    """k8s A5: R7, R8, D6."""
    ingresses = by_kind(rendered, 'Ingress')
    assert set(ingresses) == {'factory-hooks', 'factory-api'}
    hooks = ingresses['factory-hooks']
    assert hooks['metadata']['annotations'] == {'tailscale.com/funnel': 'true'}
    path = {
        'path': '/hooks/linear',
        'pathType': 'Prefix',
        'backend': {'service': {'name': 'linear', 'port': {'number': 8010}}},
    }
    assert hooks['spec'] == {
        'ingressClassName': 'tailscale',
        'tls': [{'hosts': ['factory-hooks']}],
        'rules': [{'http': {'paths': [path]}}],
    }
    api = ingresses['factory-api']
    assert 'annotations' not in api['metadata']
    assert api['spec'] == {
        'ingressClassName': 'tailscale',
        'tls': [{'hosts': ['factory-api']}],
        'defaultBackend': {'service': {'name': 'api', 'port': {'number': 8000}}},
    }
    for name, service in by_kind(rendered, 'Service').items():
        assert service['spec'].get('type', 'ClusterIP') == 'ClusterIP', name
        assert all('nodePort' not in port for port in service['spec'].get('ports', [])), name


# --- A6: R9, R10 ---


def test_each_pod_gets_r10s_secrets_and_no_other(rendered: list[dict[str, Any]]) -> None:
    """k8s A6: R10, and no Secret in k8s/ (R9)."""
    for name, pod in pods(rendered).items():
        assert secret_refs(pod['spec']) == SECRETS[name], name
    for path in (ROOT / 'k8s').rglob('*'):
        if path.is_file():
            text = path.read_text()
            assert not re.search(r'^\s*kind:\s*Secret\s*$', text, re.MULTILINE), path
            assert 'secretGenerator' not in text, path


# --- A7: R1, R11 ---

MEDIA_TYPES = (
    'application/vnd.docker.distribution.manifest.v2+json',
    'application/vnd.docker.distribution.manifest.list.v2+json',
    'application/vnd.oci.image.manifest.v1+json',
    'application/vnd.oci.image.index.v1+json',
)
TAG = '0a1b2c3d'
ROLLOUT = (
    'deployment/api',
    'statefulset/rabbitmq',
    'statefulset/postgres',
    'statefulset/orchestrator',
    'statefulset/linear',
    'statefulset/starter',
)


def make(*args: str, **env: str) -> subprocess.CompletedProcess[str]:
    """`make -n` of k8s/Makefile, in an environment of PATH and HOME alone (no CI, no MAKEFLAGS) and `env`."""
    return subprocess.run(  # noqa: S603 (the args are the test's)
        ['make', '-n', '--no-print-directory', '-C', str(ROOT / 'k8s'), *args],  # noqa: S607 (make from PATH)
        env={'PATH': os.environ['PATH'], 'HOME': str(Path.home()), **env},
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )


def recipe(target: str, **env: str) -> list[str]:
    done = make(target, 'env=x500', f'version={TAG}', **env)
    assert done.returncode == 0, done.stderr
    return done.stdout.splitlines()


def in_order(text: str, parts: Sequence[str]) -> bool:
    at = 0
    for part in parts:
        found = text.find(part, at)
        if found < 0:
            return False
        at = found + len(part)
    return True


def test_the_default_version_is_the_top_makefiles_commit_hash() -> None:
    """k8s A7: R11's `version`, R5's COMMIT_HASH; the overlays it knows; bash with pipefail for the recipes' pipes."""
    makefile = (ROOT / 'k8s' / 'Makefile').read_text()
    [default] = re.findall(r'^version \?= (.*)$', makefile, re.MULTILINE)
    [commit_hash] = re.findall(r'^COMMIT_HASH = (.*)$', (ROOT / 'Makefile').read_text(), re.MULTILINE)
    assert default == commit_hash == '$(shell git describe --match=NeVeRmAtCh --always --abbrev=8)'
    assert re.search(r'^SUPPORTED_ENVS = x500$', makefile, re.MULTILINE)
    assert re.search(r'^SHELL = /bin/bash$', makefile, re.MULTILINE)
    assert re.search(r'^\.SHELLFLAGS = -o pipefail -c$', makefile, re.MULTILINE)
    described = subprocess.run(
        ['git', 'describe', '--match=NeVeRmAtCh', '--always', '--abbrev=8'],  # noqa: S607 (git from PATH)
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    done = make('apply', 'env=x500')
    assert done.returncode == 0, done.stderr
    assert f'/manifests/{described} ||' in done.stdout


@pytest.mark.parametrize('target', ['apply', 'dry-run', 'test', 'secrets'])
@pytest.mark.parametrize('env', ['prod', '', 'x500 prod'])
def test_an_env_other_than_x500_is_refused(target: str, env: str) -> None:
    """k8s A7: R11, `env` must be x500; even `make -n` runs and prints nothing."""
    done = make(target, f'env={env}', f'version={TAG}')
    assert done.returncode != 0
    assert 'is not an environment this Makefile knows: env=x500' in done.stderr
    assert not done.stdout.strip()


def test_apply_checks_the_tag_applies_puts_the_file_back_and_waits() -> None:
    """k8s A7: R11's `apply`, on tp2 with the context."""
    check, deploy, rollout = recipe('apply')
    command, refusal = check.split(' || ', 1)
    assert command.startswith('curl -fsSI -o /dev/null ')
    assert f"-H 'Accept: {', '.join(MEDIA_TYPES)}'" in command
    assert command.endswith(f' https://registry.matheplus.ninja/v2/stock2market/runtime/manifests/{TAG}')
    assert f'stock2market/runtime:{TAG}' in refusal
    assert 'version=<tag>' in refusal
    assert refusal.endswith('exit 1; }')
    assert in_order(
        deploy,
        [
            'status=0;',
            f'(cd x500 && kustomize edit set image {RUNTIME_IMAGE}={RUNTIME_IMAGE}:{TAG})',
            ' && kustomize build x500 | kubectl --context microk8s apply -f - || status=$?;',
            ' git checkout -- x500/kustomization.yaml ',
            'exit $status',
        ],
    )
    assert in_order(rollout, ['deadline=$(( $(date +%s) + 300 ));', f'for workload in {" ".join(ROLLOUT)};'])
    assert 'kubectl --context microk8s -n factory rollout status $workload --timeout=${left}s || exit 1;' in rollout


def test_ci_uses_the_kubeconfig_and_tp2_a_context() -> None:
    """k8s A7: R11, with --kubeconfig=/kubeconfig in CI (R5's .common) and K8S_CONTEXT, default microk8s, on tp2."""
    lines = recipe('apply', CI='true')
    assert ' kubectl --kubeconfig=/kubeconfig apply -f - ' in lines[1]
    assert 'kubectl --kubeconfig=/kubeconfig -n factory rollout status ' in lines[2]
    assert '--context' not in '\n'.join(lines)
    lines = recipe('apply', K8S_CONTEXT='other')
    assert ' kubectl --context other apply -f - ' in lines[1]
    assert 'kubectl --context other -n factory rollout status ' in lines[2]


def test_dry_run_test_and_secrets() -> None:
    """k8s A7: R11's other targets."""
    check, deploy = recipe('dry-run')
    assert check == recipe('apply')[0]
    assert in_order(
        deploy,
        [
            f'(cd x500 && kustomize edit set image {RUNTIME_IMAGE}={RUNTIME_IMAGE}:{TAG})',
            ' && kustomize build x500 | kubectl --context microk8s apply --dry-run=client -f - || status=$?;',
            ' git checkout -- x500/kustomization.yaml ',
            'exit $status',
        ],
    )
    assert recipe('test') == ['kustomize build x500']
    assert recipe('secrets') == [
        'uv run python -m shibui_runtime.factory.k8s_secrets --env x500 --root .. --context microk8s'
    ]


STUBS = {
    # each logs its directory and arguments (an apply once it has read the build), and exits with its code
    'kustomize': 'echo "kustomize [$(basename "$PWD")] $*" >> "$STUB_LOG"\n'
    'case "$1" in edit) exit "${EDIT_CODE:-0}";; build) echo "kind: List"; exit "${BUILD_CODE:-0}";; esac\n'
    'exit 2\n',
    'kubectl': 'case "$*" in *" apply "*) cat > /dev/null;; esac\n'
    'echo "kubectl $*" >> "$STUB_LOG"\n'
    'case "$*" in *" apply "*) exit "${APPLY_CODE:-0}";; *"rollout status $FAIL_ROLLOUT "*) exit 1;; esac\n',
    'git': 'echo "git [$(basename "$PWD")] $*" >> "$STUB_LOG"\nexit "${GIT_CODE:-0}"\n',
}


def run_recipe(line: str, root: Path, *, date: bool = False, **env: str) -> tuple[int, list[str], str]:
    """A recipe line in bash with pipefail (the Makefile's SHELL), with stub kustomize, kubectl and git; `date`: a
    clock that moves 200 seconds at each call."""
    bin_dir = root / 'bin'
    bin_dir.mkdir(exist_ok=True)
    stubs = dict(STUBS)
    if date:
        stubs['date'] = (
            'n=$(cat "$STUB_LOG.date" 2>/dev/null || echo 0)\necho $((n + 1)) > "$STUB_LOG.date"\n'
            'echo $((1000 + 200 * n))\n'
        )
    for name, body in stubs.items():
        stub = bin_dir / name
        stub.write_text(f'#!/bin/sh\n{body}')
        stub.chmod(0o755)
    (root / 'x500').mkdir(exist_ok=True)
    log = root / 'log'
    log.unlink(missing_ok=True)
    done = subprocess.run(  # noqa: S603 (a recipe line make printed)
        ['bash', '-o', 'pipefail', '-c', line],  # noqa: S607 (the Makefile's SHELL)
        cwd=root,
        env={'PATH': f'{bin_dir}:{os.environ["PATH"]}', 'STUB_LOG': str(log), **env},
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    return done.returncode, log.read_text().splitlines() if log.exists() else [], done.stderr


@pytest.mark.parametrize(
    ('codes', 'status'),
    [
        ({}, 0),
        ({'EDIT_CODE': '3'}, 3),
        ({'BUILD_CODE': '4'}, 4),
        ({'APPLY_CODE': '5'}, 5),
        ({'GIT_CODE': '6'}, 6),
        ({'EDIT_CODE': '3', 'GIT_CODE': '6'}, 3),
    ],
)
def test_apply_puts_the_overlay_back_whatever_failed(tmp_path: Path, codes: dict[str, str], status: int) -> None:
    """k8s A7: R11, the overlay's file put back as committed after the apply, whatever failed, and the first failing
    step's status kept, as the top Makefile's ci-build keeps its status."""
    for target in ('apply', 'dry-run'):
        deploy = recipe(target)[1]
        code, log, _ = run_recipe(deploy, tmp_path, **codes)
        assert code == status, (target, codes)
        edit = f'kustomize [x500] edit set image {RUNTIME_IMAGE}={RUNTIME_IMAGE}:{TAG}'
        apply = 'kubectl --context microk8s apply ' + ('--dry-run=client -f -' if target == 'dry-run' else '-f -')
        steps = [edit] if 'EDIT_CODE' in codes else [edit, f'kustomize [{tmp_path.name}] build x500', apply]
        assert log == [*steps, f'git [{tmp_path.name}] checkout -- x500/kustomization.yaml']


def test_the_rollout_waits_for_every_workload_within_5_minutes(tmp_path: Path) -> None:
    """k8s A7: R11, `kubectl rollout status` of every Deployment and StatefulSet within one 5-minute budget; one that
    doesn't finish fails the target."""
    rollout = recipe('apply')[2]
    code, log, _ = run_recipe(rollout, tmp_path)
    assert code == 0
    assert [line.split()[7] for line in log] == list(ROLLOUT)
    for line in log:
        match = re.fullmatch(r'kubectl --context microk8s -n factory rollout status \S+ --timeout=(\d+)s', line)
        assert match is not None, line
        assert 0 < int(match[1]) <= 300
    code, log, _ = run_recipe(rollout, tmp_path, FAIL_ROLLOUT='statefulset/postgres')
    assert code == 1
    assert [line.split()[7] for line in log] == list(ROLLOUT[:3])
    code, log, stderr = run_recipe(rollout, tmp_path, date=True)  # 200 s pass at each look at the clock
    assert code == 1
    assert log == ['kubectl --context microk8s -n factory rollout status deployment/api --timeout=100s']
    assert 'did not finish within 300 s: statefulset/rabbitmq' in stderr


# --- A8: R9, k8s_secrets with a fake kubectl ---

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
COMPOSE_ENV = {
    'FACTORY_RABBITMQ_PASSWORD': 'v-compose-rabbitmq-5d2b',
    'FACTORY_POSTGRES_PASSWORD': 'v-compose-postgres-1e9f',
    'FACTORY_API_TOKEN': 'v-compose-api-token-7c4a-0123456789abcdef',
    'DOCKER_GID': 'v-compose-gid-6b3d',
}
FACTORY_ENV = {name: COMPOSE_ENV[name] for name in k8s_secrets.FACTORY_ENV_KEYS}
FILES = {'docker': '.env.docker', 'x500': '.env.x500', 'linear': '.env.linear', 'compose': 'docker/.env'}
ANNOTATION = 'factory.shibui.finance/source-sha256'
JSONPATH = 'jsonpath={.metadata.annotations.factory\\.shibui\\.finance/source-sha256}'
SECRET_NAMES = ('factory-env-docker', 'factory-env-docker-file', 'factory-env-linear', 'factory-env')
APPLY = ['-n', 'factory', 'apply', '--server-side', '--field-manager=factory-k8s-secrets', '-f', '-']

FAKE_KUBECTL = r"""#!{python}
import json, os, sys

JSONPATH = {jsonpath}
ANNOTATION = {annotation}
state =os.environ['FAKE_KUBECTL_STATE']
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
cluster = load('cluster.json', {'namespace': False, 'secrets': {}})
if args[:2] != ['--context', control.get('context', 'microk8s')]:
    print('fake kubectl: not the context: %s' % args[:2], file=sys.stderr)
    sys.exit(2)
rest = args[2:]
namespace = None
if rest[:2] == ['-n', 'factory']:
    namespace, rest = 'factory', rest[2:]
fail = control.get('fail', {}).get(' '.join(rest[:2]))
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
elif rest[:2] == ['get', 'secret'] and rest[3:] == ['-o', JSONPATH] and namespace == 'factory':
    secret = cluster['secrets'].get(rest[2]) if cluster['namespace'] else None
    if secret is None:
        print('Error from server (NotFound): secrets "%s" not found' % rest[2], file=sys.stderr)
        sys.exit(1)
    sys.stdout.write(secret['metadata'].get('annotations', {}).get(ANNOTATION, ''))
elif rest == ['apply', '--server-side', '--field-manager=factory-k8s-secrets', '-f', '-'] and namespace == 'factory':
    if not cluster['namespace']:
        print('Error from server (NotFound): namespaces "factory" not found', file=sys.stderr)
        sys.exit(1)
    secret = json.loads(stdin)
    if secret['metadata']['name'] == control.get('fail_apply'):
        print('Error from server (InternalError): etcdserver: request timed out', file=sys.stderr)
        sys.exit(1)
    cluster['secrets'][secret['metadata']['name']] = secret
    save('cluster.json', cluster)
    if secret['metadata']['name'] == control.get('fail_apply_stored'):
        if control.get('then_fail_reads'):
            control['fail'] = {'get secret': [1, 'The connection to the server 10.0.0.1:16443 was refused']}
            save('control.json', control)
        print('Error from server (InternalError): etcdserver: request timed out', file=sys.stderr)
        sys.exit(1)
    print('secret/%s serverside-applied' % secret['metadata']['name'])
else:
    print('fake kubectl: an unknown call: %s' % args, file=sys.stderr)
    sys.exit(2)
"""


class FakeKubectl:
    """`kubectl` on PATH, with a namespace and Secrets of its own under `state` (outside the root), recording every
    call and its stdin; a call named in `fail` by its first two words fails with a code and a message, and so does the
    apply of the Secret `fail_apply` names, and that of `fail_apply_stored`'s once it has stored it (a timeout), after
    which, with `then_fail_reads`, every `get secret` fails."""

    def __init__(self, state: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.state = state
        (state / 'bin').mkdir(parents=True)
        kubectl = state / 'bin' / 'kubectl'
        body = FAKE_KUBECTL.replace('{python}', sys.executable).replace('{jsonpath}', repr(JSONPATH))
        kubectl.write_text(body.replace('{annotation}', repr(ANNOTATION)))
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
        return json.loads(path.read_text()) if path.exists() else {'namespace': False, 'secrets': {}}

    def put_cluster(self, cluster: dict[str, Any]) -> None:
        (self.state / 'cluster.json').write_text(json.dumps(cluster))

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
        path.write_text(text)
        path.chmod(0o600)


def snapshot(root: Path) -> dict[str, tuple[bytes, int]]:
    return {
        str(path.relative_to(root)): (path.read_bytes() if path.is_file() else b'', path.stat().st_mode)
        for path in sorted(root.rglob('*'))
    }


def sha256(values: Mapping[str, str]) -> str:
    return hashlib.sha256(''.join(f'{name}={value}\n' for name, value in values.items()).encode()).hexdigest()


def b64(value: str) -> str:
    return base64.b64encode(value.encode()).decode()


def merged(docker: Mapping[str, str] = DOCKER_ENV, x500: Mapping[str, str] = X500_ENV) -> dict[str, str]:
    return {**docker, **x500}


class Secrets:
    """k8s_secrets.main in-process (so that coverage counts it), on a root of the test's own env files, against the
    fake; after every run: no value in its output or in kubectl's arguments, no call that would print a Secret's
    values, and no file written under the root."""

    def __init__(self, root: Path, fake: FakeKubectl, capsys: pytest.CaptureFixture[str]) -> None:
        self.root = root
        self.fake = fake
        self.capsys = capsys
        self.values: list[str] = []
        self.files(docker=DOCKER_ENV, x500=X500_ENV, linear=LINEAR_ENV, compose=COMPOSE_ENV)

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
            for form in (value, b64(value)):  # as it is, and as a Secret's manifest holds it
                assert form not in out, value
                assert form not in err, value
        for call in self.fake.calls():
            argv = ' '.join(call['args'])
            for value in self.values:
                assert value not in argv, value
            assert not re.search(r'-o ?(json|yaml)\b|\.data|describe|from-env-file', argv), argv
            if call['args'][2:6] == ['-n', 'factory', 'get', 'secret']:
                assert call['args'][7:] == ['-o', JSONPATH]
        return code, out, err

    def lines(self) -> dict[str, str]:
        """A run's line per Secret, by its name."""
        code, out, err = self.run()
        assert code == 0, err
        return {line.split(':', 1)[0]: line.split(':', 1)[1].strip() for line in out.splitlines() if ':' in line}


@pytest.fixture
def fake(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> FakeKubectl:
    return FakeKubectl(tmp_path / 'kubectl', monkeypatch)


@pytest.fixture
def secrets(tmp_path: Path, fake: FakeKubectl, capsys: pytest.CaptureFixture[str]) -> Secrets:
    root = tmp_path / 'root'
    root.mkdir()
    return Secrets(root, fake, capsys)


def test_the_first_run_makes_the_namespace_and_the_four_secrets(secrets: Secrets, fake: FakeKubectl) -> None:
    """k8s A8: R9, the namespace made when missing, the four Secrets applied server-side, x500's three variables in
    place of .env.docker's, factory-env exactly its three keys; each Secret labelled (R1) and with its hash; the restart
    hints of every Secret, with the password step before factory-env's restarts."""
    code, out, err = secrets.run()
    assert code == 0, err
    calls = [call['args'][2:] for call in fake.calls()]
    assert calls[:2] == [['get', 'namespace', 'factory'], ['create', 'namespace', 'factory']]
    assert [call[:4] for call in calls[2:6]] == [['-n', 'factory', 'get', 'secret']] * 4
    assert [call[4] for call in calls[2:6]] == list(SECRET_NAMES)
    assert calls[6:] == [APPLY] * 4
    expected = merged()
    assert list(expected) == list(DOCKER_ENV)  # in place, in .env.docker's order
    assert fake.data('factory-env-docker') == expected
    assert list(fake.data('factory-env-docker-file')) == ['.env.docker']
    file = fake.data('factory-env-docker-file')['.env.docker']
    assert file == ''.join(f'{name}={value}\n' for name, value in expected.items())
    assert parse_env(file) == expected  # as the orchestrator reads it (orchestrator R40)
    assert fake.data('factory-env-linear') == LINEAR_ENV
    assert fake.data('factory-env') == FACTORY_ENV
    digests = {
        'factory-env-docker': sha256(expected),
        'factory-env-docker-file': sha256(expected),
        'factory-env-linear': sha256(LINEAR_ENV),
        'factory-env': sha256(FACTORY_ENV),
    }
    for name in SECRET_NAMES:
        secret = fake.secret(name)
        assert secret['type'] == 'Opaque'
        assert secret['metadata']['namespace'] == 'factory'
        assert secret['metadata']['labels'] == {PART_OF: 'factory'}
        assert secret['metadata']['annotations'] == {ANNOTATION: digests[name]}
    lines = out.splitlines()
    assert lines[0] == 'made the namespace factory'
    assert lines[1] == 'factory-env-docker: changed; no restart: the next workers take it, and running ones keep theirs'
    restart = 'kubectl --context microk8s -n factory rollout restart'
    assert lines[2].startswith('factory-env-docker-file: changed;')
    assert lines[2].endswith(f'{restart} statefulset/orchestrator')
    assert lines[3].startswith('factory-env-linear: changed;')
    assert lines[3].endswith(f'{restart} statefulset/linear')
    assert lines[4].startswith('factory-env: changed;')
    assert in_order(lines[4], ['rabbitmqctl change_password', 'ALTER USER', 'docs/RUNTIME.md', restart])
    assert lines[4].endswith(' '.join(k8s_secrets.WORKLOADS))
    assert set(k8s_secrets.WORKLOADS) == {f'{KINDS[name].lower()}/{name}' for name in WORKLOADS}
    assert len(lines) == 5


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
    """k8s A8: R9, as Compose reads it: the last value, in the first one's place."""
    again = 'v-docker-github-again-4d2e'
    secrets.text('docker', env_text(DOCKER_ENV) + f'GITHUB_TOKEN={again}\n', again)
    code, _, err = secrets.run()
    assert code == 0, err
    data = fake.data('factory-env-docker')
    assert next(iter(data.items())) == ('GITHUB_TOKEN', again)
    assert list(data) == list(merged())


def test_a_second_run_changes_nothing(secrets: Secrets, fake: FakeKubectl) -> None:
    """k8s A8: R9, the namespace kept; a change of DOCKER_GID, or of a comment, leaves every hash and hint as before."""
    secrets.run()
    fake.forget_calls()
    before = fake.cluster()['secrets']
    assert secrets.lines() == dict.fromkeys(SECRET_NAMES, 'unchanged')
    assert ['create', 'namespace', 'factory'] not in [call['args'][2:] for call in fake.calls()]
    secrets.files(compose={**COMPOSE_ENV, 'DOCKER_GID': 'v-compose-gid-other-2a5c'})
    secrets.text('linear', '# another comment\n\n' + env_text(LINEAR_ENV))
    assert secrets.lines() == dict.fromkeys(SECRET_NAMES, 'unchanged')
    assert fake.cluster()['secrets'] == before


BOTH_DOCKER = {'factory-env-docker', 'factory-env-docker-file'}


@pytest.mark.parametrize(
    ('change', 'changed'),
    [
        ({'docker': {**DOCKER_ENV, 'GITHUB_TOKEN': 'v-docker-github-new-6f1a'}}, BOTH_DOCKER),
        ({'x500': {**X500_ENV, 'AWS_SECRET_ACCESS_KEY': 'v-x500-secret-new-3b9d'}}, BOTH_DOCKER),
        ({'linear': {**LINEAR_ENV, 'LINEAR_WEBHOOK_SECRET': 'lin_wh_v-new-5c8e'}}, {'factory-env-linear'}),
        ({'compose': {**COMPOSE_ENV, 'FACTORY_API_TOKEN': 'v-compose-api-token-new-8e2f'}}, {'factory-env'}),
        ({'compose': {**COMPOSE_ENV, 'FACTORY_POSTGRES_PASSWORD': 'v-compose-postgres-new-0d7c'}}, {'factory-env'}),
    ],
)
def test_only_a_changed_secret_names_its_restart(
    secrets: Secrets, change: dict[str, dict[str, str]], changed: set[str]
) -> None:
    """k8s A8: R9, the hints only for the Secrets whose hash changed, and the password step when factory-env does."""
    secrets.run()
    secrets.files(**change)
    lines = secrets.lines()
    assert {name for name, line in lines.items() if line != 'unchanged'} == changed
    for name in changed:
        assert lines[name].startswith('changed;')
    assert ('rabbitmqctl change_password' in lines['factory-env']) == ('factory-env' in changed)


def test_a_missing_secret_or_hash_counts_as_changed(secrets: Secrets, fake: FakeKubectl) -> None:
    """k8s A8: R9, a Secret that isn't there, or has no hash, is changed."""
    secrets.run()
    cluster = fake.cluster()
    del cluster['secrets']['factory-env-linear']
    cluster['secrets']['factory-env']['metadata']['annotations'] = {}
    fake.put_cluster(cluster)
    lines = secrets.lines()
    assert {name for name, line in lines.items() if line != 'unchanged'} == {'factory-env-linear', 'factory-env'}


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
    ('REFUSED_CR=v-refused-cr-0d\r', 'white space at the start or the end of its value'),
    ('REFUSED_SPACED = v-refused-spaced-1e', 'not NAME=value'),
    ('  REFUSED_INDENT=v-refused-indent-2f', 'not NAME=value'),
    ('9REFUSED=v-refused-digit-3a', 'not NAME=value'),
    ('v-refused-no-equals-4b', 'not NAME=value'),
]


@pytest.mark.parametrize('key', list(FILES))
@pytest.mark.parametrize(('line', 'problem'), REFUSED_LINES)
def test_a_line_kubectl_would_read_otherwise_is_refused(
    secrets: Secrets, fake: FakeKubectl, key: str, line: str, problem: str
) -> None:
    """k8s A8: R9's check of every line, before any kubectl call: the file and the line's number, never the line's
    text, its name or its value."""
    values = {'docker': DOCKER_ENV, 'x500': X500_ENV, 'linear': LINEAR_ENV, 'compose': COMPOSE_ENV}[key]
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


def test_indented_comments_and_lines_of_white_space_pass(secrets: Secrets, fake: FakeKubectl) -> None:
    """k8s A8: R9's whole-line comments, indented too, as Compose reads them (envfile.parse_env) and kubectl does, and
    blank lines of white space."""
    commented = 'v-commented-out-4c1d'
    text = '  # indented\n\t# after a tab\n \t \n' + env_text(LINEAR_ENV) + f'   #  NOT_A_VARIABLE={commented}\n'
    secrets.text('linear', text, commented)
    code, _, err = secrets.run()
    assert code == 0, err
    assert fake.data('factory-env-linear') == LINEAR_ENV == parse_env(text)


def test_every_refused_line_of_every_file_is_named(secrets: Secrets, fake: FakeKubectl) -> None:
    """k8s A8: R9, all the problems at once, and a line that isn't UTF-8 named by its number."""
    secrets.text('docker', env_text(DOCKER_ENV) + "A_QUOTED='v-quoted-7e3a'\n", 'v-quoted-7e3a')
    (secrets.root / '.env.linear').write_bytes(b'LINEAR_A=v-linear-a-5f2c\nLINEAR_B=\xff\xfe\n')
    secrets.values.append('v-linear-a-5f2c')
    code, _, err = secrets.run()
    assert code == 1
    assert f'.env.docker: line {len(DOCKER_ENV) + 3}: a quote in its value' in err
    assert '.env.linear: line 2: not UTF-8' in err
    assert fake.calls() == []


@pytest.mark.parametrize(
    ('change', 'message'),
    [
        ({'x500': None}, '.env.x500 is missing'),
        ({'docker': None}, '.env.docker is missing'),
        ({'linear': None}, '.env.linear is missing'),
        ({'compose': None}, 'docker/.env is missing'),
        ({'x500': {**X500_ENV, 'GITHUB_TOKEN': 'v-x500-extra-5d1c'}}, '.env.x500: holds a variable other than'),
        (
            {'x500': {'FACTORY_S3_BUCKET': 'v-a-1b2c', 'AWS_ACCESS_KEY_ID': 'v-a-3d4e'}},
            '.env.x500: AWS_SECRET_ACCESS_KEY',
        ),
        ({'x500': {**X500_ENV, 'AWS_ACCESS_KEY_ID': ''}}, '.env.x500: AWS_ACCESS_KEY_ID is missing or empty'),
        ({'compose': {'FACTORY_RABBITMQ_PASSWORD': 'v-b-1c2d', 'FACTORY_API_TOKEN': 'v-b-3e4f'}}, 'FACTORY_POSTGRES'),
        ({'compose': {**COMPOSE_ENV, 'FACTORY_API_TOKEN': ''}}, 'docker/.env: FACTORY_API_TOKEN is missing or empty'),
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


@pytest.mark.parametrize(
    ('call', 'shown', 'applied'),
    [
        ('get namespace', 'get namespace factory', None),
        ('create namespace', 'create namespace factory', None),
        ('get secret', '-n factory get secret factory-env-docker -o', None),
        ('apply --server-side', '-n factory apply --server-side', 'none'),
    ],
)
def test_a_failing_call_stops_and_names_it(
    secrets: Secrets, fake: FakeKubectl, call: str, shown: str, applied: str | None
) -> None:
    """k8s A8: R9, a call that fails otherwise than with NotFound stops the target, naming the call and kubectl's
    message, and no value."""
    fake.set(fail={call: [1, 'error: You must be logged in to the server (Unauthorized)']})
    code, out, err = secrets.run()
    assert code == 1
    assert not out
    assert f'`kubectl --context microk8s {shown}' in err
    assert 'exited 1: error: You must be logged in to the server (Unauthorized)' in err
    assert (f'applied before it: {applied}' in err) == (applied is not None)
    assert not fake.cluster()['secrets']


def test_kubectls_stderr_shows_no_value(secrets: Secrets, fake: FakeKubectl) -> None:
    """k8s A8: R9, no value in any output: of a failed call's stderr only a known form's text; the rest of its line and
    the object kubectl writes after it (a jsonpath error's debugging output) left out, the cluster's own values
    included."""
    old = 'v-old-cluster-value-2f9e'
    secrets.values.append(old)
    debugging = (
        'error: error executing jsonpath "{.metadata.annotations.x}": Error executing template: '
        f'{COMPOSE_ENV["FACTORY_API_TOKEN"]} {b64(DOCKER_ENV["GITHUB_TOKEN"])}. '
        'Printing more information for debugging the template:\n'
        '\ttemplate was:\n\t\t{.metadata.annotations.x}\n'
        '\tobject given to jsonpath engine was:\n'
        f'\t\tmap[string]interface {{}}{{"data":map[string]interface {{}}{{"A":"{b64(old)}", "B":"{old}"}}}}'
    )
    fake.set(fail={'get secret': [1, debugging]})
    code, out, err = secrets.run()
    assert code == 1
    assert not out
    assert err.splitlines()[1].endswith('exited 1: error: error executing jsonpath')
    assert 'Error executing template' not in err
    assert 'object given' not in err


# kubectl 1.36.6's stderr for a server that answers 401 and for an unknown context, as it wrote them (Nov 11 2026)
KLOG_401 = (
    'E1111 10:48:36.669501     196 memcache.go:265] "Unhandled Error" err="couldn\'t get current server API group list:'
    ' the server has asked for the client to provide credentials"'
)
LOGGED_IN = 'error: You must be logged in to the server (the server has asked for the client to provide credentials)'
NO_CONTEXT = 'Error in configuration: context was not found for specified context: nope'


@pytest.mark.parametrize(
    ('stderr', 'shown'),
    [
        (
            'Error from server (Forbidden): namespaces "factory" is forbidden: User "u" cannot get resource',
            'Error from server (Forbidden)',
        ),
        ('\n'.join([KLOG_401] * 5 + [LOGGED_IN]), LOGGED_IN),
        ('error: You must be logged in to the server (Unauthorized)', None),
        (
            'E1111 10:02:02.871137     209 memcache.go:265] "Unhandled Error" err="couldn\'t get current server API group'
            ' list"\nThe connection to the server 127.0.0.1:16443 was refused - did you specify the right host or port?',
            'The connection to the server 127.0.0.1:16443 was refused',
        ),
        ('Unable to connect to the server: dial tcp 10.0.0.1:16443: i/o timeout', 'Unable to connect to the server'),
        (NO_CONTEXT, None),
        ('  Error from server (Forbidden): secrets "factory-env" is forbidden', 'Error from server (Forbidden)'),
        ('', 'nothing on stderr'),
    ],
    ids=['reason', 'logged-in', 'unauthorized', 'refused', 'unreachable', 'context', 'indented', 'empty'],
)
def test_a_known_form_of_kubectls_message_is_shown(
    secrets: Secrets, fake: FakeKubectl, stderr: str, shown: str | None
) -> None:
    """k8s A8: R9, of a failed call's stderr the text of the first line that starts, white space aside, with a known
    form, from any of its lines; the forms as kubectl 1.36 writes them."""
    fake.set(fail={'get namespace': [1, stderr]})
    code, _, err = secrets.run()
    assert code == 1
    assert err.splitlines()[1].endswith(f'exited 1: {shown or stderr}')


def test_a_later_apply_that_fails_names_the_secrets_applied_before_it(secrets: Secrets, fake: FakeKubectl) -> None:
    """k8s A8: R9, the restart each changed Secret needs, also when a later apply stops the run, since a run after it
    finds those Secrets unchanged."""
    restart = 'kubectl --context microk8s -n factory rollout restart'
    fake.set(fail_apply='factory-env-linear')
    code, out, err = secrets.run()
    assert code == 1
    assert not out
    assert '`kubectl --context microk8s -n factory apply --server-side' in err
    assert set(fake.cluster()['secrets']) == {'factory-env-docker', 'factory-env-docker-file'}
    assert err.splitlines()[-4:] == [
        'applied before it, with the restarts they need:',
        'factory-env-docker: changed; no restart: the next workers take it, and running ones keep theirs',
        f'factory-env-docker-file: changed; restart the orchestrator: {restart} statefulset/orchestrator',
        'factory-env-linear: not stored when its hash was read right after; if the next run finds it unchanged, it '
        f'needs: restart the Linear adapter: {restart} statefulset/linear',
    ]
    fake.set()
    lines = secrets.lines()
    assert lines['factory-env-docker-file'] == 'unchanged'
    assert lines['factory-env-linear'].startswith('changed;')
    secrets.files(linear={**LINEAR_ENV, 'LINEAR_OWNER_ID': 'v-linear-owner-new-1d3b'})
    fake.set(fail_apply='factory-env')
    code, _, err = secrets.run()
    assert code == 1
    assert err.splitlines()[-4:] == [
        'applied before it, with the restarts they need:',
        'factory-env-docker: unchanged',
        'factory-env-docker-file: unchanged',
        f'factory-env-linear: changed; restart the Linear adapter: {restart} statefulset/linear',
    ]


def test_an_apply_that_fails_after_the_server_stored_it_names_its_restart(secrets: Secrets, fake: FakeKubectl) -> None:
    """k8s A8: R9, the restart each changed Secret needs: an apply that fails (a timeout) may have been stored, and a
    run after it finds that Secret unchanged."""
    secrets.run()
    secrets.files(compose={**COMPOSE_ENV, 'FACTORY_POSTGRES_PASSWORD': 'v-compose-postgres-new-5e1a'})
    fake.set(fail_apply_stored='factory-env')
    code, out, err = secrets.run()
    assert code == 1
    assert not out
    assert err.splitlines()[-6:] == [
        'applied before it, with the restarts they need:',
        'factory-env-docker: unchanged',
        'factory-env-docker-file: unchanged',
        'factory-env-linear: unchanged',
        'stored all the same, with the restart it needs:',
        f'factory-env: changed; {k8s_secrets.hint("factory-env", "microk8s")}',
    ]
    fake.set()
    assert secrets.lines()['factory-env'] == 'unchanged'


def test_a_failed_apply_whose_storing_is_unknown_says_so(secrets: Secrets, fake: FakeKubectl) -> None:
    """k8s A8: R9, a failed apply's Secret whose hash can't be read again: the restart it needs if the next run finds
    it unchanged."""
    secrets.run()
    secrets.files(compose={**COMPOSE_ENV, 'FACTORY_API_TOKEN': 'v-compose-api-token-new-2c8d-0123456789abcdef'})
    fake.set(fail_apply_stored='factory-env', then_fail_reads=True)
    code, _, err = secrets.run()
    assert code == 1
    assert err.splitlines()[-1] == (
        'factory-env: whether it was stored all the same is unknown (`kubectl --context microk8s -n factory get secret '
        f'factory-env -o {JSONPATH}` exited 1: The connection to the server 10.0.0.1:16443 was refused); if the next '
        f'run finds it unchanged, it needs: {k8s_secrets.hint("factory-env", "microk8s")}'
    )


MIXED = 'v-\u00e9&<>\x01\x7f\b\u2028\U0001f511\\-41'  # non-ASCII, HTML's three, control characters, U+2028, astral


@pytest.mark.parametrize(
    'line',
    [
        f'Error: {MIXED}',  # as it is
        'Error: ' + json.dumps(MIXED, ensure_ascii=False)[1:-1].replace('\u2028', '\\u2028'),  # Go's JSON
        'Error: ' + json.dumps(MIXED, ensure_ascii=False)[1:-1].replace('&', '\\u0026').replace('<', '\\u003c'),
        'Error: ' + json.dumps(MIXED)[1:-1],  # ASCII-only JSON
        'Error: ' + json.dumps(MIXED)[1:-1].replace('\\b', '\\u0008'),  # Go's JSON before 1.22
        'Error: v-\\u00e9&<>\\x01\\x7f\\b\\u2028\\U0001f511\\\\-41',  # %+q
        f'Error: {b64(MIXED)}',
        f'Secret "factory-env-docker" is invalid: data[MIXED]: Invalid value: "{MIXED}"',
        f'Error: {b64(MIXED)} Error from server (Forbidden)',  # a known form, but not at the line's start
    ],
    ids=['raw', 'go-json', 'go-json-html', 'json-ascii', 'go-json-old', 'go-q-ascii', 'base64', 'invalid', 'mid-line'],
)
def test_a_line_of_no_known_form_is_withheld(secrets: Secrets, fake: FakeKubectl, line: str) -> None:
    """k8s A8: R9, no value in any output: a message of no known form is withheld, whatever encoding a value has in
    it."""
    secrets.text('docker', env_text({**DOCKER_ENV, 'MIXED': MIXED}), MIXED)
    fake.set(fail={'get secret': [1, f'{line}\n\t{MIXED}']})
    code, _, err = secrets.run()
    assert code == 1
    assert err.splitlines()[1].endswith(f'exited 1: {k8s_secrets.WITHHELD}')
    assert 'Error:' not in err
    assert 'v-\\u00e9' not in err


def test_every_value_is_hidden_in_a_known_form(secrets: Secrets, fake: FakeKubectl) -> None:
    """k8s A8: R9, no value in any output: in a known form's text, a value inside a longer one, two that overlap, the
    base64 of a value no Secret holds (.env.docker's, which .env.x500's replaces), and a value that is a part of the
    marker, each hidden whole, a run of hidden characters by one marker."""
    old = 'v-old-aws-secret-0k4z'  # its base64 holds letters and digits only, as an address may
    extra = {
        'INNER': 'v-inner-31',
        'OUTER': 'xx-v-inner-31-yy-77',
        'LEFT': 'v-left-part-48',
        'RIGHT': 'part-48-v-right',
        'SHORT': 'a',  # in the marker, and in the form's own text
    }
    docker = {**DOCKER_ENV, 'AWS_SECRET_ACCESS_KEY': old, **extra}
    secrets.text('docker', env_text(docker), old, *(value for name, value in extra.items() if name != 'SHORT'))
    server = f'{extra["OUTER"]}:v-left-part-48-v-right:{b64(old)}'
    fake.set(fail={'get secret': [1, f'The connection to the server {server} was refused']})
    code, _, err = secrets.run()
    assert code == 1
    shown = 'The connection to the server <a value>:<a value>:<a value> w<a value>s refused'
    assert err.splitlines()[1].endswith(f'exited 1: {shown}')


def test_a_value_reaching_into_a_known_form_is_hidden(secrets: Secrets, fake: FakeKubectl) -> None:
    """k8s A8: R9, no value in any output: a value found in the whole line, hidden where it reaches into the known
    form's text."""
    value = '16443 was refused - did you'
    secrets.text('docker', env_text({**DOCKER_ENV, 'ACROSS': value}), value)
    line = 'The connection to the server 127.0.0.1:16443 was refused - did you specify the right host or port?'
    fake.set(fail={'get secret': [1, line]})
    code, _, err = secrets.run()
    assert code == 1
    assert err.splitlines()[1].endswith('exited 1: The connection to the server 127.0.0.1:<a value>')


def test_a_failed_apply_not_stored_yet_keeps_its_restart(secrets: Secrets, fake: FakeKubectl) -> None:
    """k8s A8: R9, the restart each changed Secret needs: a failed apply's write, not stored when its hash is read right
    after, can still be stored (a timeout), and a run after it then finds that Secret unchanged."""
    secrets.run()
    secrets.files(compose={**COMPOSE_ENV, 'FACTORY_POSTGRES_PASSWORD': 'v-compose-postgres-late-3f7a'})
    fake.set(fail_apply='factory-env')
    code, _, err = secrets.run()
    assert code == 1
    assert err.splitlines()[-1] == (
        'factory-env: not stored when its hash was read right after; if the next run finds it unchanged, it needs: '
        f'{k8s_secrets.hint("factory-env", "microk8s")}'
    )
    late = [call['stdin'] for call in fake.calls() if 'apply' in call['args']][-1]
    cluster = fake.cluster()
    cluster['secrets']['factory-env'] = json.loads(late)  # the write stored after the read
    fake.put_cluster(cluster)
    fake.set()
    assert secrets.lines()['factory-env'] == 'unchanged'


def test_the_context_is_the_one_given(secrets: Secrets, fake: FakeKubectl) -> None:
    """k8s A8: R9's K8S_CONTEXT, every call with it."""
    fake.set(context='other')
    code, out, err = secrets.run(context='other')
    assert code == 0, err
    assert {tuple(call['args'][:2]) for call in fake.calls()} == {('--context', 'other')}
    assert 'kubectl --context other -n factory rollout restart statefulset/orchestrator' in out


def test_without_kubectl_it_stops(secrets: Secrets, monkeypatch: pytest.MonkeyPatch) -> None:
    """k8s A8: R9, kubectl named when it isn't on PATH."""
    monkeypatch.setenv('PATH', str(secrets.root / 'nothing'))
    code, _, err = secrets.run()
    assert code == 1
    assert 'kubectl is not on PATH' in err
