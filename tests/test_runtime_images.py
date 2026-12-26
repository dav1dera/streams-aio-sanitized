"""Offline checks for digest-based image compatibility. Never contact registries."""
from contextlib import redirect_stdout
import importlib.util
import io
import json
from pathlib import Path
import subprocess
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("runtime_images", ROOT / "scripts/check-runtime-images.py")
images = importlib.util.module_from_spec(spec)
spec.loader.exec_module(images)

PIN = "@sha256:" + "a" * 64
POSTGRES = {"Env": ["PG_MAJOR=18", "PGDATA=/var/lib/postgresql/18/docker"],
            "Entrypoint": ["docker-entrypoint.sh"],
            "Volumes": {"/var/lib/postgresql": {}}}
INHERITED = {"Healthcheck": {"Test": ["CMD-SHELL", "check-service"]}}


def response(config=None, arch="amd64", error=b""):
    metadata = {"os": "linux", "architecture": arch, "config": config if config is not None else {}}
    return subprocess.CompletedProcess([], int(bool(error)), json.dumps(metadata).encode(), error)


class RuntimeImages(unittest.TestCase):
    def test_digest_only_and_registry_scope(self):
        for name, expected in (("redis", "docker.io/library/redis"),
                               ("example/app", "docker.io/example/app"),
                               ("quay.io/org/image", "quay.io/org/image")):
            self.assertEqual(images.reference(name + PIN), expected + PIN)
        for ref in ("postgres:latest", "host.local/image" + PIN, "localhost/app" + PIN,
                    "example/app" + PIN + "\n", "user:secret@ghcr.io/a/b" + PIN,
                    "docker.io/../name" + PIN, "ghcr.io/team/image@sha256:abc"):
            with self.subTest(ref=ref), self.assertRaises(images.Incompatible):
                images.reference(ref)

    def test_read_only_raw_inspect_and_transient_errors(self):
        outcomes = [subprocess.TimeoutExpired("skopeo", 1), response(error=b"429"), response(INHERITED)]
        with mock.patch.object(images.subprocess, "run", side_effect=outcomes) as run, \
                mock.patch.object(images.time, "sleep") as sleep:
            self.assertEqual(images.image_config("docker.io/test/image" + PIN, 3, 5), INHERITED)
        self.assertEqual(sleep.call_count, 2)
        self.assertEqual(run.call_count, 3)
        for call in run.call_args_list:
            self.assertEqual(call.args[0], ["skopeo", "--override-os", "linux", "--override-arch",
                "amd64", "inspect", "--no-creds", "--tls-verify=true", "--config", "--raw",
                "docker://docker.io/test/image" + PIN])
            self.assertEqual(call.kwargs["timeout"], 5)

    def test_missing_platform_differs_from_unavailable_registry(self):
        for reply, error, code in (
                (response(arch="arm64"), images.Incompatible, "LINUX_AMD64_NOT_SUPPORTED"),
                (response(error=b"no image found in image index for architecture"),
                 images.Incompatible, "LINUX_AMD64_NOT_SUPPORTED"),
                (response(error=b"manifest unknown"), images.Unavailable, "DIGEST_UNAVAILABLE"),
                (response(error=b"unauthorized"), images.Unavailable, "ANONYMOUS_ACCESS_DENIED"),
                (response(error=b"unexpected EOF"), images.Unavailable, "REGISTRY_UNAVAILABLE")):
            with self.subTest(code=code), mock.patch.object(images.subprocess, "run", return_value=reply):
                with self.assertRaisesRegex(error, "^" + code + "$"):
                    images.image_config("docker.io/test/image" + PIN, 1, 5)
        with mock.patch.object(images.subprocess, "run", side_effect=FileNotFoundError()):
            with self.assertRaisesRegex(images.Unavailable, "SKOPEO_UNAVAILABLE"):
                images.image_config("docker.io/test/image" + PIN, 1, 5)

    def test_postgres_layout_and_init(self):
        images.check_postgres(POSTGRES)
        for field, value, reason in (
                ("Env", ["PG_MAJOR=19"], "MAJOR_CHANGED"),
                ("Env", ["PG_MAJOR=18", "PGDATA=/other"], "PGDATA_CHANGED"),
                ("Volumes", {"/var/lib/postgresql/data": {}}, "VOLUME_CHANGED"),
                ("Entrypoint", ["postgres"], "ENTRYPOINT_CHANGED")):
            with self.subTest(field=field), self.assertRaisesRegex(images.Incompatible, reason):
                images.check_postgres({**POSTGRES, field: value})

    def test_dependency_can_inherit_only_an_enabled_test(self):
        images.check_healthcheck({}, INHERITED)
        images.check_healthcheck({"healthcheck": {"interval": "3s"}}, INHERITED)
        images.check_healthcheck({"healthcheck": {"test": "echo OK"}}, {})
        for service, config in (({}, {}), ({}, {"Healthcheck": {"Test": ["NONE"]}}),
                                ({"healthcheck": {"disable": True}}, INHERITED),
                                ({"healthcheck": {"test": ["NONE"]}}, INHERITED)):
            with self.assertRaises(images.Incompatible):
                images.check_healthcheck(service, config)

    def test_current_lock_checks_every_service_and_deduplicates_digests(self):
        lock = json.loads((ROOT / "config/image-lock.json").read_bytes())
        expected = {images.reference(row["image"]) for row in lock.values()}
        with mock.patch.object(images, "image_config", return_value={**POSTGRES, **INHERITED}) as read, \
                redirect_stdout(io.StringIO()) as output:
            self.assertEqual(images.check(ROOT, 3, 45), 0)
        self.assertEqual({call.args[0] for call in read.call_args_list}, expected)
        self.assertEqual(read.call_count, len(expected))
        self.assertEqual({line.split()[1] for line in output.getvalue().splitlines()
                          if line.startswith("OK ")}, set(lock))

    def test_results_are_classified_and_do_not_leak_image_data(self):
        for result, status, message in ((response(error=b"secret-registry-detail"), 2, "UNAVAILABLE"),
                (response({"Env": ["PASSWORD=secret-registry-detail"]}), 1, "INCOMPATIBLE")):
            with mock.patch.object(images.subprocess, "run", return_value=result), \
                    redirect_stdout(io.StringIO()) as output:
                self.assertEqual(images.check(ROOT, 1, 5), status)
            self.assertIn(message, output.getvalue())
            self.assertNotIn("secret-registry-detail", output.getvalue())

    def test_drift_rejected_before_network(self):
        for key, value in (("image", "redis" + PIN), ("platform", "linux/arm64")):
            fake_pin = {"image": "postgres" + PIN, "platform": "linux/amd64"}
            lock = {"postgres": fake_pin}
            services = {"services": {"postgres": {}}}
            overlay = {"services": {"postgres": {**fake_pin, key: value}}}
            payloads = [json.dumps(doc).encode() for doc in (lock, services, overlay)]
            with mock.patch.object(Path, "read_bytes", side_effect=payloads), \
                    mock.patch.object(images, "image_config") as read, redirect_stdout(io.StringIO()):
                self.assertEqual(images.check(ROOT, 1, 5), 1)
                read.assert_not_called()


if __name__ == "__main__":
    unittest.main()
