import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile
import time
import unittest
from types import SimpleNamespace
from unittest.mock import patch, Mock

from hcm import discovery, inventory, models, privilege


class InventoryTest(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.home = Path(root.name).resolve()
        self.state = self.home / "state"
        self.state.mkdir(mode=0o700)

    def test_docker_install_uses_same_absence_checks_as_inventory(self):
        evidence = {"packageStates": dict.fromkeys(discovery.DOCKER_PACKAGES, "absent"),
                    "paths": [], "socketState": "absent", "snapState": "absent"}
        with patch.object(discovery, "docker_evidence", return_value=evidence):
            self.assertEqual(privilege.docker_plan()["actions"], [
                ["/usr/bin/apt-get", "install", "-y", "--no-remove", "docker.io"]])
            evidence["packageStates"]["docker.io"] = "config-files"
            self.assertEqual(discovery.docker_absence(evidence), "docker-io-residue")
            with self.assertRaises(ValueError):
                privilege.docker_plan()
            evidence["snapState"] = "unknown"
            self.assertEqual(discovery.docker_absence(evidence), "unverified")
            evidence["snapState"] = "absent"
            evidence["packageStates"]["docker.io"] = "absent"
            evidence["paths"] = ["/usr/local/bin/docker"]
            with self.assertRaises(ValueError):
                privilege.docker_plan()

    @patch.object(discovery, "path_state", return_value=object())
    @patch.object(discovery, "query")
    def test_snap_catalog_distinguishes_empty_installations_from_failure(self, query, path_state):
        for output, state in (
            ("No snaps are installed yet. Try 'snap install hello-world'.", "absent"),
            ("", "absent"),
            ("Name Version Rev Tracking Publisher Notes\ncore 1 1 stable canonical -", "absent"),
            ("Name Version Rev Tracking Publisher Notes\ndocker 1 1 stable canonical -", "installed"),
            ("unexpected output", "invalid"),
            (None, "unknown"),
        ):
            with self.subTest(output=output):
                query.return_value = output
                self.assertEqual(discovery.docker_snap_state(), state)
        self.assertEqual(query.call_args.args[0], ["/usr/bin/snap", "list"])
        self.assertEqual(query.call_args.kwargs["env"]["LC_ALL"], "C")

    def test_docker_inspection_failures_are_distinct_from_invalid_records(self):
        import stat
        socket = SimpleNamespace(st_mode=stat.S_IFSOCK, st_uid=0)
        for listing, snap, allowed in [
            (None, None, True), (None, "", True), ("docker.io installed", None, True),
            ("docker.io installed\ndocker.io installed", None, False),
            ("docker.io half-installed", None, False), ("docker.io config-files", None, True),
            ("docker.io config-files\ndocker-ce installed", None, True),
            ("docker.io", None, False), (None, "invalid", False),
        ]:
            with (self.subTest(listing=listing, snap=snap),
                  patch.object(discovery, "path_state", return_value=socket),
                  patch.object(discovery, "query", side_effect=[listing, snap])):
                evidence = discovery.docker_evidence()
                self.assertEqual(discovery.docker_absence(evidence), "unverified")
                self.assertEqual(evidence["inspectionFailureOnly"], allowed)
                with patch.object(discovery, "docker_evidence", return_value=evidence), self.assertRaises(ValueError):
                    privilege.docker_plan()

    def test_container_states_preserve_unknown_counts(self):
        self.assertEqual(discovery.docker_container_counts(""), {"active": 0, "inactive": 0})
        self.assertEqual(discovery.docker_container_counts("state:running\nstate:paused\nstate:exited"),
                         {"active": 2, "inactive": 1})
        for value in (None, "state:", "state:\nstate:running", "state:running\nstate:"):
            with self.subTest(value=value):
                self.assertIsNone(discovery.docker_container_counts(value))

    @unittest.skipIf(os.getuid() == 0, "The privileged launcher requires an ordinary user")
    def test_saved_docker_removal_refuses_in_terminal(self):
        for replace in (False, True):
            with self.subTest(replace=replace):
                reviewed = {"kind": "docker-remove", "package": "docker-ce", "replace": replace}
                code = privilege.code_for(reviewed)
                path = self.state / f"privilege-{code}.json"
                original = {"status": "pending", "plan": reviewed}
                privilege.write_record(path, original)
                # This gives the real launcher a controlling terminal. The inert saved plan has no actions.
                command = shlex.join([sys.executable, "-m", "hcm.privilege", str(self.state), code])
                result = subprocess.run(["/usr/bin/script", "-q", "-e", "-c", command, "/dev/null"],
                                        input="\n", text=True, capture_output=True, timeout=10)
                self.assertEqual(result.returncode, 1)
                self.assertIn(privilege.DOCKER_REMOVAL_RETIRED, result.stdout)
                self.assertEqual(json.loads(path.read_text()), original)
                self.assertFalse((self.state / f"claim-{code}").exists())

    def test_partial_install_requires_safe_directory_and_absent_unit(self):
        from hcm import managed_service
        code, unit = self.home / "code", self.home / "unit"
        with patch.object(managed_service, "CODE", code), patch.object(managed_service, "UNIT_PATH", unit):
            self.assertEqual(inventory.managed_installation(), "Missing")
            code.mkdir()
            if os.getuid():
                self.assertEqual(inventory.managed_installation(), "Review required")
            directory = SimpleNamespace(st_mode=0o40755, st_uid=0)
            service = SimpleNamespace(st_mode=0o100644, st_uid=0)
            with patch.object(Path, "lstat", side_effect=[FileNotFoundError(), directory]):
                self.assertEqual(inventory.managed_installation(), "Incomplete")
            with patch.object(Path, "lstat", side_effect=[service, directory]):
                self.assertEqual(inventory.managed_installation(), "Installed")
            with patch.object(Path, "lstat", side_effect=[service, FileNotFoundError()]):
                self.assertEqual(inventory.managed_installation(), "Review required")

    def file(self, name, contents=""):
        path = self.home / name
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        path.write_text(contents)
        path.chmod(0o600)
        return path

    def test_apt_policy_compares_only_matching_local_package_versions(self):
        installed = "1:2.3-1ubuntu2"

        def policy(candidate, shown=installed, header="libatomic1:amd64"):
            return f"{header}:\n  Installed: {shown}\n  Candidate: {candidate}"

        for raw, state in (
            (policy(installed), "equal"),
            (policy("1:2.3-1ubuntu10"), "newer"),
            (policy("999-1ubuntu9"), "older"),
            (policy("(none)"), "unknown"), (policy("1-"), "unknown"),
            (policy("1 foo"), "unknown"), (policy("2", shown="1"), "unknown"),
            (policy("2", header="libatomic1:arm64"), "unknown"), (None, "unknown"),
        ):
            def query(argv, *, env):
                self.assertEqual(env["LC_ALL"], "C")
                if argv[0] == "/usr/bin/apt-cache":
                    self.assertEqual(argv[1:], ["policy", "libatomic1:amd64"])
                    return raw
                self.assertEqual(argv[0], "/usr/bin/dpkg")
                return read_only_query(argv, env=env)

            read_only_query = discovery.query
            with self.subTest(raw=raw), patch.object(discovery, "query", side_effect=query):
                evidence = inventory.apt_candidate("libatomic1", "amd64", installed)
                self.assertEqual(evidence["updateState"], state)
                self.assertEqual("candidateVersion" in evidence, state != "unknown")
        with patch.object(discovery, "query", side_effect=[policy("2:1"), None]):
            self.assertEqual(inventory.apt_candidate("libatomic1", "amd64", installed)["updateState"], "unknown")

    def test_package_inventory_retains_presence_and_rejects_ambiguous_architectures(self):
        records = "libatomic1 installed 1 amd64\nlibatomic1 installed 1 arm64\nopenssh-server installed 2 amd64"
        with patch.object(discovery, "query", side_effect=[records, None, None]), \
             patch.object(inventory, "apt_candidate", return_value={"updateState": "equal"}) as candidate:
            packages = inventory.packages(compare=True)
        candidate.assert_called_once_with("openssh-server", "amd64", "2")
        self.assertEqual(packages["libatomic"]["status"], "Installed")
        self.assertEqual(packages["libatomic"]["updateState"], "unknown")
        self.assertEqual(packages["compiler"]["status"], "Not installed")
        self.assertEqual(packages["ssh"]["version"], "2")
        with patch.object(discovery, "query", return_value=None):
            self.assertEqual(inventory.packages(compare=True)["compiler"]["status"], "Unknown")

    def test_installations_keep_distinct_files_and_build_suffixes(self):
        paths = [self.file(f"{directory}/LM-Studio-{version}-2-x64.AppImage") for directory, version in (
            ("Applications", "0.4.21"), ("Applications", "0.4.30"), ("Downloads", "0.4.30"))]
        alias = self.home / "alias.AppImage"
        alias.symlink_to(paths[0])
        details = inventory.installation_details([*paths, alias])
        self.assertEqual([row["version"] for row in details.values()], ["0.4.21-2", "0.4.30-2", "0.4.30-2"])
        self.assertEqual(inventory.newest_version(details), "0.4.30-2")
        details = inventory.installation_details([*paths, self.file("LM-Studio-custom.AppImage")])
        self.assertIsNone(inventory.newest_version(details))
        duplicate_release = self.file("LM-Studio-0.4.30-x64.AppImage")
        self.assertIsNone(inventory.newest_version(inventory.installation_details([*paths, duplicate_release])))

    def process(self, pid, executable, *, parent=1, uid=None):
        path = f"proc/{pid}"
        uid = os.getuid() if uid is None else uid
        self.file(f"{path}/status", f"Name:\tfixture\nUid:\t{uid}\t{uid}\t{uid}\t{uid}\nPPid:\t{parent}\n")
        self.file(f"{path}/cmdline", "ignored --lm-studio --private")
        if executable is not None:
            (self.home / path / "exe").symlink_to(executable)
        return self.home / path

    def test_inference_processes_use_identity_and_keep_apps_independent(self):
        desktop = self.file("LM-Studio-0.4.30-2-x64.AppImage")
        other = self.file("port-listener")
        studio = inventory.installation_details([desktop])
        def observe():
            return inventory.inference_runtime(os.getuid(), studio, self.home / "proc")
        self.process(1, other)
        self.process(2, desktop, uid=os.getuid() + 1)
        self.assertEqual([p["runtime"] for p in observe().values()], ["stopped"])
        self.process(3, desktop)
        self.assertEqual(observe()["studio"], {"runtime": "running", "runningVersion": "0.4.30-2"})
        self.assertEqual(observe()["studio"]["runtime"], "running")
        (self.home / "proc/3/status").write_text(f"State: Z\nUid: {os.getuid()}\n")
        self.assertEqual(observe()["studio"]["runtime"], "stopped")
        self.process(6, None)
        self.assertEqual(observe()["studio"]["runtime"], "unknown")
        self.assertNotIn("private", json.dumps(observe()))

    def test_mounted_appimage_requires_corroboration_and_can_have_unknown_version(self):
        proc_root = self.home / "proc"
        image = self.file("LM-Studio-0.4.21-2-x64.AppImage")
        executable = self.file(".mount_studio/lm-studio")
        process = self.process(1, executable)
        (process / "root").symlink_to("/")
        mounts = self.file("proc/1/mountinfo", f"30 1 0:2 / {executable.parent} rw - fuse.AppImage {image} rw\n")
        studio = inventory.installation_details([image])
        def observe():
            return inventory.inference_runtime(os.getuid(), studio, proc_root)["studio"]
        self.assertEqual(observe(), {"runtime": "running", "runningVersion": "0.4.21-2"})
        mounts.write_text(f"30 1 0:2 / {executable.parent} rw - fuse.AppImage generic rw\n")
        self.file("proc/1/environ", f"PRIVATE=ignore\0APPIMAGE={image}\0")
        self.assertEqual(observe(), {"runtime": "running", "runningVersion": None})
        self.file("proc/1/environ", "PRIVATE=ignore\0")
        self.assertEqual(observe()["runtime"], "unknown")
        self.assertEqual(inventory.inference_runtime(os.getuid(), studio, self.home / "missing")["studio"]["runtime"], "unknown")

    def test_model_unit_scopes_do_not_imply_application_runtime(self):
        system_result = "Id=lmstudio.service\nLoadState=loaded\nActiveState=active\nSubState=running\n\n" \
                        "Id=lms-watchdog.timer\nLoadState=not-found\nActiveState=inactive"
        user_result = f"Id={models.SERVICE}\nLoadState=loaded\nActiveState=inactive\n\n" \
                      f"Id={models.TIMER}\nLoadState=loaded\nActiveState=active\nSubState=waiting"
        def query(argv, **kwargs):
            return (user_result if "--user" in argv else system_result) if argv[0] == "/usr/bin/systemctl" else None
        with patch.object(discovery, "query", side_effect=query), patch.object(inventory, "inference_runtime", return_value={
            "studio": {"runtime": "unknown", "runningVersion": None},
        }):
            parts = inventory.scan(self.home, self.state, "Native Ubuntu")["parts"]
        scopes = parts["units"]["scopes"]
        self.assertEqual(scopes["system"]["units"][0]["state"], "active")
        self.assertEqual(scopes["system"]["units"][1]["load"], "not-found")
        self.assertEqual(scopes["user"]["units"], [])
        self.assertEqual(parts["units"]["paths"], [])
        self.assertEqual(parts["studio"]["runtime"], "unknown")
        with patch.object(discovery, "query", return_value=""):
            loads = {}
            units, known = inventory.unit_details(self.home, set(inventory.SYSTEM_MODEL_UNITS), False, loads=loads)
        self.assertFalse(inventory.model_unit_pair(inventory.SYSTEM_MODEL_UNITS, units, loads, known)["managerReachable"])

    @patch("hcm.inventory.shutil.which", return_value=None)
    @patch("hcm.discovery.query", return_value=None)
    def test_shared_cli_is_not_runtime_or_desktop_evidence(self, *_):
        self.file(".lmstudio/bin/lms")
        self.file(".config/systemd/user/hermes-gateway.service")
        apps = inventory.scan(self.home, self.state, "Ubuntu")["parts"]
        self.assertNotIn("llm", apps)
        self.assertEqual(apps["studio"]["status"], "Not detected")
        self.assertEqual(apps["gateway"]["status"], "Installed")
        self.assertIsNone(apps["gateway"]["runtime"])
        runtime = self.file(".lmstudio/llmster/0.1/llmster")
        desktop = self.file(".hermes/hermes-agent/apps/desktop/release/linux-unpacked/hermes")
        copies = [self.file(f"{root}/LM-Studio-1.AppImage") for root in ("Applications", "Downloads")]
        apps = inventory.scan(self.home, self.state, "Ubuntu")["parts"]
        self.assertNotIn("llm", apps)
        self.assertEqual(apps["desktop"]["paths"], [str(desktop)])
        self.assertEqual(set(apps["studio"]["paths"]), set(map(str, copies)))

    @patch.dict(os.environ, WSL_DISTRO_NAME="Ubuntu")
    def test_windows_uses_fresh_helper_evidence(self):
        payload = {
            "recordedAt": time.time(),
            "schema": 1,
            "distro": "Ubuntu",
            "apps": {"studio": [r"C:\Apps\LM Studio.exe"]},
        }
        self.file("state/windows-status.json", json.dumps(payload))
        apps = inventory.windows(self.state)
        self.assertEqual(apps["studio"]["paths"], payload["apps"]["studio"])
        self.assertNotIn("winllm", apps)
        self.assertEqual(apps["windesktop"]["status"], "Unknown")
        for changes in ({"recordedAt": time.time() - 7200}, {"distro": "Debian"}):
            self.file("state/windows-status.json", json.dumps({**payload, **changes}))
            self.assertEqual(inventory.windows(self.state)["studio"]["status"], "Unknown")
