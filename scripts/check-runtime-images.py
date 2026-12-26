#!/usr/bin/env python3
"""Check the exact recovery image configs, without pulling layers or running images.

Exit 0 = compatible metadata, 1 = incompatible, 2 = unavailable/inconclusive.
This is not a functional test. No registry login or application secrets are needed.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import re
import subprocess
import sys
import time

import yaml


ROOT = Path(__file__).resolve().parents[1]
PLATFORM = "linux/amd64"
# Don't let a proposed lock file redirect the CI runner to an arbitrary host.
REGISTRIES = {"docker.io", "ghcr.io", "quay.io", "lscr.io"}
PIN = re.compile(r"([a-z0-9][a-z0-9._/-]*)@sha256:[0-9a-f]{64}")
SERVICE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]*")


class Incompatible(Exception):
    pass


class Unavailable(Exception):
    pass


def reference(pin):
    match = PIN.fullmatch(pin) if isinstance(pin, str) else None
    if not match:
        raise Incompatible("EXPECTED_SHA256_PIN")
    parts = match[1].split("/")
    if any(not re.fullmatch(r"[a-z0-9]+(?:(?:[._]|__|-+)[a-z0-9]+)*", part) for part in parts):
        raise Incompatible("INVALID_REPOSITORY")
    if len(parts) == 1:
        return "docker.io/library/" + pin
    if "." not in parts[0] and parts[0] != "localhost":
        return "docker.io/" + pin
    if parts[0] not in REGISTRIES:
        raise Incompatible("REGISTRY_NOT_REVIEWED")
    return pin


def image_config(ref, attempts, timeout):
    # Raw config retains Docker extensions such as Healthcheck, unlike the
    # conversion to OCI performed by plain "skopeo inspect --config".
    command = ["skopeo", "--override-os", "linux", "--override-arch", "amd64",
               "inspect", "--no-creds", "--tls-verify=true", "--config", "--raw",
               "docker://" + ref]
    for attempt in range(attempts):
        try:
            result = subprocess.run(command, stdin=subprocess.DEVNULL, capture_output=True,
                                    timeout=timeout, check=False)
        except subprocess.TimeoutExpired:
            reason = "REGISTRY_TIMEOUT"
        except OSError:
            raise Unavailable("SKOPEO_UNAVAILABLE") from None
        else:
            if result.returncode == 0:
                try:
                    metadata = json.loads(result.stdout)
                except (ValueError, RecursionError):
                    raise Unavailable("INVALID_METADATA_RESPONSE") from None
                if not isinstance(metadata, dict) or not isinstance(metadata.get("config"), dict):
                    raise Incompatible("IMAGE_CONFIG_MISSING")
                if (metadata.get("os"), metadata.get("architecture")) != ("linux", "amd64"):
                    raise Incompatible("LINUX_AMD64_NOT_SUPPORTED")
                return metadata["config"]
            # Never print arbitrary registry messages, credentials, or image env.
            error = result.stderr.lower()
            if b"no image found in" in error or b"no matching manifest" in error:
                raise Incompatible("LINUX_AMD64_NOT_SUPPORTED")
            if b"manifest unknown" in error or b"manifest_unknown" in error:
                reason = "DIGEST_UNAVAILABLE"
            elif b"toomanyrequests" in error or b"too many requests" in error or b"429" in error:
                reason = "REGISTRY_RATE_LIMIT"
            elif b"unauthorized" in error or b"denied" in error:
                reason = "ANONYMOUS_ACCESS_DENIED"
            else:
                reason = "REGISTRY_UNAVAILABLE"
        if attempt + 1 < attempts:
            time.sleep(2 ** (attempt + 1))
    raise Unavailable(reason)


def check_healthcheck(service, config):
    check = service.get("healthcheck") or {}
    if not isinstance(check, dict) or check.get("disable"):
        raise Incompatible("DEPENDENCY_HEALTHCHECK_DISABLED")
    test = check.get("test")
    if test is None:
        inherited = config.get("Healthcheck")
        test = inherited.get("Test") if isinstance(inherited, dict) else None
    elif isinstance(test, str):
        test = ["CMD-SHELL", test]
    if not (isinstance(test, list) and len(test) > 1 and test[0] in ("CMD", "CMD-SHELL")
            and isinstance(test[1], str) and test[1].strip()):
        raise Incompatible("DEPENDENCY_HEALTHCHECK_REQUIRED")


def check_postgres(config):
    env = config.get("Env")
    if not isinstance(env, list) or not all(isinstance(item, str) for item in env):
        raise Incompatible("POSTGRES_ENV_MISSING")
    values = dict(item.split("=", 1) for item in env if "=" in item)
    if values.get("PG_MAJOR") != "18":
        raise Incompatible("POSTGRES_MAJOR_CHANGED")
    if values.get("PGDATA") != "/var/lib/postgresql/18/docker":
        raise Incompatible("POSTGRES_PGDATA_CHANGED")
    if not isinstance(config.get("Volumes"), dict) or "/var/lib/postgresql" not in config["Volumes"]:
        raise Incompatible("POSTGRES_CLUSTER_VOLUME_CHANGED")
    entrypoint = config.get("Entrypoint")
    if not (isinstance(entrypoint, list) and entrypoint and isinstance(entrypoint[0], str)
            and entrypoint[0].split("/")[-1] == "docker-entrypoint.sh"):
        raise Incompatible("POSTGRES_INIT_ENTRYPOINT_CHANGED")


def plan(root):
    lock = json.loads((root / "config/image-lock.json").read_bytes())
    compose = yaml.safe_load((root / "docker-compose.yml").read_bytes())
    overlay = yaml.safe_load((root / "config/compose.dr.yaml").read_bytes())
    services, pins = compose["services"], overlay["services"]
    if (not all(isinstance(mapping, dict) for mapping in (lock, services, pins))
            or set(lock) != set(services) or set(lock) != set(pins) or "postgres" not in lock):
        raise Incompatible("SERVICE_SET_MISMATCH")
    groups, required = {}, set()
    for name, row in lock.items():
        if not isinstance(name, str) or not SERVICE.fullmatch(name):
            raise Incompatible("INVALID_SERVICE_NAME")
        if not all(isinstance(item, dict) for item in (row, services[name], pins[name])):
            raise Incompatible("INVALID_SERVICE_ENTRY")
        if row.get("platform") != PLATFORM or pins[name].get("platform") != PLATFORM:
            raise Incompatible(name + " PLATFORM_MISMATCH")
        if pins[name].get("image") != row.get("image"):
            raise Incompatible(name + " OVERLAY_DIGEST_MISMATCH")
        groups.setdefault(reference(row.get("image")), []).append(name)
        dependencies = services[name].get("depends_on")
        if isinstance(dependencies, dict):
            required.update(dep for dep, rule in dependencies.items()
                            if isinstance(rule, dict) and rule.get("condition") == "service_healthy")
    if not required <= services.keys():
        raise Incompatible("HEALTH_DEPENDENCY_UNKNOWN")
    return services, groups, required


def check(root, attempts, timeout):
    try:
        services, groups, required = plan(root)
    except Incompatible as error:
        print("INCOMPATIBLE", error)
        return 1
    except (OSError, KeyError, TypeError, ValueError, yaml.YAMLError):
        print("INCOMPATIBLE INVALID_RECOVERY_INPUT")
        return 1

    failed, unavailable = 0, 0
    with ThreadPoolExecutor(max_workers=4) as pool:
        futures = {ref: pool.submit(image_config, ref, attempts, timeout) for ref in groups}
        for ref, names in groups.items():
            for name in names:
                try:
                    config = futures[ref].result()
                    if name == "postgres":
                        check_postgres(config)
                    if name in required:
                        check_healthcheck(services[name], config)
                except Unavailable as error:
                    print("UNAVAILABLE", name, error, flush=True)
                    unavailable += 1
                except Incompatible as error:
                    print("INCOMPATIBLE", name, error, flush=True)
                    failed += 1
                else:
                    print("OK", name, PLATFORM, ref.split("@")[-1][:19], flush=True)
    print(f"services={len(services)} images={len(groups)} health_dependencies={len(required)} "
          f"incompatible={failed} unavailable={unavailable}")
    return 1 if failed else 2 if unavailable else 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--attempts", type=int, default=3, choices=range(1, 6))
    parser.add_argument("--timeout", type=int, default=45, help="seconds per registry attempt")
    args = parser.parse_args()
    if args.timeout < 1:
        parser.error("--timeout must be positive")
    return check(args.root, args.attempts, args.timeout)


if __name__ == "__main__":
    sys.exit(main())
