import importlib.metadata
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

SPEC = importlib.util.spec_from_file_location(
    "security_watch_collect", Path(__file__).with_name("security-watch-collect.py")
)
watch = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(watch)
URL = "https://github.com/example/app/security/advisories/GHSA-abcd-1234-5678"


def inventory():
    return {
        "host": {"packages": []},
        "components": [{"id": "app", "image": "example/app:1.0.0", "version": "1.0.0"}],
        "packages": [], "coverage_gaps": [],
    }


class InventoryTests(unittest.TestCase):
    def test_python_probe_includes_brotli_bindings_and_skips_missing_packages(self):
        self.assertTrue({"brotli", "brotlicffi"}.issubset(watch.PYTHON_PACKAGES))
        packages = {"brotli": "1.0.0", "brotlicffi": "1.0.0.1"}

        def installed_version(name):
            if name not in packages:
                raise importlib.metadata.PackageNotFoundError(name)
            return packages[name]

        with patch.object(importlib.metadata, "version", side_effect=installed_version), \
             patch.object(watch.sys, "argv", ["probe", *watch.PYTHON_PACKAGES]), \
             patch("builtins.print") as output:
            exec(watch.PROBE_PYTHON, {})
        output.assert_called_once_with(json.dumps(packages))

    def test_brotli_metadata_is_collected_for_paperless_and_calibre(self):
        config = json.loads(Path(watch.__file__).with_suffix(".json").read_text())
        names = ["paperless-webserver-1", "calibre-web"]
        self.assertTrue(set(names).issubset(config["python_containers"]))
        packages = {"brotli": "1.0.0", "brotlicffi": "1.0.0.1"}

        def command(args, **kwargs):
            if args[0] == "uname":
                return "1.2.3\n"
            if args[0] == "dpkg-query":
                return ""
            if args[0] == "apt":
                return "Listing...\n"
            if args[:3] == ["docker", "ps", "-aq"]:
                return "\n".join(names)
            if args[:2] == ["docker", "inspect"]:
                return "\n".join(json.dumps({
                    "id": "/" + name, "image": "example/app:1.0.0", "state": "running",
                    "image_id": "sha256:abc", "network": "bridge", "ports": {},
                }) for name in names)
            if args[:3] == ["docker", "image", "inspect"]:
                return json.dumps({"version": None, "source": None, "revision": None})
            if args[:2] == ["docker", "exec"]:
                self.assertEqual(args[3:7], ["python", "-B", "-c", watch.PROBE_PYTHON])
                self.assertEqual(args[7:], list(watch.PYTHON_PACKAGES))
                return json.dumps(packages)
            raise AssertionError(args)

        with patch.object(watch, "command", side_effect=command):
            value = watch.collect_local_inventory(config)
        self.assertEqual(value["packages"], [
            {"component": name, "ecosystem": "PyPI", "name": package,
             "version": installed, "source": "runtime Python metadata"}
            for name in names for package, installed in packages.items()
        ])
        self.assertEqual(len(value["package_probes"]), 2)
        for probe in value["package_probes"]:
            self.assertIn("brotlicffi", probe["names"])
            self.assertNotIn("brotlicffi", probe["missing"])
            self.assertIn("cryptography", probe["missing"])

        with patch.object(watch, "command", side_effect=lambda args, **kw:
                          "[]" if args[:2] == ["docker", "exec"] else command(args, **kw)):
            failed = watch.collect_local_inventory(config)
        self.assertEqual(failed["package_probes"], [])
        self.assertEqual(failed["packages"], [])
        self.assertTrue(any("Python runtime versions could not be read" in gap for gap in failed["coverage_gaps"]))

    def test_remote_collector_contains_only_fixed_inventory_code(self):
        config = {"host_alias": "remote", "host_packages": [], "exposure": {}, "python_containers": []}
        source = watch.remote_collector_source(config)
        compile(source, "remote-collector", "exec")
        for forbidden in ("MISTRAL", "read_key", "request_json", "research(", "ssh", "setup_agent"):
            self.assertNotIn(forbidden, source)
        namespace = {}
        # Load definitions without running the final collection call.
        exec(source.rsplit("print(json.dumps", 1)[0], namespace)
        self.assertIn("collect_local_inventory", namespace)
        self.assertNotIn("collect_inventory", namespace)

    def test_ssh_inventory_is_namespaced_and_targets_are_not_forwarded(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "hosts.json"
            path.write_text(json.dumps([{"alias": "remote", "target": "user@private.example"}]))
            remote = inventory()
            remote.update(collected_at="2026-10-23T00:00:00Z", host={"alias": "remote", "packages": [{"name": "openssl", "version": "3.0.0"}], "kernel": "6.1.0", "release": "12"})
            remote["packages"] = [{"component": "app", "ecosystem": "PyPI", "name": "example", "version": "1.0.0"}]
            config = {"host_alias": "main", "host_packages": [], "remote_hosts_file": str(path)}
            with patch.object(watch, "collect_local_inventory", return_value=inventory()), \
                 patch.object(watch, "remote_collector_source", return_value="collect_local_inventory"), \
                 patch.object(watch.subprocess, "run", return_value=SimpleNamespace(stdout=json.dumps(remote))) as ssh:
                result = watch.collect_inventory(config)
            args = ssh.call_args.args[0]
            self.assertIn("BatchMode=yes", args)
            self.assertIn("StrictHostKeyChecking=yes", args)
            self.assertIn("ForwardAgent=no", args)
            self.assertIn("ClearAllForwardings=yes", args)
            self.assertEqual(ssh.call_args.kwargs["timeout"], 120)
            self.assertIn("collect_local_inventory", ssh.call_args.kwargs["input"])
            self.assertNotIn("private.example", json.dumps(result))
            self.assertNotIn('"target"', json.dumps(result))
            versions = {p["component"]: {p["version"]} for p in result["packages"]}
            for remote_host in result["remote_hosts"]:
                versions["host:" + remote_host["alias"]] = set()
                for package in remote_host["host"]["packages"]:
                    versions["host:" + remote_host["alias"] + ":" + package["name"]] = {package["version"]}
            self.assertEqual(versions["remote:app"], {"1.0.0"})
            self.assertEqual(versions["host:remote:openssl"], {"3.0.0"})
            self.assertIn("host:remote", versions)

    def test_ssh_failure_keeps_main_inventory_and_hides_stderr(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "hosts.json"
            path.write_text(json.dumps([{"alias": "remote", "target": "user@private.example"}]))
            error = watch.subprocess.CalledProcessError(255, ["ssh"], stderr="private.example SECRET")
            with patch.object(watch, "collect_local_inventory", return_value=inventory()), \
                 patch.object(watch, "remote_collector_source", return_value="fixed collector"), \
                 patch.object(watch.subprocess, "run", side_effect=error):
                result = watch.collect_inventory({"host_alias": "main", "host_packages": [], "remote_hosts_file": str(path)})
            self.assertEqual(result["components"], inventory()["components"])
            self.assertEqual(len(result["collection_errors"]), 1)
            self.assertNotIn("SECRET", json.dumps(result))
            self.assertNotIn("private.example", json.dumps(result))

    def test_invalid_remote_targets_are_not_executed(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "hosts.json"
            for target in ("-oProxyCommand=bad", "user@host; bad", "host\nother"):
                path.write_text(json.dumps([{"alias": "remote", "target": target}]))
                with patch.object(watch, "collect_local_inventory", return_value=inventory()), \
                     patch.object(watch.subprocess, "run") as ssh:
                    result = watch.collect_inventory({"host_alias": "main", "host_packages": [], "remote_hosts_file": str(path)})
                ssh.assert_not_called()
                self.assertTrue(result["collection_errors"])

    def test_version_hints_reject_floating_tags_and_unsafe_values(self):
        for value in ["latest", "main", "stable", "1.0.0\nSECRET", "/opt/secrets/key"]:
            self.assertIsNone(watch.version(value))
        self.assertEqual(watch.version("v1.2.3"), "1.2.3")
        self.assertEqual(watch.version("1:9.6p1-3ubuntu13.20"), "1:9.6p1-3ubuntu13.20")

    def test_probe_version_keeps_v_prefixed_releases(self):
        # "version v1.0.1" has no word boundary between "v" and "1"; a bare
        # \b form would capture the tail "0.1" instead of the release.
        self.assertEqual(watch.probe_version("AdGuard Home, version v1.0.1"), "1.0.1")
        self.assertEqual(watch.probe_version("Redis server v=7.4.0 (Built...)"), "7.4.0")
        self.assertEqual(watch.probe_version("cloudflared version 2026.10.0"), "2026.10.0")
        self.assertIsNone(watch.probe_version("no release number in this output"))

    def test_inherited_base_labels_are_not_application_versions(self):
        self.assertFalse(watch.label_matches_image("training-log:local", "https://github.com/astral-sh/uv"))
        self.assertFalse(watch.label_matches_image("storyteller:latest", None))
        self.assertTrue(watch.label_matches_image("ghcr.io/immich-app/immich-server:release", "https://github.com/immich-app/immich"))

    def test_private_image_domains_are_not_disclosed(self):
        self.assertEqual(watch.image_reference("192.168.0.10:5000/private/app:1"), "private-image")
        self.assertEqual(watch.image_reference("private.example/app:1"), "private-image")
        self.assertEqual(watch.image_reference("ghcr.io/open-webui/open-webui:v0.12.3"), "ghcr.io/open-webui/open-webui:v0.12.3")
        self.assertEqual(watch.image_reference("image:1?token=secret"), "local-image")

    def test_exposure_does_not_assume_unpublished_means_private(self):
        self.assertIn("unknown", watch.exposure({}, "bridge"))
        self.assertIn("unknown", watch.exposure({}, "host"))
        bindings = {"80/tcp": [{"HostIp": "127.0.0.1", "HostPort": "1234"}]}
        self.assertIn("loopback", watch.exposure(bindings, "bridge"))
        self.assertNotIn("127.0.0.1", watch.exposure(bindings, "bridge"))
        self.assertEqual(watch.exposure({}, "bridge", "Cloudflare Access"), "Cloudflare Access")

    def test_collector_uses_allowlisted_fields_not_docker_environment(self):
        config = {"host_alias": "main", "host_packages": [], "exposure": {}, "python_containers": []}
        docker_row = {"id": "/app", "image": "private.example/private/app:latest", "state": "running",
                      "image_id": "sha256:abc", "network": "bridge", "ports": {}}
        calls = []

        def command(args, **kwargs):
            calls.append(args)
            if args == ["uname", "-r"]:
                return "1.2.3\n"
            if args[0] == "dpkg-query":
                return ""
            if args[0] == "apt":
                return "Listing...\n"
            if args[:3] == ["docker", "ps", "-aq"]:
                return "abc\n"
            if args[:2] == ["docker", "inspect"]:
                return json.dumps(docker_row)
            if args[:3] == ["docker", "image", "inspect"]:
                return json.dumps({"version": "DO_NOT_SEND_SECRET", "source": None, "revision": "not-a-revision"})
            raise AssertionError(args)

        with patch.object(watch, "command", side_effect=command):
            value = watch.collect_inventory(config)
        text = json.dumps(value)
        self.assertNotIn("DO_NOT_SEND_SECRET", text)
        self.assertNotIn("private.example", text)
        self.assertNotIn("image_id", text)
        self.assertNotIn("Config.Env", str(calls))
        self.assertEqual(value["components"][0]["version"], "unknown")


class ApiTests(unittest.TestCase):
    def test_read_key_reads_a_single_secret_value(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "token"
            path.write_text("test-token\n")
            self.assertEqual(watch.read_key(path), "test-token")
            path.write_text("two\nlines\n")
            with self.assertRaises(watch.WatchError):
                watch.read_key(path)
        with self.assertRaises(watch.WatchError):
            watch.read_key("/nonexistent/credential")

    def test_public_source_urls_exclude_local_or_credentialed_links(self):
        for value in ["http://example.com", "https://127.0.0.1/", "https://server.local/", "https://a:b@example.com", "https://[", "https://example.com/\nTitle: injected"]:
            self.assertFalse(watch.public_url(value))
        self.assertTrue(watch.public_url(URL))

    def test_advisory_failure_is_explicit_not_empty_all_clear(self):
        data = inventory()
        data["packages"] = [{"component": "app", "ecosystem": "PyPI", "name": "example", "version": "1.0.0"}]
        with patch.object(watch, "request_json", side_effect=watch.WatchError("network failure")):
            checks = watch.advisory_checks(data)
        self.assertEqual(len(checks["errors"]), 2)

    def test_osv_query_receipts_require_whole_valid_response(self):
        data = inventory()
        package = {"component": "app", "name": "brotli", "ecosystem": "PyPI", "version": "1.2.1"}
        data["packages"] = [package]
        feed = {"vulnerabilities": [], "catalogVersion": "test"}
        for results, expected in [([{}], [{**package, "advisories": []}]),
                                  ([], []), ([{"vulns": "invalid"}], []),
                                  ([{"vulns": [{"id": "A-1"}], "next_page_token": "x"}], [])]:
            with patch.object(watch, "request_json", side_effect=[{"results": results}, feed]):
                checks = watch.advisory_checks(data)
            self.assertEqual(checks["osv_queries"], expected)
            if not expected:
                self.assertTrue(checks["errors"])

    def test_notify_sends_body_with_bearer_token_and_priority(self):
        message = "Example findings body."
        with tempfile.TemporaryDirectory() as directory:
            token = Path(directory) / "token"
            token.write_text("test-token\n")
            config = {"ntfy_token_file": str(token), "ntfy_url": "http://localhost/topic"}
            with patch.object(watch, "build_opener") as opener:
                watch.notify(config, message, urgent=True)
        request = opener.return_value.open.call_args.args[0]
        self.assertEqual(request.data, message.encode())
        self.assertEqual(request.get_header("Authorization"), "Bearer test-token")
        self.assertEqual(request.get_header("Priority"), "high")

    def test_notification_transport_refuses_silent_truncation(self):
        with patch.object(watch, "read_key") as credential, patch.object(watch, "build_opener") as opener:
            with self.assertRaises(watch.WatchError):
                watch.notify({}, "\u754c" * 1200)
        credential.assert_not_called()
        opener.assert_not_called()


BRANCH_LISTING = ("origin/dependabot/docker_compose/paperless/library/postgres-18\t2026-10-24\tb1573cca\n"
                  "origin/dependabot/docker_compose/engram/postgres-18-alpine\t2026-10-25\t17aaa369\n")


BRANCHES = [{"branch": "dependabot/docker_compose/paperless/library/postgres-18", "opened": "2026-10-24", "tip": "b1573cca"},
            {"branch": "dependabot/docker_compose/engram/postgres-18-alpine", "opened": "2026-10-25", "tip": "17aaa369"}]


class ReceiptRowTests(unittest.TestCase):
    def test_distro_build_markers(self):
        """Only genuine distro-archive builds get distro receipts."""

        ubuntu = "Ubuntu:24.04"
        self.assertTrue(watch._distro_build(ubuntu, "3.0.13-0ubuntu3.17"))
        self.assertTrue(watch._distro_build(ubuntu, "1:9.6p1-3ubuntu13.20"))
        self.assertTrue(watch._distro_build(ubuntu, "1.1.0-2ubuntu0.1"))
        self.assertTrue(watch._distro_build("Debian:13", "8.14.1-2+deb13u7"))
        self.assertTrue(watch._distro_build("Debian:13", "8.4.28-1~deb13u1"))
        # Third-party builds never carry the distro revision marker.
        self.assertFalse(watch._distro_build(ubuntu, "26.14.0-1nodesource1"))
        self.assertFalse(watch._distro_build(ubuntu, "5:29.10.1-1~ubuntu.24.04~noble"))
        self.assertFalse(watch._distro_build(ubuntu, "2.4.2-4~ubuntu.24.04~noble"))
        self.assertFalse(watch._distro_build(ubuntu, "1.104.7"))
        self.assertFalse(watch._distro_build(ubuntu, "7.2.15-76070215.202611011338~24.04~3bf1542"))
        self.assertFalse(watch._distro_build("Debian:13", "1.104.7"))

    def test_pop_os_maps_to_ubuntu_ecosystem(self):
        self.assertEqual(watch.distro_ecosystem("pop", "24.04"), "Ubuntu:24.04")
        self.assertEqual(watch.distro_ecosystem("debian", "13"), "Debian:13")
        self.assertIsNone(watch.distro_ecosystem("arch", "rolling"))

    def test_host_receipts_query_by_source_and_skip_upstream_builds(self):
        data = inventory()
        data["host"] = {
            "alias": "main",
            "distribution": "ubuntu",
            "release": "24.04",
            "packages": [
                {"name": "libssl3t64:amd64", "version": "3.0.13-0ubuntu3.17", "source": "openssl"},
                {"name": "libssl3t64:i386", "version": "3.0.13-0ubuntu3.17", "source": "openssl"},
                {"name": "nodejs:amd64", "version": "26.14.0-1nodesource1", "source": "nodejs"},
                {"name": "docker-ce:amd64", "version": "5:29.10.1-1~ubuntu.24.04~noble", "source": "docker-ce"},
            ],
        }
        requests = []

        def fake(url, payload=None, retry=False):
            if url == watch.OSV:
                requests.append(payload)
                return {"results": [{"vulns": []}] * len(payload["queries"])}
            return {"vulnerabilities": [], "catalogVersion": "test"}

        with patch.object(watch, "request_json", side_effect=fake):
            checks = watch.advisory_checks(data)
        # One query per distinct package: the i386 row dedupes against amd64.
        self.assertEqual(len(requests[0]["queries"]), 1)
        # OSV distro data is source-indexed: the query uses the dpkg source
        # name with the binary version.
        self.assertEqual(requests[0]["queries"][0]["package"]["name"], "openssl")
        self.assertEqual(requests[0]["queries"][0]["version"], "3.0.13-0ubuntu3.17")
        # Upstream builds are routine skips, never errors and never clean.
        self.assertEqual(checks["errors"], [])
        statuses = {row["name"]: row["status"] for row in checks["receipts"]["queries"]}
        self.assertEqual(statuses["libssl3t64"], "ok")
        self.assertEqual(statuses["nodejs"], "upstream")
        self.assertEqual(statuses["docker-ce"], "upstream")
        upstream = [r for r in checks["receipts"]["queries"] if r["status"] == "upstream"]
        self.assertTrue(all("note" in r for r in upstream))
        # The receipt keeps the binary name for orchestrator joins and
        # records the queried source name.
        joined = [r for r in checks["receipts"]["queries"] if r["status"] == "ok"][0]
        self.assertEqual(joined["name"], "libssl3t64")
        self.assertEqual(joined["queried"], "openssl")

    def test_raspberry_pi_rebuilds_are_queried_as_the_debian_version(self):
        data = inventory()
        data["host"] = {
            "alias": "pi", "distribution": "debian", "release": "13",
            "packages": [
                {"name": "libc6:arm64", "version": "2.41-12+rpt2+deb13u6", "source": "glibc"},
            ],
        }
        requests = []

        def fake(url, payload=None, retry=False):
            if url == watch.OSV:
                requests.append(payload)
                return {"results": [{"vulns": []}] * len(payload["queries"])}
            return {"vulnerabilities": [], "catalogVersion": "test"}

        with patch.object(watch, "request_json", side_effect=fake):
            checks = watch.advisory_checks(data)
        self.assertEqual(requests[0]["queries"][0]["version"], "2.41-12+deb13u6")
        # The receipt keeps the installed version for the join.
        self.assertEqual(
            checks["receipts"]["queries"][0]["version"], "2.41-12+rpt2+deb13u6"
        )

    def test_unknown_distro_hosts_fall_back_to_error(self):
        data = inventory()
        data["host"] = {
            "alias": "exotic",
            "distribution": "arch",
            "release": "rolling",
            "packages": [{"name": "openssl", "version": "3.5.1", "source": "openssl"}],
        }
        with patch.object(watch, "request_json", side_effect=[{"vulnerabilities": [], "catalogVersion": "test"}]):
            checks = watch.advisory_checks(data)
        self.assertTrue(checks["errors"])
        row = checks["receipts"]["queries"][0]
        self.assertEqual(row["status"], "error")
        self.assertIn("ecosystem unknown", row["error"])

    def test_detail_fetches_interleave_across_components(self):
        data = inventory()
        data["packages"] = [
            {"component": "app", "ecosystem": "PyPI", "name": "alpha", "version": "1.0.0"},
            {"component": "worker", "ecosystem": "PyPI", "name": "beta", "version": "2.0.0"},
        ]
        first = [{"vulns": [{"id": f"GHSA-aaaa-000{i}"} for i in range(3)]}]
        second = [{"vulns": [{"id": "GHSA-bbbb-0001"}]}]

        def fake(url, payload=None, retry=False):
            if url == watch.OSV:
                return {"results": first + second}
            return {"vulnerabilities": [], "catalogVersion": "test"}

        fetched = []

        def detail(identifier, deadline=None):
            fetched.append(identifier)
            return {"url": "https://osv.dev/vulnerability/" + identifier, "fetched": True}

        with patch.object(watch, "request_json", side_effect=fake), \
             patch.object(watch, "_advisory_detail", side_effect=detail), \
             patch.object(watch, "RECEIPT_DETAIL_CAP", 2):
            checks = watch.advisory_checks(data)
        # Round-robin: the single advisory of the second component must not
        # be starved by the three advisories of the first.
        self.assertEqual(sorted(fetched), ["GHSA-aaaa-0000", "GHSA-bbbb-0001"])
        self.assertEqual(len(checks["receipts"]["advisory_details"]), 4)


class ReleaseFixTests(unittest.TestCase):
    def test_every_branch_of_one_package_keeps_its_fix(self):
        def branch(start, fixed):
            return {"package": {"ecosystem": "PyPI", "name": "mcp"},
                    "ranges": [{"events": [{"introduced": start}, {"fixed": fixed}]}]}

        releases = watch._releases({"affected": [branch("1.8.0", "1.30.0"), branch("2.0.0", "2.2.0")]})
        self.assertEqual(releases["PyPI|mcp"]["fixes"], ["1.30.0", "2.2.0"])

    def test_kernel_ranges_are_read_whole_or_not_at_all(self):
        def record(*events):
            return {"affected": [{"package": {"ecosystem": "Linux", "name": "Kernel"},
                                  "ranges": [{"type": "ECOSYSTEM", "events": list(events)}]}]}

        self.assertEqual(
            watch._kernel_ranges(record({"introduced": "6.13.0"}, {"fixed": "6.18.65"})),
            [["6.13.0", "6.18.65"]],
        )
        self.assertEqual(
            watch._kernel_ranges(record({"introduced": "6.13.0"}, {"last_affected": "6.18.1"})), []
        )

    def test_fix_and_priority_are_read_per_release(self):
        def affected(ecosystem, name, fixed=None, urgency=None):
            events = [{"introduced": "0"}] + ([{"fixed": fixed}] if fixed else [])
            entry = {"package": {"ecosystem": ecosystem, "name": name}, "ranges": [{"events": events}]}
            if urgency:
                entry["ecosystem_specific"] = {"urgency": urgency}
            return entry

        record = {"affected": [
            affected("Debian:12", "openssh", "1:9.2p1-2+deb12u9"),
            affected("Debian:13", "openssh", urgency="unimportant"),
            affected("Ubuntu:Pro:24.04:LTS", "openssh", "1:9.6p1-pro"),
            affected("Ubuntu:24.04:LTS", "openssh"),
            affected("PyPI", "Foo_Bar", "2.0"),
        ], "severity": [{"type": "Ubuntu", "score": "medium"}]}
        with patch.object(watch, "request_json", return_value=record):
            releases = watch._advisory_detail("X")["releases"]
        self.assertEqual(releases["Debian:13|openssh"], {"fixed": "", "fixes": [], "priority": "unimportant"})
        self.assertEqual(releases["Debian:12|openssh"]["fixed"], "1:9.2p1-2+deb12u9")
        self.assertEqual(releases["Ubuntu:24.04|openssh"], {"fixed": "", "fixes": [], "priority": "medium"})
        self.assertEqual(releases["PyPI|foo-bar"]["fixed"], "2.0")


class DependabotBranchTests(unittest.TestCase):
    def test_fetch_scopes_the_refspec_and_normalizes_entries(self):
        with patch.object(watch, "command", side_effect=[None, BRANCH_LISTING]) as git:
            entries, gap = watch.collect_dependabot()
        self.assertIsNone(gap)
        self.assertEqual(entries, BRANCHES)
        self.assertEqual(git.call_args_list[0].args[0][-1], watch.DEPENDABOT_REFSPEC)
        self.assertIn("--prune", git.call_args_list[0].args[0])

    def test_fetch_failure_is_an_explicit_gap_never_a_false_all_clear(self):
        with patch.object(watch, "command", side_effect=watch.WatchError("no network")):
            entries, gap = watch.collect_dependabot()
        self.assertEqual(entries, [])
        self.assertIn("unknown", gap)

    def test_malformed_listing_rows_are_skipped_not_fatal(self):
        listing = BRANCH_LISTING + "origin/dependabot/docker_compose/orphan\n\n"
        with patch.object(watch, "command", side_effect=[None, listing]):
            entries, gap = watch.collect_dependabot()
        self.assertIsNone(gap)
        self.assertEqual(entries, BRANCHES)


if __name__ == "__main__":
    unittest.main()
