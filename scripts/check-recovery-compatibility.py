#!/usr/bin/env python3
"""Exercise the selected Recovery GUI against the current public checkout.

Use only published inputs and synthetic service data. Do not start the image,
request a certificate, connect to a VM or rely on a workstation's Docker tags.
"""
from pathlib import Path
import argparse
import importlib.util
import hashlib
import io
import ipaddress
import json
import re
import subprocess
import sys
import tarfile
import time
from unittest.mock import patch

import yaml


ROOT = Path(__file__).resolve().parents[1]
PIN = re.compile(r'jc21/nginx-proxy-manager@sha256:[0-9a-f]{64}')


def require(ok, code):
    if not ok:
        raise ValueError(code)


def module(gui, name):
    spec = importlib.util.spec_from_file_location(name, gui / 'remote' / (name + '.py'))
    result = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(result)
    return result


def docker(*args, timeout=60):
    return subprocess.run(['docker', *args], stdin=subprocess.DEVNULL, capture_output=True,
                          timeout=timeout, check=True).stdout


def package_version(data):
    with tarfile.open(fileobj=io.BytesIO(data), mode='r:') as archive:
        members = archive.getmembers()
        require(len(members) == 1 and members[0].isfile()
                and members[0].name == 'package.json' and 0 < members[0].size <= 512 * 1024,
                'NPM_PACKAGE_INVALID')
        package = json.load(archive.extractfile(members[0]))
    version = package.get('version') if isinstance(package, dict) else None
    require(isinstance(version, str) and re.fullmatch(r'\d+\.\d+\.\d+', version),
            'NPM_PACKAGE_VERSION_INVALID')
    return version


def image_version(image):
    require(PIN.fullmatch(image), 'NPM_PIN_INVALID')
    for attempt in range(3):
        try:
            docker('pull', '--platform=linux/amd64', image, timeout=240)
            break
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
            if attempt == 2:
                raise RuntimeError('NPM_IMAGE_UNAVAILABLE') from None
            time.sleep(3 * (attempt + 1))
    # No image entrypoint, volumes from production, secrets or network access.
    cid = docker('create', '--network=none', '--platform=linux/amd64', image).decode().strip()
    require(re.fullmatch(r'[0-9a-f]{64}', cid), 'NPM_DOCKER_ID_INVALID')
    try:
        return package_version(docker('cp', cid + ':/app/package.json', '-'))
    finally:
        docker('rm', '--volumes', cid)


def public_path(root, filename):
    require(isinstance(filename, str) and filename and '\\' not in filename,
            'UNSAFE_CONFIGURATION_PATH')
    path = Path(filename)
    require(not path.is_absolute() and '..' not in path.parts and path.parts,
            'UNSAFE_CONFIGURATION_PATH')
    target = root / path
    require(target.resolve().is_relative_to(root.resolve()) and not target.is_symlink(),
            'UNSAFE_CONFIGURATION_PATH')
    return target


def check_inputs(root, services):
    plan = json.loads((root / 'config/dr-render-plan.json').read_bytes())
    layout = json.loads((root / 'config/public-stack-layout.json').read_bytes())
    resources = json.loads((root / 'config/service-resources.json').read_bytes())
    private = set(plan['env_files']) | set(plan.get('service_folder_exports', {}))
    private.update(layout['private_env_targets_from_restored_agent'])
    generated = {row['destination'] for row in plan['files']}
    templates = {row['template'] for row in plan['files'] if 'template' in row}
    for path in templates:
        require(public_path(root, path).is_file(), 'TEMPLATE_MISSING ' + path)
    for row in resources['configuration_files']:
        path = public_path(root, row['path'])
        require(path.is_file() and hashlib.sha256(path.read_bytes()).hexdigest() == row['sha256'],
                'SERVICE_CONFIGURATION_HASH_MISMATCH ' + row['path'])
    seen = set()
    for name, service in services.items():
        env = service.get('env_file', [])
        for item in env if isinstance(env, list) else [env]:
            if isinstance(item, dict) and item.get('required') is False:
                continue
            filename = item['path'] if isinstance(item, dict) else item
            require(isinstance(filename, str), 'ENV_FILE_INVALID ' + name)
            relative = Path(filename).as_posix()
            if relative.startswith('.secrets/'):
                # Check the public reference only. Never open a private file.
                require('..' not in Path(filename).parts and relative in private,
                        'PRIVATE_ENV_MAPPING_MISSING ' + name)
            elif relative not in generated:
                require(public_path(root, relative).is_file(), 'PUBLIC_ENV_MISSING ' + name)
            seen.add(relative)
    print(f'RECOVERY_INPUTS PASS env={len(seen)} templates={len(templates)} '
          f'configs={len(resources["configuration_files"])}', flush=True)


def check_model(root, gui):
    runtime = module(gui, 'runtime_profile')
    model = yaml.safe_load((root / 'docker-compose.yml').read_bytes())
    overlays = json.loads((root / 'config/compose.dr.yaml').read_bytes())['services']
    manifest = json.loads((root / 'config/dr-manifest.yaml').read_bytes())
    services = model['services']
    check_inputs(root, services)
    require(set(services) == set(overlays), 'RECOVERY_SERVICE_SET_MISMATCH')
    for name, service in services.items():
        service.update(overlays[name])
    images = runtime._locked_runtime_images(root, model)
    networks = []
    for item in model.get('networks', {}).values():
        for ipam in (item.get('ipam') or {}).get('config', []):
            if 'subnet' in ipam:
                network = ipaddress.ip_network(ipam['subnet'])
                require(not any(network.overlaps(other) for other in networks
                                if network.version == other.version), 'DOCKER_NETWORK_OVERLAP')
                networks.append(network)
    # Use the GUI's production scheduler, explicitly modeling enabled controllers.
    # Actual private controller settings and live routing are not available in CI.
    tailscale = module(gui, 'tailscale_recovery')
    headplane = module(gui, 'headplane_recovery')
    deps = services['aiomanager'].setdefault('depends_on', {})
    deps['pgbouncer'] = dict(condition='service_healthy', required=True)
    with patch.object(tailscale, 'controller_plan', return_value=True), \
         patch.object(headplane, 'controller_plan', return_value=True):
        model = headplane.planned_model(root, tailscale.planned_model(root, model))
    waves = runtime.derived_waves(model, manifest['restore_waves'])
    stage = {name: index for index, wave in enumerate(waves) for name in wave}
    require(all(stage['npm'] < stage[service] for service in ('tailscale', 'headplane', 'cometnet'))
            and stage['comet'] < stage['cometnet'], 'RECOVERY_ORDER_INVALID')
    print(f'RECOVERY_PLAN PASS services={len(images)} waves={len(waves)} subnets={len(networks)}',
          flush=True)
    return images['npm']


def verify(gui, version):
    runtime = module(gui, 'npm_runtime')
    _, scripts = runtime.checked_sources(ROOT)
    source = scripts['scripts/npm-dr-helper.mjs']
    node = ['node', '--experimental-vm-modules']
    for scoped in (False, True):
        adapted = runtime.diagnostic_helper(runtime.scoped_helper(source) if scoped else source)
        data = json.dumps(dict(helper=adapted, scope=scoped, version=version)).encode()
        subprocess.run([*node, str(gui / 'tests/check_npm_versions.mjs')],
                       input=data, timeout=45, check=True)
    subprocess.run([*node, str(ROOT / 'tests/check_npm_helper.mjs'), version], check=True, timeout=45)
    for test in ('check_domain_probe.mjs', 'check_route_probe.mjs'):
        subprocess.run([*node, str(gui / 'tests' / test), version], timeout=45, check=True)
    print(f'RECOVERY_NPM PASS version={version}', flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--gui', type=Path, required=True, help='Checkout of the reviewed GUI commit')
    gui = parser.parse_args().gui.resolve()
    try:
        image = check_model(ROOT, gui)
        version = image_version(image)
        print(f'NPM package.json version={version} image={image}', flush=True)
        verify(gui, version)
    except RuntimeError as err:
        print('UNAVAILABLE', str(err), file=sys.stderr)
        return 2
    except (ValueError, KeyError, TypeError, subprocess.SubprocessError, OSError, tarfile.TarError) as err:
        print('RECOVERY_CHECK_FAILED', type(err).__name__, str(err)[:160], file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
