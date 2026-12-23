"""What the deploy helper lets through. Needs docker compose, starts nothing.

    python3 -m unittest discover -s sandbox/tests
"""

import copy
import json
import os
import subprocess
import sys
import tempfile
import unittest
import zlib
from pathlib import Path
from unittest import mock

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import deploy  # noqa: E402

COMPOSE = """\
name: example
services:
  web:
    build: .
    environment: {MODE: "${MODE:-one}"}
    volumes: ["./data:/data"]
  db:
    image: example/db:1.0
"""


class Compose(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(os.path.realpath(folder.name))
        self.app = self.root / "work/app"
        (self.app / "data").mkdir(parents=True)
        (self.app / "compose.yml").write_text(COMPOSE)
        (self.app / "Dockerfile").write_text("FROM scratch\n")
        self.settings = copy.deepcopy(deploy.load_settings())
        self.settings["common"]["write"] = [str(self.root / "work")]
        patch = mock.patch.object(deploy, "STATE", self.root / "state")
        patch.start()
        self.addCleanup(patch.stop)

    def docker(self, *arguments):
        command, project = deploy.docker_command(self.settings, str(self.app), list(arguments))
        if project:
            self.addCleanup(project.close)
        return command

    def refused(self, *arguments, because=""):
        with self.assertRaises(deploy.Refused) as caught:
            self.docker(*arguments)
        self.assertIn(because, str(caught.exception))

    def test_manifest_can_only_be_read(self):
        self.assertEqual(self.docker("manifest", "inspect", "-v", "nginx:1"),
                         ["docker", "manifest", "inspect", "-v", "--", "nginx:1"])
        for command in (["push", "nginx:1"], ["create", "a", "b"], ["rm", "a"],
                        ["inspect", "--insecure", "nginx:1"]):
            with self.subTest(command):
                self.refused("manifest", *command)

    def approve(self):
        project = deploy.Project(self.settings, self.app)
        project.save_approval()
        project.close()

    def change(self, old, new):
        file = self.app / "compose.yml"
        text = file.read_text()
        self.assertIn(old, text)
        file.write_text(text.replace(old, new))

    def test_new_project_waits(self):
        self.refused("compose", "up", "-d", because="new project")
        self.assertEqual(len(list((self.root / "state/pending").iterdir())), 1)

    def test_owner_hears_of_it_once(self):
        news = []
        for _ in range(2):
            with self.assertRaises(deploy.NeedsOwner) as caught:
                self.docker("compose", "up")
            news.append(caught.exception.news)
        self.assertEqual(news[0][0], f"new project {self.app}")
        self.assertRegex(news[0][1], "^agentbox approve [0-9a-f]{6}$")
        self.assertIsNone(news[1])

    def test_message(self):
        token = self.root / "token"
        token.write_text("secret\n")
        self.settings["notify"] = {"server": "http://ntfy.test", "topic": "t",
                                   "token_file": str(token)}
        with mock.patch.object(deploy.urllib.request, "urlopen") as send:
            deploy.notify(self.settings, "claude", ("one\x1b[2K", "two"))
            request = send.call_args[0][0]
            send.side_effect = OSError
            with mock.patch("builtins.print") as log:
                deploy.notify(self.settings, "claude", ("x", "y"))
            self.assertNotIn("secret", str(log.call_args))
        body = json.loads(request.data)
        self.assertEqual((body["topic"], body["title"], body["message"]),
                         ("t", "Claude Code: one\\x1b[2K", "two"))
        self.assertEqual(request.get_header("Authorization"), "Bearer secret")

    def test_code_and_environment_are_free(self):
        self.approve()
        (self.app / "Dockerfile").write_text("FROM scratch\nLABEL a=b\n")
        (self.app / ".env").write_text("MODE=two\n")
        self.change("environment: {", "environment: {OTHER: x, ")
        self.assertEqual(self.docker("compose", "up", "--build")[-3:],
                         ["--build", "--detach", "--"])

    def test_settings_wait(self):
        for old, new in [("./data:/data", "/:/host"), ("build: .", "build: .\n    privileged: true"),
                         ("build: .", "build: .\n    ports: ['80:80']"),
                         ("build: .", "build: .\n    env_file: /etc/hostname"),
                         ("db:1.0", "db:1.1")]:
            with self.subTest(new):
                (self.app / "compose.yml").write_text(COMPOSE)
                self.approve()
                self.change(old, new)
                self.refused("compose", "up", because="changed settings")

    def test_environment_cannot_smuggle_settings(self):
        self.change("./data:/data", "${WHERE:-./data}:/data")
        self.approve()
        (self.app / ".env").write_text("WHERE=/\n")
        self.refused("compose", "up", because="changed settings")

    def test_links(self):
        self.approve()
        (self.app / "data").rmdir()
        (self.app / "data").symlink_to("/etc")
        self.refused("compose", "up", because="changed settings")
        (self.app / ".env").symlink_to("/etc/hostname")
        self.refused("compose", "up", because="cannot read")

    def test_other_files_are_refused(self):
        self.change("services:", "include: [other.yml]\nservices:")
        self.refused("compose", "up", because="pulls in other")
        self.refused("compose", "-f", "/etc/compose.yml", "up", because="not one of the folders")
        self.refused("compose", "--env-file", "/etc/hostname", "up", because="--env-file")

    def test_free_version(self):
        self.settings["deploy"]["projects"][str(self.app)] = {"free_version": True, "start": False}
        self.approve()
        self.change("db:1.0", "db:1.1")
        self.assertIn("create", self.docker("compose", "up", "-d"))
        self.change("example/db", "other/db")
        self.refused("compose", "up", because="changed settings")

    def test_grant_counts_once(self):
        self.approve()
        self.refused("compose", "down", "-v", because="approval")
        request = json.loads(next((self.root / "state/pending").iterdir()).read_text())
        (self.root / "state/grants").mkdir()
        (self.root / "state/grants" / request["key"]).touch()
        self.docker("compose", "down", "-v")
        self.refused("compose", "down", "-v", because="approval")

    def grant_all(self):
        (self.root / "state/grants").mkdir(exist_ok=True)
        for file in (self.root / "state/pending").iterdir():
            (self.root / "state/grants" / json.loads(file.read_text())["key"]).touch()
            file.unlink()

    def test_several_grants_come_together(self):
        self.approve()
        info = {"Config": {"Labels": {}}, "HostConfig": {"Privileged": True}, "Id": "x"}
        with mock.patch.object(deploy, "inspect_container",
                               side_effect=lambda name: {**info, "Name": f"/{name}"}), \
                mock.patch.object(deploy.Project, "containers", return_value=[]):
            for _ in range(2):
                self.refused("stop", "a", "b", because="approval")
                self.grant_all()
            self.docker("stop", "a", "b")
            self.refused("stop", "a", "b", because="approval")

    def test_critical_pull_asks_once(self):
        self.change("example/db:1.0", "example/db:latest\n    privileged: true")
        self.approve()
        self.refused("compose", "pull", because="approval")
        self.grant_all()
        self.docker("compose", "pull")

    def test_pull_counts_dependencies(self):
        self.change("build: .", "image: example/web:1.0\n    depends_on: [db]")
        self.change("example/db:1.0", "example/db:latest")
        self.approve()
        self.refused("compose", "pull", "--include-deps", "web", because="example/db:latest")
        self.refused("compose", "up", "--pull", "always", "web", because="example/db:latest")

    def test_docker_socket_makes_a_project_critical(self):
        self.change("./data:/data", "/var/run/docker.sock:/var/run/docker.sock")
        self.approve()
        self.refused("compose", "up", because="approval")
        self.refused("compose", "config", because="stay hidden")
        self.change("MODE:-one", "MODE:-two")
        self.refused("compose", "up", because="changed settings")

    def test_commands(self):
        for arguments in (["run", "x"], ["cp", "a", "b"], ["-H", "x", "ps"], ["volume", "rm", "x"],
                          ["compose", "run", "web"], ["exec", "--privileged", "x", "y"]):
            with self.subTest(arguments):
                self.refused(*arguments)
        self.assertEqual(self.docker("logs", "-fn5", "x"),
                         ["docker", "logs", "-f", "-n", "5", "--", "x"])


    def test_hidden_profile_waits(self):
        self.approve()
        self.change("  db:", "  evil: {image: 'x:1', profiles: [p], privileged: true}\n  db:")
        self.refused("compose", "--profile", "p", "up", because="changed settings")

    def test_provider_never_runs(self):
        self.change("build: .", "provider: {type: /bin/true}")
        for action in "down", "up", "config", "ps":
            self.refused("compose", action, because="provider")

    def test_label_files_stay_closed(self):
        for text in ("label_file: /etc/hostname", "<<: {label_file: /etc/hostname}"):
            (self.app / "compose.yml").write_text(COMPOSE.replace("build: .", text))
            self.refused("compose", "config", because="label_file")
        (self.app / "compose.yml").write_text(COMPOSE.replace(
            "web:\n", "web: !override\n").replace("build: .", "label_file: /etc/hostname"))
        self.refused("compose", "config", because="label_file")

    def test_changed_files_cannot_stop_containers(self):
        self.approve()
        self.docker("compose", "stop")
        self.change("build: .", "build: .\n    pre_stop: [{command: id, privileged: true}]")
        for action in "stop", "down", "restart", "kill", "rm":
            self.refused("compose", action, because="changed settings")

    def test_project_names_belong_to_a_folder(self):
        other = {"Name": "/x", "HostConfig": {}, "Config": {"Labels": {
            "com.docker.compose.project.working_dir": "/elsewhere"}}}
        answer = subprocess.CompletedProcess([], 0, "abc\n", "")
        real = subprocess.run
        with mock.patch.object(deploy, "inspect_container", return_value=other), \
                mock.patch.object(deploy.subprocess, "run", side_effect=lambda c, **k:
                                  answer if c[:2] == ["docker", "ps"] else real(c, **k)):
            self.refused("compose", "down", because="belongs to /elsewhere")

    def test_host_processes_ask_on_deploy(self):
        self.change("build: .", "build: .\n    pid: host")
        self.approve()
        self.refused("compose", "up", because="approval: docker compose up")
        self.docker("compose", "restart")
        self.docker("compose", "build")
        self.docker("compose", "config")

    def test_env_files(self):
        file = self.root / "values.env"
        self.settings["deploy"]["projects"][str(self.app)] = {"env_files": [str(file)]}
        self.approve()
        file.write_text("A=it's\n")
        self.refused("compose", "ps", because="quotes around A")
        file.write_text("A=abc#def\nB=x y # note\nC='a # b' # c\nexport D=\n")
        project = deploy.Project(self.settings, self.app)
        self.addCleanup(project.close)
        env = project.environment()
        self.assertEqual([env[k] for k in "ABCD"], ["abc#def", "x y", "a # b", ""])

    def test_build_contexts_cannot_become_links(self):
        self.change("build: .", "build: {context: ., additional_contexts: {shared: ./shared}}")
        (self.app / "shared").mkdir()
        self.approve()
        self.docker("compose", "build")
        (self.app / "shared").rmdir()
        (self.app / "shared").symlink_to("/etc")
        self.refused("compose", "build", because="changed settings")

    def test_mounted_files_stay_in_place(self):
        self.change("./data:/data", "./app.conf:/app.conf:ro")
        (self.app / "app.conf").touch()
        project = deploy.Project(self.settings, self.app)
        self.addCleanup(project.close)
        self.assertEqual(project.folders(), [str(self.app / "app.conf")])


class Containers(unittest.TestCase):
    def test_rules(self):
        settings = deploy.load_settings()

        def rule(name="x", mounts=(), **host):
            return deploy.container_rule(settings, {
                "Name": f"/{name}", "HostConfig": host, "Mounts": [{"Source": m} for m in mounts]})
        self.assertIsNone(rule(mounts=["/opt/stacks/x/data"]))
        self.assertEqual(rule("portainer"), "blocked")
        self.assertEqual(rule(mounts=["/var/run/docker.sock"]), "blocked")
        self.assertEqual(rule(mounts=["/"]), "blocked")
        self.assertEqual(rule(Privileged=True), "blocked")
        self.assertEqual(rule(PidMode="host"), "ask")

        def mount(source, writable):
            return deploy.container_rule(settings, {"Name": "/x", "HostConfig": {}, "Mounts": [
                {"Source": source, "RW": writable}]})
        for source in "/opt/stacks", "/opt/stacks/scripts", "/opt/stacks/webui/hooks/x":
            self.assertEqual((mount(source, True), mount(source, False)), ("blocked", None))
        self.assertIsNone(mount("/opt/stacks/webui/hooks2", True))


class Git(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.repo = os.path.realpath(folder.name)
        self.settings = {"common": {"write": [self.repo]}}
        self.git("init", "-q")
        for n in "ab":
            self.git("-c", "user.name=t", "-c", "user.email=t@example.com",
                     "-c", "core.hooksPath=/dev/null", "commit", "-q", "--allow-empty", "-m", n)
        self.old, self.new = self.git("rev-parse", "HEAD~1"), self.git("rev-parse", "HEAD")

    def git(self, *arguments):
        return subprocess.run(["git", "-C", self.repo, *arguments], check=True,
                              capture_output=True, text=True).stdout.strip()

    def push(self, *changes):
        data = b"".join(b"%04x%s" % (len(line) + 4, line) for line in (
            f"{old} {new} {ref}\0report-status".encode() for old, new, ref in changes))
        data += b"0000PACK"
        guard = deploy.PushFilter(lambda lines: deploy.check_push(self.settings, self.repo, lines))
        self.assertEqual(b"".join(guard.feed(data[i:i + 7]) for i in range(0, len(data), 7)), data)

    def test_push(self):
        self.push((self.old, self.new, "refs/heads/main"))
        self.push((deploy.NOTHING, self.new, "refs/heads/topic"))
        for change in [(self.new, self.old, "refs/heads/main"),
                       (self.new, deploy.NOTHING, "refs/heads/main"),
                       ("a" * 40, self.new, "refs/heads/main"),
                       (self.old, self.new, "refs/tags/v1")]:
            with self.subTest(change), self.assertRaises(deploy.Refused):
                self.push((deploy.NOTHING, self.new, "refs/heads/ok"), change)

    def test_shallow_and_private_clones(self):
        change = f"{self.old} {self.new} refs/heads/main".encode()
        deploy.check_push(self.settings, self.repo, [f"shallow {self.old}\n".encode(), change])
        with self.assertRaises(deploy.Refused) as caught:
            deploy.check_push(self.settings, "/tmp/elsewhere", [change])
        self.assertIn("exists only in the sandbox", str(caught.exception))
        deploy.check_push(self.settings, "/tmp/elsewhere", [
            f"{deploy.NOTHING} {self.new} refs/heads/new".encode()])

    def test_forged_history(self):
        unrelated = self.git("-c", "user.name=t", "-c", "user.email=t@example.com",
                             "commit-tree", "-m", "x", f"{self.new}^{{tree}}")
        push = (self.new, unrelated, "refs/heads/main")
        info = Path(self.repo, ".git/info")
        info.mkdir(exist_ok=True)
        (info / "grafts").write_text(f"{unrelated} {self.new}\n")
        with self.assertRaises(deploy.Refused):
            self.push(push)
        (info / "grafts").unlink()
        # A commit that names the right parent, stored under the hash of another one.
        body = subprocess.run(["git", "-C", self.repo, "cat-file", "commit", unrelated],
                              capture_output=True, check=True).stdout
        tree, rest = body.split(b"\n", 1)
        body = tree + f"\nparent {self.new}\n".encode() + rest
        file = Path(self.repo, ".git/objects", unrelated[:2], unrelated[2:])
        file.unlink()
        file.write_bytes(zlib.compress(b"commit %d\0" % len(body) + body))
        with self.assertRaises(deploy.Refused):
            self.push(push)

    def test_only_github(self):
        deploy.git_command("git@github.com", "git-upload-pack 'a/b.git'")
        for host, command in [("example.com", "git-upload-pack 'a/b'"),
                              ("github.com", "git-upload-pack 'a/b'; id"), ("github.com", "id")]:
            with self.subTest(command), self.assertRaises(deploy.Refused):
                deploy.git_command(host, command)


if __name__ == "__main__":
    unittest.main()
