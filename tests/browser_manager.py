"""Disposable browser contracts for the three-tab entry. No privileged execution."""

from contextlib import ExitStack
import os
import json
import time
import shutil
import sys
import tempfile
import threading
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright

from hcm import managed_service, privilege, protected_engine, server

REF = "a" * 64
OTHER = "b" * 64
NEW = "Newer version available"


class Screen:
    def __init__(self, browser, app):
        self.app = app
        self.page = browser.new_page(viewport={"width": 1340, "height": 760})
        self.page.set_default_timeout(3500)
        self.errors = []
        self.page.on("pageerror", lambda e: self.errors.append(str(e)))
        self.calls = []
        self.rows = [
            dict(
                environment=r,
                running=False,
                paused=False,
                actionReference=REF,
                launchReason="",
                activeWorkers=0,
            )
            for r in ("cloud", "local")
        ]
        self.status = dict(
            checkedAt=1,
            reference=REF,
            environments=self.rows,
            capabilities=["keep-data-v1"],
            uninstall={"reference": OTHER},
        )
        self.overview = dict(
            managedServiceInstalled=True,
            managedInstallation="Installed",
            serviceVersion="current",
            managedDesktop=True,
            desktopPackageStatus="installed",
            desktopVersion="1",
            appVersion="0.1.0-dev",
            platform="Native Ubuntu",
            clientIsolation=True,
        )
        self.values = {
            "overview": self.overview,
            "workflow/result": {"status": "idle"},
            "workflow/cancel": {"status": "cancelled"},
            "managed/result": {"status": "verified"},
            "managed/apply": {"status": "pending"},
            "desktop/apply": {"status": "pending"},
            "desktop/result": {"status": "verified"},
        }
        self.direct_plans = {"inspect-recovery", "inspect-storage"}
        self.feeds = {
            "hcm": {"status": "Unavailable", "latest": None},
            "desktop-linux": {"status": "Official Linux release metadata unavailable.", "latest": None},
        }
        self.page.route("**/api/**", self.route)

    def route(self, route):
        req = route.request
        path = urlsplit(req.url).path[5:]
        body = req.post_data_json if req.post_data else None
        if body is not None:
            self.calls.append((path, body))
        value = self.values.get(path, {})
        if path == "versions/check":
            value = self.feeds.get(body["app"], {})
        if path == "files/status":
            value = self.values.get("safe", self.status) if "store=safe" in req.url else self.status
        if callable(value):
            return value(route, body)
        if path == "managed/plan" and not value:
            value = dict(kind="managed", code="synthetic", **body)
            op = body["operation"]
            if op in self.direct_plans:
                value = {**self.plan_details(body), "code": "synthetic"}
            elif op == "portable-create-export":
                value["stopImpact"] = []
        route.fulfill(json=value)

    def plan_details(self, body):
        op = body["operation"]
        fields = {"reference": body.get("reference"), "backup": body.get("backup"), "choice": body.get("choice")}
        if op == "portable-create-export":
            import io
            from contextlib import nullcontext

            state = self.app.workspace.state
            response = io.StringIO(json.dumps(self.status))
            response.status = 200
            with (patch("hcm.managed_service.service_version", return_value="current"),
                  patch("hcm.managed_service.UNIT_PATH", state / "missing.service"),
                  patch("hcm.privilege.retained_status", return_value="retained"),
                  patch("hcm.inventory.managed_installation", return_value="Installed" if fields["reference"] else "Missing"),
                  patch("hcm.managed_files.FileClient.request", return_value=nullcontext(response))):
                return privilege.managed_plan(state, "fixture", op, **fields)
        return privilege.managed_plan(self.app.workspace.state, "fixture", op, **fields)

    def open(self):
        self.page.goto("about:blank")
        self.page.goto("http://" + self.app.authority + "/#" + self.app.token)
        self.page.wait_for_timeout(220)
        assert not self.errors, self.errors

    def button(self, name):
        return self.page.get_by_role("button", name=name, exact=True)

    def click(self, name):
        dialog = self.page.locator("dialog[open]")
        if dialog.get_by_role("button", name=name, exact=True).count():
            dialog.get_by_role("button", name=name, exact=True).first.click()
        else:
            advanced = self.page.locator("#managed-advanced:not([open])")
            if advanced.get_by_role("button", name=name, exact=True, include_hidden=True).count():
                advanced.locator("summary").click()
            self.button(name).first.click()
        self.page.wait_for_timeout(130)
        assert not self.errors, self.errors

    def confirmation(self):
        return self.page.locator("dialog[open] [data-confirm]")

    def approve(self):
        self.confirmation().click()
        self.page.wait_for_timeout(130)
        assert not self.errors, self.errors

    def click_direct(self, name, request, *, index=0):
        self.direct_plans.add(request["operation"])
        before = len(self.calls)
        self.button(name).nth(index).click()
        self.page.wait_for_timeout(130)
        expect(self.page.locator("dialog[open]")).to_have_count(0)
        assert [(path, body) for path, body in self.calls[before:] if path.startswith("managed/")] == [
            ("managed/plan", request), ("managed/apply", {"code": "synthetic"})]

    def see(self, text):
        expect(self.page.locator("body")).to_contain_text(text)

    def focus(self):
        self.page.evaluate("window.dispatchEvent(new Event('focus'))")
        self.page.wait_for_timeout(170)


def successor():
    return dict(
        stage="review",
        operation="upgrade",
        steps=[dict(kind="managed", operation="update", effect="Fresh step")],
        components={},
        code="fresh",
    )


def A1(t):
    t.values["workflow/result"] = successor()
    t.page.clock.install()
    t.open()
    t.see("Fresh step")
    t.focus()
    t.focus()
    assert t.calls == [("versions/check", {"app": app}) for app in ("hcm", "desktop-linux")]
    t.page.clock.fast_forward(601000)
    expect(t.confirmation()).to_be_enabled()
    t.see("original review deadline")
    t.click("Cancel")
    assert t.calls[-1] == ("workflow/cancel", {"code": "fresh"})

    t.overview.update(managedInstallation="Incomplete", managedServiceInstalled=False, commands={"docker": None})
    t.values["workflow/plan"] = dict(successor(), operation="setup", steps=[dict(kind="docker")])
    t.focus()
    t.click("Repair prerequisites")
    t.page.clock.fast_forward(601000)
    expect(t.confirmation()).to_be_disabled()
    t.click("Cancel")



def workflow_refusals(t):
    import time

    plan = successor()
    for name in ("workflow/result", "workflow/apply", "workflow/cancel"):
        t.values[name] = lambda route, body: route.continue_()
    for busy in (False, True):
        for approve in (True, False):
            t.app.workflow = plan
            t.app.plans["workflow"] = (plan["code"], plan)
            t.app.managed_deadline = time.monotonic() + (600 if busy else -1)
            t.open()
            if busy:
                t.app.lock.acquire()
            try:
                t.approve() if approve else t.click("Cancel")
                if busy:
                    expect(t.page.get_by_role("dialog")).to_be_visible()
                    t.see("Another change is in progress")
                    assert "workflow" in t.app.plans
                else:
                    expect(t.page.get_by_role("dialog")).to_have_count(0)
                    t.see("Open a fresh review")
                    assert "workflow" not in t.app.plans
                assert "Unconfirmed result" not in t.page.locator("#outcome").inner_text()
                assert t.app.vendor_job is None
            finally:
                if busy:
                    t.app.lock.release()
            if busy:
                t.click("Cancel")
    t.app.workflow = {"status": "idle"}

def A2(t):
    t.values["workflow/result"] = successor()
    t.open()
    t.status["reference"] = OTHER
    t.approve()
    expect(t.confirmation()).to_be_disabled()
    t.page.keyboard.press("Escape")
    expect(t.page.get_by_role("dialog")).to_have_count(0)
    assert not any(p.endswith("/apply") for p, b in t.calls)


def agent_version_actions(t):
    candidate = {"version": "1.3.0"}
    t.status["agentVersion"] = "1.2.0"
    t.status["agentSwitch"] = {"reference": REF, "version": "1.2.0", "previousVersion": "1.1.0", "previousRelation": "older"}
    t.status["capabilities"].append("agent-switch-v1")
    t.rows[0].update(running=True, gatewayReady=True, desktopConnected=False)
    t.feeds["managed-agent"] = {"installed": "1.2.0", "latest": "1.3.0",
                               "upgradeReference": REF, "candidate": candidate}
    t.open()
    t.button("Compare Agent").press("Enter")
    for width in (1340, 420):
        t.page.set_viewport_size({"width": width, "height": 760})
        for label in ("Open Desktop", "Upgrade Agent to 1.3.0", "Roll back Agent to 1.1.0"):
            expect(t.button(label)).to_be_visible()
    t.button("Upgrade Agent to 1.3.0").press("Enter")
    expect(t.page.get_by_role("dialog")).to_be_visible()
    planned = [body for path, body in t.calls if path == "managed/plan"]
    assert planned[-1] == {"operation": "agent-upgrade", "reference": REF, "agent": candidate}, planned
    t.click("Cancel")
    assert not any(path == "managed/apply" for path, _ in t.calls)
    t.status["agentSwitch"] = {"reference": REF, "version": "1.2.0", "previousVersion": "1.3.0", "previousRelation": "newer"}
    # Wait for each fresh response. Old Upgrade and Return buttons can remain visible mid-check.
    t.feeds["desktop-linux"] = {"status": "Desktop check complete"}
    t.click("Check again")
    t.see("Desktop check complete")
    release = t.feeds["managed-agent"]
    t.feeds["managed-agent"] = {"status": "Agent discovery unavailable"}
    t.button("Compare Agent").press("Enter")
    t.see("Agent discovery unavailable")
    expect(t.button("Return to saved Agent 1.3.0")).to_be_visible()
    expect(t.button("Upgrade Agent to 1.3.0")).to_have_count(0)
    t.feeds["managed-agent"] = release
    t.button("Compare Agent").press("Enter")
    expect(t.button("Return to saved Agent 1.3.0")).to_be_visible()
    expect(t.button("Upgrade Agent to 1.3.0")).to_be_visible()
    expect(t.button("Roll back Agent to 1.3.0")).to_have_count(0)
    t.button("Return to saved Agent 1.3.0").press("Enter")
    t.see("Current data stays.")
    assert [body for path, body in t.calls if path == "managed/plan"][-1]["operation"] == "agent-rollback"
    t.click("Cancel")
    t.overview["serviceVersion"] = "different"
    t.click("Check again")
    expect(t.button("Upgrade Agent to 1.3.0")).to_have_count(0)
    expect(t.button("Roll back Agent to 1.1.0")).to_have_count(0)


def main():
    groups = {
        "foundation": ["A1", "A2", "deadlines", "loss", "workflow_refusals"],
        "managed": ["partial_setup", "installed_failure", "A3", "first_install", "setup_guards", "setup_successor", "agent_version_actions", "A4", "A5", "phase3a", "A6", "offline_recovery", "A7", "permissions", "desktop", "desktop_refresh", "handoff", "private_servers", "offline_withdrawal", "assignment_results", "phase3b", "phase3c", "phase3d", "windows_helper"],
        "files": ["A8"],
        "storage": ["keep_choices", "A9", "A10", "A11", "restore_reuse", "backup_actions"],
        "package": ["A12"],
    }
    names = [n for arg in sys.argv[1:] for n in groups.get(arg, [arg])] or sum(groups.values(), [])
    with tempfile.TemporaryDirectory() as d, sync_playwright() as pw:
        home = Path(d)
        browser = pw.chromium.launch(executable_path=shutil.which("chromium"))
        with server.LocalServer(home, home / "state", "Ubuntu test") as app:
            threading.Thread(target=app.serve_forever, daemon=True).start()
            for n in names:
                t = Screen(browser, app)
                globals()[n](t)
                t.page.unroute_all(behavior="wait")
                assert not t.errors, t.errors
                t.page.close()
                print(n, "PASS", flush=True)
            app.shutdown()
        browser.close()


def partial_setup(t):
    t.values["managed/result"] = dict(status="verified", detailState="incomplete")
    t.overview.update(managedInstallation="Incomplete", managedServiceInstalled=False, serviceVersion=None)
    for width in (420, 1340):
        t.page.set_viewport_size({"width": width, "height": 760})
        t.open()
        t.focus()
        expect(t.button("Resume installation")).to_have_count(0)
        expect(t.button("Install Managed Hermes")).to_have_count(0)
        assert not any(path.startswith(("managed/", "workflow/")) for path, _ in t.calls)
        t.page.get_by_text("Recovery options", exact=True).click()
        t.click("Review recovery")
        assert t.calls[-2:] == [("managed/plan", {"operation": "inspect-recovery"}),
                                ("managed/apply", {"code": "synthetic"})]
        expect(t.page.get_by_role("dialog")).to_have_count(0)
        t.calls.clear()
    t.open()
    t.calls.clear()
    t.values["managed/plan"] = dict(kind="managed", operation="install", code="unexpected")
    t.page.get_by_text("Recovery options", exact=True).click()
    t.click("Review recovery")
    assert t.calls == [("managed/plan", {"operation": "inspect-recovery"})]
    t.calls.clear()
    del t.values["managed/plan"]
    for reason, message in (("setup-owner", "original owner"), ("setup-missing", "Owner record missing"),
                            ("setup-invalid", "Records unreadable"), ("setup-conflict", "Conflicting Docker"),
                            ("setup-unavailable", "Docker access"), ("recovery-changed", "installation changed"),
                            ("unknown", "Verification is inconclusive")):
        t.overview.update(setupMode="check", setupFailure=reason)
        t.open()
        t.see(message)
        expect(t.button("Rescan installation")).to_be_visible()
        expect(t.button("Resume installation")).to_have_count(0)
        expect(t.button("Install Managed Hermes")).to_have_count(0)
    assert not any(path.startswith(("managed/", "workflow/")) for path, _ in t.calls)

    t.overview.update(desktopDisplay="unavailable", setupFailure=None)
    t.open()
    t.see("Restore your graphical session")
    expect(t.button("Rescan installation")).to_be_visible()
    expect(t.button("Resume installation")).to_have_count(0)
    t.page.get_by_text("Recovery options", exact=True).click()
    t.click("Review recovery")
    assert t.calls[-2:] == [("managed/plan", {"operation": "inspect-recovery"}),
                            ("managed/apply", {"code": "synthetic"})]
    t.overview.pop("desktopDisplay")
    t.calls.clear()

    # Only protected state remains. Use overview's actual footprint projection.
    write = live_overview(t)
    state = t.app.workspace.state / "private-fixture"
    (state / "backups").mkdir(parents=True)
    t.overview.update(managedInstallation="Missing")
    with (patch.object(managed_service, "STATE", state),
          patch.object(managed_service, "CODE", state / "missing-code"),
          patch.object(managed_service, "UNIT_PATH", state / "missing-unit"),
          patch("hcm.inventory.discovery.query", return_value=None)):
        for width in (420, 1340):
            t.page.set_viewport_size({"width": width, "height": 760})
            write(dict(status="failed", operation="inspect-recovery", failure="setup-missing"))
            t.open()
            t.focus()
            t.see("Owner record missing. Preserve the files for administrator review.")
            expect(t.page.locator("body")).not_to_contain_text(str(state))
            expect(t.button("Resume installation")).to_have_count(0)
            expect(t.button("Install Managed Hermes")).to_have_count(0)
            assert not any(path.startswith(("managed/", "workflow/")) for path, _ in t.calls)
            t.see("protected state directory")
            t.see("Couldn’t check: HCM-labeled Docker containers")
            expect(t.button("Check installation status")).not_to_be_visible()
            marker = t.app.workspace.state / "managed-update.json"
            marker.touch()
            try:
                with t.page.expect_response("**/api/overview"):
                    t.button("Rescan installation").press("Enter")
                t.see("Scan complete at")
                t.see("Found: protected state directory, update marker")
                assert not any(path.startswith(("managed/", "workflow/")) for path, _ in t.calls)
            finally:
                t.page.wait_for_load_state("networkidle")
                marker.unlink()
            t.calls.clear()
    t.app.popup = None


def A3(t):
    t.overview.update(managedInstallation="Incomplete", managedServiceInstalled=False, commands={"docker": None})
    t.values["workflow/plan"] = dict(
        operation="setup", stage="review", steps=[{"kind": "docker"}, {"kind": "bubblewrap"}], code="setup"
    )
    t.open()
    for width in (420, 1340):
        t.page.set_viewport_size({"width": width, "height": 760})
        for theme in ("light", "dark"):
            t.page.emulate_media(color_scheme=theme)
            assert t.page.evaluate("document.documentElement.scrollWidth<=innerWidth")
    expect(t.page.locator("nav button")).to_have_count(3)
    expect(t.button("Managed Hermes")).to_have_attribute("aria-current", "page")
    t.click("Repair prerequisites")
    t.see("1. docker")
    t.see("2. bubblewrap")
    t.click("Cancel")
    # An existing installation without nftables keeps Local and offers the same reviewed setup.
    t.overview.update(managedInstallation="Installed", managedServiceInstalled=True, cloudFirewall=False)
    t.values["workflow/plan"] = dict(operation="setup", stage="review", steps=[{"kind": "nftables"}], code="setup")
    t.focus()
    t.see("Cloud Hermes needs Ubuntu's nftables package")
    t.rows[0]["launchFailure"] = ("Install nftables before launching Cloud Hermes. Use Resume installation in Managed Hermes, "
                                  "or run sudo apt install nftables in Ubuntu. Local Hermes works without it.")
    t.focus()
    t.see("Use Repair prerequisites in Managed Hermes")
    t.click("Read log")
    expect(t.page.get_by_role("dialog")).to_contain_text("Activity and diagnostics")
    t.page.keyboard.press("Escape")
    t.click("Repair prerequisites")
    t.see("1. nftables")
    t.click("Cancel")
    t.overview.update(managedInstallation="Incomplete", managedServiceInstalled=False, cloudFirewall=True, commands={"docker": None})
    t.focus()
    t.values["workflow/plan"] = dict(operation="setup", stage="inspect", reason="Check Docker")
    t.click("Repair prerequisites")
    t.see("Components → Docker")
    assert not any(p.endswith("/apply") for p, b in t.calls)


def first_install(t):
    """Exercise the real workflow planner, routes and executor without running host actions."""
    import json
    from test_server import LocalSessionTest
    from types import SimpleNamespace
    from unittest.mock import patch
    from hcm import agent_release, desktop_client, discovery, inventory, managed_service, privilege, versions

    state = t.app.workspace.state
    state.mkdir(parents=True, exist_ok=True, mode=0o700)
    label = "Install Managed Hermes"
    dialog = t.page.get_by_role("dialog")
    for path in ("workflow/plan", "workflow/apply", "workflow/result", "managed/result"):
        t.values[path] = lambda route, body: route.continue_()

    from hcm import managed_runtime as runtime

    def apply(route, body):
        step = t.app.plans["workflow"][1]["steps"][0]
        if step.get("setup", {}).get("mode") == "fresh":
            status = t.page.locator("dialog[open] [role=status]")
            visible.append(status.inner_text() if status.is_visible() else "")
        route.continue_()

    t.values["workflow/apply"] = apply
    nft = state / "nft"
    invoke = privilege.invoke

    def package_status(args, **kwargs):
        # The planner checks both the binary and its owning package.
        if args == [privilege.DPKG, "--show", "--showformat=${db:Status-Status}", "nftables"]:
            return SimpleNamespace(returncode=0, stdout="installed" if nft.exists() else "not-installed")
        return invoke(args, **kwargs)

    def terminal(args):
        target = state / ("privilege-" + args[-1] + ".json")
        step = json.loads(target.read_text())["plan"]
        op = step.get("operation", step["kind"])
        done.append(op)
        if op == "nftables":
            nft.touch(mode=0o700)
        result = {"status": "verified"}
        if op == "inspect-recovery":
            result.update(detailState=detail, operation=op, inspection=step["nonce"], setupTarget=str(state), inspectedAt=time.monotonic())
            if detail == "absent":
                result["recovery"] = {"state": "absent"}
        if op == "managed":
            t.overview.update(managedInstallation="Installed", managedServiceInstalled=True, serviceVersion="current")
        server.write_record(target, result)
        return SimpleNamespace(wait=lambda: 0, poll=lambda: 0)

    def desktop(state, step, target):
        done.append("desktop")
        if download_fails:
            server.write_record(target, {"status": "failed", "message": "Official Desktop download unavailable."})
            return
        privilege.progress(target, "Downloading Desktop", 524288, 1048576)
        progress = server.workflow_result(t.app)
        assert progress["bytesDone"] == 524288 and progress["bytesTotal"] == 1048576
        assert progress["current"] == "desktop" and progress["message"] == "Downloading Desktop"
        receipt.update(status="installed", version="1.0.0")
        t.overview.update(desktopPackageStatus="installed", desktopVersion="1.0.0")
        server.write_record(target, {"status": "verified"})
        assert server.workflow_result(t.app)["status"] == "pending"

    patches = (
        patch.object(t.app, "workflow", {"status": "idle"}),
        patch.object(t.app, "popup", None),
        patch.object(t.app, "vendor_job", None),
        patch.object(server, "subprocess", SimpleNamespace(Popen=terminal, SubprocessError=RuntimeError, TimeoutExpired=TimeoutError)),
        patch.object(server, "sudo_terminal", return_value="fixture"),
        patch.object(server, "workflow_status", return_value=t.status),
        patch.object(agent_release, "discover", return_value={
            "version": "1.2.3", "commit": "a" * 40, "tagObject": "b" * 40, "releaseId": 42,
            "tag": "rc.1-v1.2.3", "platform": agent_release.host_platform(),
            "indexDigest": "sha256:" + "c" * 64, "image": agent_release.IMAGE + "@sha256:" + "d" * 64,
            "configDigest": "sha256:" + "e" * 64}),
        patch.object(managed_service, "STATE", state / "missing-service"),
        patch.object(inventory, "managed_installation", side_effect=lambda: t.overview["managedInstallation"]),
        patch.object(discovery, "docker_evidence", return_value={"socketState": "valid"}),
        patch.object(discovery, "docker_absence", side_effect=lambda _: "absent" if docker and not done else "present"),
        patch.object(server, "NFT", nft),
        patch.object(privilege, "invoke", side_effect=package_status),
        patch.object(desktop_client, "BWRAP", "/bin/true"),
        patch.object(desktop_client, "display_problem", return_value=None),
        patch.object(desktop_client, "installed_package_evidence", side_effect=lambda _: receipt.copy()),
        patch.object(desktop_client, "check_install_receipt"),
        patch.object(desktop_client, "install_package", side_effect=desktop),
        patch.object(desktop_client, "installed_version", side_effect=lambda _: receipt.get("version")),
        patch.object(managed_service, "service_version", return_value="current"),
        patch.object(versions, "linux_desktop_release", return_value=LocalSessionTest.release("1.0.0", b"fixture")),
    )
    with ExitStack() as stack:
        for fixture in patches:
            stack.enter_context(fixture)
        image = stack.enter_context(patch.object(runtime.ManagedDocker, "verify_runtime_image"))
        cases = [(1340, True, "absent", False, None), (1340, False, "incomplete", False, None),
                 (420, False, "absent", False, None)]
        for width in (1340, 420):
            cases.extend([(width, False, "absent", False, runtime.ImageMissing("missing")),
                          (width, False, "absent", True, runtime.RuntimeRefused("unavailable"))])
        for width, docker, detail, download_fails, image_error in cases:
            t.page.set_viewport_size(dict(width=width, height=760))
            image.side_effect = image_error
            visible = []
            done, receipt = [], {"status": "absent"}
            t.calls.clear()
            t.app.workflow, t.app.popup = {"status": "idle"}, None
            t.overview.update(managedInstallation="Missing", managedServiceInstalled=False, serviceVersion=None,
                              desktopPackageStatus="absent", desktopVersion=None)
            t.open()
            t.see("bubblewrap")
            t.see("Xephyr")
            t.button(label).evaluate("b => { b.click(); b.click() }")
            t.focus()
            if detail == "incomplete":
                t.see("Check the previous installation")
                assert done == ["inspect-recovery"]
                t.open()
                t.focus()
                expect(dialog).to_have_count(0)
                assert done == ["inspect-recovery"]
            elif download_fails:
                t.see("Official Desktop download unavailable.")
                assert done == ["inspect-recovery", "managed", "desktop"]
                t.open()
                t.see("Official Desktop download unavailable.")
                expect(t.page.get_by_role("heading", name="Finish Managed Hermes setup")).to_be_visible()
                expect(t.page.get_by_role("heading", name="Repair Managed Hermes")).to_have_count(0)
                expect(t.page.locator("#work")).not_to_contain_text("Replace Desktop")
            else:
                expect(t.page.locator("#outcome")).to_contain_text("Setup complete", timeout=12000)
                assert done == (["docker", "nftables"] if docker else []) + ["inspect-recovery", "managed", "desktop"]
                expect(t.page.get_by_role("heading", name="Finish Managed Hermes setup")).to_have_count(0)
            expect(dialog).to_have_count(0)
            if detail == "absent":
                expected = ("expected to be reused" if not image_error else
                            "will download the reviewed image" if isinstance(image_error, runtime.ImageMissing)
                            else "reuse is unverified")
                assert len(visible) == 1 and expected in visible[0], visible
            applies = [body["code"] for path, body in t.calls if path == "workflow/apply"]
            assert len(set(applies)) == len(applies) == len(done) - int(docker)  # Docker and nftables share one review.


def live_overview(t, real_layout=False):
    """Use the real setup projection with a disposable private result and fixed host evidence."""
    record = t.app.workspace.state / "fixture-result.json"
    t.app.popup = (None, record)

    def overview(route, body):
        from contextlib import ExitStack
        with ExitStack() as stack:
            stack.enter_context(patch("hcm.desktop_client.installed_package_evidence", return_value={
                "status": t.overview.get("desktopPackageStatus", "absent"),
                "version": t.overview.get("desktopVersion"), "path": None}))
            if not real_layout:
                stack.enter_context(patch("hcm.server.inventory.managed_installation", return_value=t.overview["managedInstallation"]))
                stack.enter_context(patch.object(managed_service, "service_version", return_value="current"))
            response = route.fetch()
            assert response.ok
            data = response.json()
        fields = ("managedInstallation", "managedServiceInstalled", "managedRetained", "managedRemovalMode",
                  "setupFailure", "setupMode", "setupEvidence", "serviceVersion", "retainedKeepHint", "retainedLanding",
                  "reuseReference", "postPurgeReference", "verifyPurgeOnInstall")
        route.fulfill(json={**t.overview, **{key: data.get(key) for key in fields}})

    t.values["overview"] = overview
    return lambda result: privilege.write_record(record, result)


def installed_failure(t):
    write = live_overview(t)
    t.rows[0].update(running=True, stopReference=REF)
    for result in (dict(status="failed", operation="inspect-recovery"),
                   dict(status="interrupted", operation="inspect-recovery"),
                   dict(status="failed", failure="recovery-changed")):
        write({})
        t.open()
        expect(t.button("Stop Cloud Hermes")).to_be_enabled()
        write(result)
        t.focus()
        expect(t.button("Stop Cloud Hermes")).to_be_enabled()
        expect(t.button("Configure model servers")).to_be_visible()
        expect(t.page.locator("#managed-advanced")).not_to_have_attribute("open", "")
        expect(t.button("Uninstall Managed Hermes")).not_to_be_visible()
        expect(t.button("Resume installation")).to_have_count(0)
    t.status = {"error": "Service unavailable"}
    for operation, code, cause in (("install", "setup-conflict", "Conflicting Docker resources"),
                                   ("inspect-recovery", "setup-unavailable", "Check Docker access"),
                                   ("inspect-recovery", "recovery-changed", "installation changed")):
        write(dict(status="failed", operation=operation, failure=code))
        t.focus()
        t.see(cause)
        expect(t.button("Rescan installation")).to_be_visible()
        expect(t.button("Stop Cloud Hermes")).to_have_count(0)
        expect(t.button("Resume installation")).to_have_count(0)
    write(dict(status="failed", operation="remove-managed", failure="recovery-changed"))
    t.focus()
    expect(t.page.locator("body")).not_to_contain_text("The installation changed")
    assert not any(path.startswith(("managed/", "workflow/")) for path, _ in t.calls)
    t.app.popup = None


def setup_guards(t):
    label = "Install Managed Hermes"
    t.overview.update(managedInstallation="Missing", managedServiceInstalled=False, serviceVersion=None,
                      desktopPackageStatus="absent", desktopVersion=None)
    plan = dict(operation="setup", installation="Missing", stage="review", code="fresh",
                steps=[dict(kind="managed")])
    t.values["workflow/plan"] = plan
    t.values["workflow/apply"] = {"status": "pending"}

    def applies():
        return [body for path, body in t.calls if path == "workflow/apply"]

    for state in ("backups-only", "removed", "incomplete"):
        t.values["managed/result"] = dict(status="verified", detailState=state,
                                          **{"backupSetup" if state == "backups-only" else "recovery": dict(state=state)})
        t.open()
        t.click(label)
        t.see("Setup stopped")
        assert not applies()

    t.values["workflow/plan"] = dict(plan, steps=[dict(kind="docker"), dict(kind="hcm")])
    t.open()
    t.click(label)
    t.see("Unexpected or repeated steps")
    assert not applies()

    t.values["workflow/plan"] = plan
    absent = dict(status="verified", detailState="absent", recovery=dict(state="absent"))

    def stale(route, body):
        t.overview["managedInstallation"] = "Incomplete"
        route.fulfill(json=absent)

    t.values["managed/result"] = stale
    t.open()
    t.click(label)
    t.see("Evidence changed or expired")
    assert not applies()
    t.overview["managedInstallation"] = "Missing"
    t.values["managed/result"] = absent
    t.open()
    t.values["workflow/result"] = dict(status="pending", current="Installing containers")
    t.click(label)
    t.see("Installing containers")
    t.open()
    t.see("Installing containers")
    t.values["workflow/result"] = dict(status="paused", next=plan)
    expect(t.page.get_by_role("dialog")).to_contain_text("Install Managed Hermes")
    t.focus()
    t.click("Cancel")
    assert applies() == [{"code": "fresh"}]

    t.values["workflow/result"] = {"status": "idle"}
    t.values["workflow/apply"] = lambda route, body: route.abort()
    t.open()
    t.click(label)
    t.see("Unconfirmed result")
    t.focus()
    assert applies() == [{"code": "fresh"}] * 2


def setup_successor(t):
    from types import SimpleNamespace
    from unittest.mock import patch

    from hcm import agent_release, confinement, desktop_client, discovery, inventory
    from test_guided_setup import agent_candidate

    for installation, detail in (
        ("Missing", "absent"),
        ("Incomplete", "incomplete"),
    ):
        t.overview.update(managedInstallation=installation, managedServiceInstalled=False, serviceVersion=None)
        terminal = SimpleNamespace(poll=lambda: 0)
        with (
            patch.object(agent_release, "discover", return_value=agent_candidate()),
            patch.object(managed_service, "STATE", t.app.workspace.state / "missing-service"),
            patch.object(inventory, "managed_installation", return_value=installation),
            patch.object(discovery, "docker_evidence", return_value={"socketState": "valid"}),
            patch.object(discovery, "docker_absence", return_value="present"),
            patch.object(server, "NFT", "/bin/true"),
            patch.object(desktop_client, "BWRAP", "/bin/true"),
            patch.object(desktop_client, "display_problem", return_value=None),
            patch.object(confinement, "private_text", return_value=json.dumps(dict(
                status="verified", detailState=detail, recovery=dict(state=detail), setupTarget=str(t.app.workspace.state),
                operation="inspect-recovery", inspection="probe", footprint=installation, setupReference=REF, inspectedAt=time.monotonic()))),
            patch.object(t.app, "popup", None),
        ):
            initial = server.workflow_plan(t.app, "setup", "probe")
            t.app.popup = (terminal, None)
            successor_plan = server.workflow_plan(t.app, "setup", "probe")
        if installation == "Incomplete":
            assert initial["stage"] == "inspect"
            t.overview.update(setupMode="resume", setupExpires=time.time()*1000+500000)
            initial = dict(initial, stage="review", steps=[dict(kind="managed", operation="inspect-recovery")])
        else:
            assert initial["steps"][0]["operation"] == "inspect-recovery"
        assert successor_plan["steps"][0]["kind"] == "managed"
        assert "operation" not in successor_plan["steps"][0]
        initial["code"] = "inspect"
        successor_plan["code"] = "install"
        t.values.update({"workflow/result": initial if installation == "Missing" else {"status": "idle"}, "workflow/plan": initial,
                         "workflow/apply": {"status": "pending"}})
        t.open()
        if installation == "Incomplete":
            t.click("Resume installation")
        dialog = t.page.get_by_role("dialog")
        if installation == "Missing":
            expect(dialog).to_contain_text("Not installed")
            expect(dialog).not_to_contain_text("Pinned, unchanged")
        t.values["workflow/result"] = {"status": "verified", "next": successor_plan}
        t.approve()
        expect(dialog).to_contain_text("Install Managed Hermes")
        t.open()
        expect(dialog).to_contain_text("Install Managed Hermes")
        t.focus()
        expect(t.confirmation()).to_be_enabled()
        t.click("Cancel")
    assert [body for path, body in t.calls if path == "workflow/apply"] == [{"code": "inspect"}] * 2

    t.overview.update(managedInstallation="Installed", managedServiceInstalled=True,
                      serviceVersion="current", desktopPackageStatus="absent")
    t.values["workflow/result"] = dict(status="pending", operation="setup", current="checking",
                                        completed=["managed"], message="Managed Hermes installed. Checking Hermes Desktop…")
    t.open()
    expect(dialog).to_contain_text("Checking Hermes Desktop")
    t.values["workflow/result"] = dict(status="paused", next=dict(
        successor(), operation="setup", steps=[dict(kind="desktop", effect="Verify Desktop")]))
    expect(dialog).to_contain_text("Next: Install Hermes Desktop")
    t.values["workflow/result"] = dict(status="pending", current="desktop", message="Downloading Desktop",
                                        bytesDone=524288, bytesTotal=1048576)
    t.approve()
    expect(dialog).to_contain_text("50% · 0.5 MiB of 1.0 MiB")
    t.focus()
    expect(t.page.locator("#work")).not_to_contain_text("Repair Managed Hermes")
    t.values["workflow/result"] = dict(status="pending", current="desktop", message="Extracting and validating Desktop…")
    expect(dialog).to_contain_text("Extracting and validating Desktop")
    expect(dialog).not_to_contain_text("50%")
    t.overview.update(desktopPackageStatus="installed", desktopVersion="1")
    t.values["workflow/result"] = dict(status="verified", next=dict(stage="complete", operation="setup"))
    t.see("Setup complete")
    expect(dialog).to_have_count(0)


def A4(t):
    cloud, local = t.rows
    cloud["providerState"] = "absent"
    t.values["managed/desktop"] = {"status": "launching"}
    t.values["managed/desktop/cloud"] = {"status": "connected"}
    t.values["managed/desktop/local"] = {"status": "closed"}
    t.open()
    t.click("Start Cloud Hermes")
    assert t.calls[-1] == ("managed/desktop", {"environment": "cloud", "actionReference": REF})
    cloud.update(running=True, stopReference=OTHER)
    local.update(switchFrom="cloud", switchReference=OTHER)
    t.status["publication"] = dict(status="stale", lastVerified=1700000000)
    t.focus()
    t.click("Reopen Desktop")
    t.click("Start Local Hermes")
    t.see("0 active workers")
    t.see("Newer Cloud Library")
    t.see("Last verified")
    cloud["activeWorkers"] = 2
    t.click("Switch")
    expect(t.button("Switch")).to_be_disabled()
    t.click("Cancel")
    t.status.pop("publication")
    t.focus()
    t.click("Start Local Hermes")
    t.see("cannot confirm")
    t.click("Switch")
    assert t.calls[-1] == (
        "managed/desktop",
        dict(environment="local", actionReference=REF, switchReference=OTHER),
    )
    t.see("Desktop closed")
    def unavailable_overview(route, body):
        t.values["overview"] = t.overview
        route.fulfill(status=503, json={"error": "Read unavailable"})

    t.values["overview"] = unavailable_overview
    t.focus()
    expect(t.page.locator("#stale-status")).to_be_visible()
    expect(t.page.get_by_role("heading", name="Cloud Hermes")).to_be_visible()
    expect(t.page.get_by_role("heading", name="Local Hermes")).to_be_visible()
    expect(t.button("Stop Cloud Hermes")).to_have_count(0)
    t.focus()
    t.values["managed/desktop/stop"] = {"status": "stopped"}
    t.click("Stop Cloud Hermes")
    t.click("Stop")
    t.see("Stopping could not be confirmed")
    assert t.calls[-1] == ("managed/desktop/stop", dict(environment="cloud", reference=OTHER))

    t.status["folderIssue"] = True
    t.focus()
    t.click("Stop Cloud Hermes")
    cloud["stopReference"] = REF
    t.click("Stop")
    expect(t.button("Stop")).to_be_disabled()
    t.click("Cancel")

    def stop(route, body):
        cloud["running"] = False
        route.fulfill(json={"status": "stopped"})

    t.values["managed/desktop/stop"] = stop
    t.click("Stop Cloud Hermes")
    t.click("Stop")
    t.see("Cloud Hermes stopped.")
    assert t.calls[-1] == ("managed/desktop/stop", dict(environment="cloud", reference=REF))
    t.status.pop("folderIssue")

    cloud.update(running=False, switchFrom="local", switchReference=OTHER)
    local.clear()
    local.update(environment="local", running=True, actionReference=REF, stopReference=OTHER)
    t.focus()
    for answer in ("Cancel", "Switch"):
        t.click("Start Cloud Hermes")
        t.see("Active workers unknown")
        t.click(answer)
    assert [b for p, b in t.calls if p == "managed/desktop" and "switchReference" in b] == [
        dict(environment=r, actionReference=REF, switchReference=OTHER) for r in ("local", "cloud")
    ]


def handoff(t):
    t.feeds["hcm"] = dict(status="Update available", latest="2")
    t.values["workflow/plan"] = dict(
        operation="upgrade",
        code="old",
        stage="review",
        components={"hcm": {"eligible": True}},
        steps=[dict(kind="hcm", release={"version": "2"})],
    )
    t.values["workflow/apply"] = lambda route, body: route.abort()
    t.open()
    t.click("Update HCM")
    t.see("same distro")
    t.click("Update HCM")
    t.see("Unconfirmed result")
    expect(t.page.locator("#outcome")).to_contain_text("Start menu")
    with server.LocalServer(t.app.workspace.home, t.app.workspace.state, "Ubuntu test") as app:
        threading.Thread(target=app.serve_forever, daemon=True).start()
        try:
            assert app.authority != t.app.authority
            fresh = Screen(t.page.context.browser, app)
            fresh.overview["appVersion"] = "2"
            fresh.values["workflow/result"] = dict(
                successor(),
                steps=[dict(kind="managed", operation="update", effect="Review the protected service")],
            )
            fresh.open()
            dialog = fresh.page.get_by_role("dialog")
            expect(dialog).to_contain_text("Review the protected service")
            expect(dialog).not_to_contain_text("Install Hermes Desktop")
            fresh.click("Cancel")
            assert [item for item in t.calls + fresh.calls if item[0].startswith("workflow/")] == [
                ("workflow/plan", {"operation": "upgrade"}),
                ("workflow/apply", {"code": "old"}),
                ("workflow/cancel", {"code": "fresh"}),
            ]
            fresh.page.close()
        finally:
            app.shutdown()


def A5(t):
    t.rows[0].update(
        providerState="invalid", providerReference=REF, onlineProviderSetup=True, actionReference=None
    )
    key = "hcm-" + "f" * 16
    t.status.update(serverReview=REF, localServers=[
        dict(id=key, port=1234, windows=True, listening=True, role="neither")])
    t.overview["platform"] = "Ubuntu WSL2"
    t.open()
    t.click("Providers")
    t.click("Fix Cloud settings offline")
    assert t.calls[-1][1] == dict(operation="cloud-provider", environment="cloud", reference=REF)
    t.click("Cancel")
    t.click("Sign in first")
    t.approve()
    assert t.calls[-1][0] == "managed/plan"
    t.page.get_by_role("checkbox").check()
    t.approve()
    assert t.calls[-1][1]["confirmation"] == "cloud-online"
    t.click("Check providers")
    t.approve()
    t.see("No visible entries")
    t.click("Done")
    t.click("Configure model servers")
    for report in ("configured", "stale", None):
        t.values["inventory"] = {"windows": report}
        t.focus()
        t.see("default NAT networking")
        t.see("-WhatIf")
    expect(t.page.locator("input")).to_have_count(0)
    t.click("Choose Local")
    t.click("Review assignments")
    assert t.calls[-1][1]["assignments"] == {key: "local"}
    t.click("Cancel")


def phase3a(t):
    import io
    import json
    from unittest.mock import patch
    t.overview["platform"] = "Ubuntu WSL2"
    keys = ["hcm-" + letter * 16 for letter in "ab"]
    t.status.update(serverReview=REF, localServers=[
        dict(id=key, port=1234 + index, windows=bool(index), listening=True, role="neither")
        for index, key in enumerate(keys)])
    t.open()
    t.click("Configure model servers")
    for vendor in ("Linux", "Windows"):
        expect(t.button(f"Connect {vendor} llmster")).to_have_count(0)
        expect(t.button(f"Connect {vendor} LM Studio")).to_have_count(0)
    t.values["managed/plan"] = lambda route, body: route.continue_()
    with (patch.object(server, "sudo_terminal", return_value="/usr/bin/xterm"),
          patch.object(t.app, "platform", "Ubuntu WSL2"),
          patch("hcm.managed_service.service_version", return_value="current"),
          patch("hcm.managed_files.FileClient.request") as request):
        for index, key in enumerate(keys):
            response = io.StringIO(json.dumps(t.status))
            response.status = 200
            request.return_value = response
            t.button("Choose Local").nth(index).click()
            t.click("Review assignments")
            plan = t.app.plans["managed"][1]
            assert plan["operation"] == "assign-servers" and plan["assignments"] == {key: "local"}
            assert "--local-only" not in plan["actions"][0]
            t.click("Cancel")
            t.click("Exit without saving")
            t.click("Configure model servers")
    assert not any(path.endswith("/apply") for path, _ in t.calls)


def refuse(route, body):
    route.fulfill(status=409, json={"error": "Access denied"})


def A6(t):
    t.overview["serviceVersion"] = "different"
    t.values["workflow/plan"] = refuse
    for fault in (
        {"reference": OTHER},
        {"checkedAt": None},
        {"folderIssue": True},
        {"environments": []},
        {"environments": [t.rows[0], dict(t.rows[1], paused=True)]},
    ):
        # Start with a clean notice so a previous refusal cannot satisfy
        # the assertion while the next comparison is still in flight.
        t.open()
        t.click("Update Managed Hermes")
        t.values["safe"] = {**t.status, **fault}
        t.click("Update managed service")
        t.see("Evidence changed")
        t.values.pop("safe")
    assert not any(p == "managed/plan" for p, b in t.calls)
    t.click("Update managed service")
    expect(t.confirmation().first).to_be_visible()
    assert t.calls[-1] == ("managed/plan", dict(operation="update", reference=REF))
    t.approve()
    t.feeds["hcm"] = dict(status="Update available", latest="2")
    t.click("Check again")
    t.click("Update HCM")
    t.see("chmod go-w")
    expect(t.button("Update managed service")).to_have_count(0)
    t.values["workflow/plan"] = dict(
        operation="upgrade",
        code="first",
        stage="review",
        components={"hcm": {"eligible": True}},
        steps=[{"kind": "hcm", "release": {"version": "2"}}],
    )
    t.click("Update HCM")
    t.see("new address")
    t.click("Cancel")
    for installation, compatibility in (("Installed", "incompatible"), ("Missing", None)):
        t.overview.update(managedInstallation=installation, serviceVersion=compatibility,
                          managedServiceInstalled=installation == "Installed")
        t.focus()
        t.click("Update HCM")
        expect(t.page.locator("dialog [data-confirm]")).to_have_text("Update HCM")
        t.click("Cancel")
    t.overview.update(managedInstallation="Installed", serviceVersion="different", managedServiceInstalled=True)
    t.feeds["hcm"] = {"status": "No update available", "latest": "1"}
    t.click("Check again")
    t.values["workflow/plan"] = dict(
        successor(), steps=[dict(kind="managed", operation="update")],
        components={"service": {"installed": "different", "available": REF, "eligible": True},
                    "agent": {"installed": "0.15.0", "available": "0.16.0", "eligible": False,
                              "reason": "Pinned runtime is unchanged."}})
    t.click("Update Managed Hermes")
    t.see("0.15.0 · Pinned, unchanged · Upstream 0.16.0")
    expect(t.page.get_by_role("dialog")).not_to_contain_text(REF)
    t.click("Cancel")
    for message, destination in (
        ("Restart was not verified. Rescan Agents and review the current environment before retrying.", "Use Managed Hermes"),
        ("Official Desktop installed. Open Agents to connect it to a managed gateway.", "Use Managed Hermes"),
        ("Local model access or policy could not be verified. Review source and Checks.", "Use Managed Hermes"),
        ("Another message naming Agents.", "Use Managed Hermes"),
        ("The protected runtime could not start. Review the environment in Checks.", "System status"),
        ("The protected gateway failed to start. Review Checks and reopen Desktop.", "System status"),
        ("Cloud settings changed. Review the provider in Agents.", "Cloud Hermes → Providers"),
        ("The running role changed. Rescan Agents before confirming Stop.", "Check again"),
        ("The protected service and stored data are verified. Launch each gateway from Agents when needed.",
         "gateway launch controls in Managed Hermes"),
    ):
        t.rows[0]["launchFailure"] = message
        t.focus()
        t.see(message)
        t.see(message + " " + destination if destination == "Use Managed Hermes" else destination)
    t.status.update(folderIssue=True, folderRecovery="The profile folder assignment is unresolved. Review the original profile assignment in Agents.")
    t.focus()
    t.see("Agents → Manage → Profiles and access")
    t.see("HCM_UI=preserved")
    t.status.update(incident=REF)
    t.focus()
    expect(t.button("Start Cloud Hermes")).to_have_count(0)
    t.click("Review incident")
    t.page.locator("dialog input").fill("MIGRATE")
    t.focus()
    t.approve()
    expect(t.page.locator("dialog input")).to_have_value("MIGRATE")
    t.page.locator("dialog input").fill("REVIEWED")
    t.approve()
    assert t.calls[-1][1]["confirmation"] == "REVIEWED"


def inspect(t, state, **extra):
    result = dict(status="verified", detailState=state)
    result["backupSetup" if state == "backups-only" else "recovery"] = dict(state=state, **extra)
    t.values["managed/result"] = result
    storage_tab = (t.button("Managed Hermes").get_attribute("aria-current") == "page" and
                   not t.page.locator('[data-key="inspect-recovery"]:visible').count())
    if storage_tab:
        t.click("Storage & Backups")
    t.page.locator('[data-key="inspect-recovery"]').first.click()
    t.page.locator("dialog[open], #guided-progress").first.wait_for(state="detached")
    if storage_tab:
        t.click("Managed Hermes")


def offline_recovery(t):
    unavailable = {"error": "Protected status unavailable"}
    cases = (
        ("update", {"reference": REF}, "Recover update", {"operation": "recover-update", "reference": REF}, "Recover update"),
        ("maintenance", {}, "Review transaction recovery", {"operation": "recover-transaction"}, "Recover transaction"),
        ("maintenance", {"resume": "cloud-settings-recover", "reference": REF}, "Recover Cloud settings",
         {"operation": "cloud-settings-recover", "environment": "cloud", "reference": REF}, "Recover Cloud settings"),
        ("maintenance", {"resume": "portable-recover"}, "Recover portable operation",
         {"operation": "portable-recover"}, "Recover portable operation"),
        ("maintenance", {"resume": "delete-backups", "selection": None}, "Delete all backups",
         {"operation": "delete-backups"}, "Review deletion in terminal"),
        ("legacy-removing", {"mode": "keep", "reference": REF}, "Resume removal",
         {"operation": "resume-removal", "reference": REF, "removalMode": "keep"}, "Resume removal"),
    )
    dialog = t.page.get_by_role("dialog")
    healthy = t.status
    for flag in ("paused", "folderIssue", "updateCleanup", "updateVerification"):
        t.status = dict(healthy)
        if flag == "paused":
            t.status["environments"] = [dict(t.rows[0], paused=True, pausedWriterReference=REF), t.rows[1]]
        else:
            t.status[flag] = True
        t.open()
        original = t.status
        warning = {"paused": "Recover cloud writer", "folderIssue": "Review folder assignments"}.get(
            flag, "Unfinished or unconfirmed work")
        t.see(warning)
        t.status = unavailable
        t.focus()
        for state, record, label, body, _ in cases + (
            ("maintenance", {"resume": "portable-restore"}, "Restore from ZIP", {"operation": "portable-restore"}, None),
            ("maintenance", {"resume": "delete-backup", "selection": SECOND}, "Delete",
             {"operation": "delete-backup", "backup": SECOND}, None),
            ("maintenance", {"resume": "delete-retained", "selection": None}, "Delete retained data",
             {"operation": "delete-retained"}, None),
            ("maintenance", {"resume": "delete-all", "selection": None}, "Delete all managed data",
             {"operation": "delete-all"}, None),
            ("installed", {}, "Repair Managed Hermes", {"operation": "repair-service"}, None),
        ):
            inspect(t, state, **record)
            t.click(label)
            expect(dialog).to_be_visible()
            assert t.calls[-1] == ("managed/plan", body), t.calls[-1]
            t.click("Cancel")
        t.status = original
        t.focus()
        t.see(warning)
        expect(t.button("Repair Managed Hermes")).to_have_count(0)
    for after_good_read in (False, True):
        t.status = healthy if after_good_read else unavailable
        t.open()
        if after_good_read:
            # An ordinary removal review cannot use the cached protected status.
            t.click("Uninstall Managed Hermes")
            t.status = unavailable
            t.focus()
            expect(dialog.get_by_role("button", name="Uninstall Managed Hermes", exact=True)).to_be_disabled()
            t.click("Cancel")
        expect(t.button("Recover update")).to_have_count(0)
        expect(t.button("Repair Managed Hermes")).to_have_count(0)
        for state, record, label, body, confirm in cases:
            inspect(t, state, **record)
            t.click(label)
            expect(dialog).to_be_visible()
            assert t.calls[-1] == ("managed/plan", body)
            t.values["managed/result"] = {"status": "verified"}
            dialog.get_by_role("button", name=confirm, exact=True).click()
            expect(dialog).to_have_count(0)
            assert t.calls[-1] == ("managed/apply", {"code": "synthetic"})
            # The dialog closes on submission. Wait for the verified result
            # to clear the previous recovery action before the next review.
            expect(t.button(label)).to_have_count(0)
            if body["operation"] == "delete-backups":
                expect(t.button("Storage & Backups")).to_have_attribute("aria-current", "page")
                t.click("Managed Hermes")
        inspect(t, "installed")
        t.click("Repair Managed Hermes")
        assert t.calls[-1] == ("managed/plan", {"operation": "repair-service"})
        t.overview["appVersion"] += "-replacement"
        t.focus()
        expect(dialog.locator("[data-confirm]")).to_be_disabled()
        t.click("Cancel")
        inspect(t, "installed")
        t.click("Repair Managed Hermes")
        t.values["managed/result"] = {"status": "verified"}
        t.approve()
        t.click("Storage & Backups")
        t.values["managed/result"] = {"status": "verified", "storage": inventory()}
        t.click("Check storage")
        assert ("managed/plan", {"operation": "inspect-storage"}) in t.calls
        expect(dialog).to_have_count(0)
        expect(t.button("Delete all backups")).to_have_count(0)


def A7(t):
    t.open()
    expect(t.button("Uninstall Managed Hermes")).not_to_be_visible()
    expect(t.button("Review recovery")).to_have_count(0)
    t.focus()
    assert not any(path in ("managed/plan", "managed/apply") for path, _ in t.calls)
    t.click("Uninstall Managed Hermes")
    assert t.calls[-1] == (
        "managed/plan",
        dict(operation="remove-managed", removalMode="keep", reference=OTHER),
    )
    t.see("Kanban dispatch")
    expect(t.confirmation()).to_have_class("hc-btn hc-danger")
    t.status["capabilities"] = ["uninstall-v1"]
    t.click("Uninstall Managed Hermes")
    expect(t.confirmation()).to_be_disabled()
    t.click("Cancel")
    t.overview.update(
        managedInstallation="Missing",
        managedServiceInstalled=False,
        managedRetained="retained",
        desktopPackageStatus="absent",
    )
    t.focus()
    inspect(t, "legacy-removed", mode="keep", reference=REF)
    t.see("Managed Hermes is uninstalled")
    t.click("Reinstall Hermes")
    expect(t.button("Check storage")).to_have_count(0)
    expect(t.page.get_by_role("dialog")).to_be_visible()
    assert t.calls[-1][1] == dict(operation="reinstall", choice="reuse", reference=REF)
    t.click("Cancel")
    inspect(t, "legacy-removed", mode="keep", phase="reinstalling", reference=OTHER)
    t.click("Resume reinstallation")
    expect(t.page.get_by_role("dialog")).to_be_visible()
    assert t.calls[-1][1] == dict(operation="reinstall", choice="reuse", reference=OTHER)
    t.overview["desktopPackageStatus"] = "unverified"
    t.focus()
    expect(t.confirmation()).to_be_disabled()
    t.click("Cancel")
    t.overview["desktopPackageStatus"] = "absent"
    t.focus()
    inspect(t, "legacy-removed", mode="keep", phase="reinstalling", reference=OTHER)
    expect(t.button("Restore from ZIP")).to_have_count(0)
    for mode in ("backup", "delete"):
        for state, fields in (
            ("removing", {}),
            ("unstarted", {}),
            ("removed", {"clientPending": True}),
            ("removed", {"reinstallChoice": "archive"}),
        ):
            inspect(t, state, mode=mode, reference=REF, **fields)
            expect(t.button("Create empty Hermes environments")).to_have_count(0)
        inspect(t, "removed", mode=mode, reference=OTHER, archives=[{"compatible": True}])
        t.see("Compatible uninstall ZIPs")
        t.click("Create empty Hermes environments")
        assert t.calls[-1][1] == dict(operation="reinstall", choice="fresh", reference=OTHER)
        t.click("Cancel")
    assert not any(p == "managed/confirm-delete" for p, b in t.calls)


def A8(t):
    from contextlib import closing

    import browser_files as files

    message = "The protected file service is unavailable. Check service setup in Agents, then reopen the store."
    t.page.route("**/api/files/list?*", lambda route: route.fulfill(status=503, json={"error": message}))
    t.open()
    t.click("File System")
    t.see(message)
    t.see("See System status in Managed Hermes, then reopen File System.")
    message = "Refresh the folder and archives before retrying. Check Agents for writer or service recovery."
    t.open()
    t.click("File System")
    t.see(message + " Use Managed Hermes")
    browser = t.page.context.browser
    files.files_label = "File System"
    try:
        for width in (1340, 420):
            for case in (
                files.exercise,
                files.queue,
                files.stale_upload,
                files.folder_lifecycle,
                files.direct_upload,
                files.queued_download,
                files.interrupted_move,
                files.selection_actions,
            ):
                with (
                    tempfile.TemporaryDirectory() as directory,
                    closing(files.FilesFixture(Path(directory))) as fixture,
                ):
                    case(browser, fixture, width)
    finally:
        files.files_label = "File Browser"


ID = "1" * 32
SECOND = "2" * 32


def inventory(detail="installed"):
    return dict(
        detailState=detail,
        logicalBytes=1234,
        sharedBytes=44,
        lowerBound=False,
        incomplete=[],
        categories={"cloud-home": 1200, "olderGenerations": 34},
        locations={},
        privateArchives={"safe": {"bytes": 21, "count": 1}},
        backupLocation="/protected/backups",
        backups=[
            dict(id=i, kind="portable", created=1700000000, size=25, digest=REF, compatible=True)
            for i in (ID, SECOND)
        ],
        actions=[
            "portable-create",
            "portable-export",
            "portable-inspect",
            "delete-backup",
            "delete-backups",
            "delete-retained",
            "delete-all",
        ],
    )


def scan(t, s):
    t.values["managed/result"] = dict(status="verified", storage=s)
    t.click("Check storage")
    if "inspect-storage" not in t.direct_plans:
        t.approve()
    t.page.locator("dialog[open], #guided-progress").first.wait_for(state="detached")


def A9(t):
    t.open()
    t.click("Storage & Backups")
    assert not any(p.endswith("plan") for p, b in t.calls)
    s = inventory()
    scan(t, s)
    t.see("1.2 KB")
    t.see("21 bytes")
    t.click("Create backup")
    t.see("This ZIP is unencrypted")
    t.click("Cancel")
    for width in (1340, 420):
        t.page.set_viewport_size({"width": width, "height": 760})
        for copy in ("Verify ZIP integrity. No files are replaced.",
                     "Restore clears both Kanban dispatch lists.",
                     "Choose the full ZIP or only inactive hooks and plugins in the terminal."):
            shared = t.page.get_by_text(copy)
            expect(shared).to_have_count(1)
            expect(shared).to_be_visible()
    t.values["managed/result"] = dict(status="verified", portable=dict(id=ID, size=12, digest=REF))
    t.click_direct("Create backup", {"operation": "portable-create"})
    t.see("Portable ZIP verified")
    s["backups"].reverse()
    scan(t, s)
    t.values["managed/result"] = dict(status="verified", portable=dict(id=SECOND, size=12, digest=REF, exported=True))
    t.click_direct("Export a copy", {"operation": "portable-export", "backup": SECOND})
    t.see("Private copy verified")
    for label, fields in (("Verify external ZIP", {}), ("Verify", {"backup": SECOND})):
        scan(t, s)
        t.values["managed/result"] = dict(status="verified", message="ZIP integrity verified.")
        t.click_direct(label, {"operation": "portable-inspect", **fields})
        t.see("ZIP integrity verified.")
    scan(t, s)

    def changed_copy(route, body):
        plan = t.plan_details(body)
        route.fulfill(json={**plan, "effect": plan["effect"] + " Review the chosen file.", "code": "synthetic"})

    t.values["managed/plan"] = changed_copy
    before = len(t.calls)
    t.click("Export a copy")
    expect(t.page.get_by_role("dialog")).to_be_visible()
    assert t.calls[before:] == [("managed/plan", {"operation": "portable-export", "backup": SECOND})]
    t.see("only inactive hooks and plugins")
    assert t.calls[-1][1] == dict(operation="portable-export", backup=SECOND)
    t.values["managed/result"] = dict(
        status="verified", portable=dict(id=SECOND, size=12, digest=REF, exported=True)
    )
    t.approve()
    t.see("Private copy verified")
    t.values.pop("managed/plan")
    scan(t, dict(s, lowerBound=True, incomplete=["unknown"]))
    expect(t.button("Delete")).to_have_count(0)
    expect(t.button("Restore")).to_have_count(0)
    t.see("Lower bound")


def A10(t):
    t.open()
    t.click("Storage & Backups")
    scan(t, inventory())
    t.see("Restore will not download an image")
    t.button("Replace current data from backup").nth(1).click()
    expect(t.page.get_by_role("dialog")).to_be_visible()
    assert t.calls[-1][1] == dict(operation="portable-restore", backup=ID)
    t.see("Cloud may need fresh sign-in")
    t.see("Kanban dispatch resets")
    t.page.keyboard.press("Escape")
    t.click("Replace current data from backup")
    assert t.calls[-1][1] == dict(operation="portable-restore")
    expect(t.page.locator("dialog input")).to_have_count(0)
    t.values["managed/result"] = dict(status="verified")
    t.approve()
    t.see("Both gateways stopped")
    t.see("paused schedules")
    for fields, index in (({"backup": ID}, 1), ({}, 0)):
        t.click("Storage & Backups")
        scan(t, inventory())
        t.values["managed/result"] = {"status": "verified"}
        t.click_direct("Replace current data from backup", {"operation": "portable-restore", **fields}, index=index)
        t.see("Both gateways stopped")
    t.click("Managed Hermes")
    for op, phase, label in (
        ("portable-restore", "preparing", "Resume interrupted restore"),
        ("portable-restore", "prepared", "Resume interrupted restore"),
        ("portable-recover", "preparing", "Recover portable operation"),
    ):
        inspect(t, "maintenance", resume=op, phase=phase)
        before = len(t.calls)
        t.click(label)
        t.see("same ZIP")
        assert t.calls[-1][1] == dict(operation=op)
        t.click("Cancel")
        assert not any(path == "managed/apply" for path, _ in t.calls[before:])


def backup_actions(t):
    op = "portable-create-export"
    label = "Create and export backup"
    t.direct_plans.update((op, "inspect-storage", "portable-create", "portable-inspect", "portable-restore",
                           "portable-export", "delete-backup", "delete-backups", "delete-retained", "delete-all"))
    t.rows[0].update(running=True, stopReference=REF)
    t.rows[0].pop("activeWorkers")
    t.rows[1].pop("activeWorkers")
    impact = [dict(role="cloud", running=True, paused=False, workers=0), dict(role="local", running=False, paused=False)]
    t.status.update(backupStop=dict(binding=REF, roles=impact))
    t.open()
    t.click("Storage & Backups")
    scan(t, inventory())
    t.see("0 active Kanban tasks")
    t.see("A full unencrypted copy")
    t.see("Local Hermes")
    expect(t.button(label)).to_be_visible()

    def mismatch(route, body):
        plan = t.plan_details(body)
        plan["stopImpact"][0]["workers"] = 1
        route.fulfill(json={**plan, "code": "wrong-work"})

    t.values["managed/plan"] = mismatch
    before = len(t.calls)
    t.click(label)
    t.see("Evidence changed")
    assert t.calls[before:] == [("managed/plan", {"operation": op, "reference": OTHER})]
    t.values.pop("managed/plan")
    t.values["managed/result"] = {"status": "verified", "portable": {
        "id": ID, "name": "portable-20261229T120000Z.zip", "size": 25, "digest": REF, "exported": True}}
    before = len(t.calls)
    t.click(label)
    t.see("Protected backup saved and private copy verified")
    expect(t.page.locator("dialog[open]")).to_have_count(0)
    assert t.calls[before:] == [("managed/plan", {"operation": op, "reference": OTHER}),
                                ("managed/apply", {"code": "synthetic"})]
    scan(t, inventory())
    t.rows[0]["activeWorkers"] = 1
    t.focus()
    expect(t.button(label)).to_be_visible()
    expect(t.button("Create backup")).to_be_visible()
    t.see("0 active Kanban tasks")
    from test_privilege import CombinedBackupTest

    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        refusal, starts = CombinedBackupTest().launch(
            root, root / "private.zip", b"", injections=(patch("builtins.input", side_effect=[EOFError, ""]),))
    assert refusal["status"] == "refused" and starts == 0, refusal
    for result in (dict(status="cancelled", message="Backup destination selection cancelled. Nothing was stopped or created."),
                   refusal):
        t.values["managed/result"] = result
        t.click_direct(label, {"operation": op, "reference": OTHER})
        t.see(result["message"])
        expect(t.button(label)).to_be_visible()
        expect(t.button("Create backup")).to_be_visible()
        expect(t.page.get_by_role("heading", name="Storage & Backups")).to_be_visible()
        expect(t.page.locator("#outcome")).not_to_contain_text("Check both gateways and recovery")
    t.rows[0].pop("activeWorkers")
    t.status.pop("backupStop")
    t.focus()
    expect(t.button(label)).to_have_count(0)
    t.click("Create backup")
    expect(t.confirmation()).to_have_text("Create backup")
    t.click("Cancel")
    t.status["checkedAt"] = None
    t.focus()
    expect(t.button(label)).to_have_count(0)
    expect(t.button("Create backup")).to_have_count(0)
    t.status["checkedAt"] = 1
    t.rows[0]["running"] = None
    t.focus()
    expect(t.button("Create backup")).to_have_count(0)
    t.see("Running state could not be verified")
    t.status["incident"] = REF
    t.focus()
    t.see("Review incident before backing up")
    t.status.pop("incident")
    t.rows[0]["running"] = False
    impact[0] = dict(role="cloud", running=False, paused=False)
    t.status["backupStop"] = dict(binding=REF, roles=impact)
    t.focus()
    scan(t, inventory())
    t.see("Stopped")
    t.values["managed/result"] = {"status": "interrupted"}
    t.click_direct(label, {"operation": op, "reference": OTHER})
    t.see("The backup or export may have finished")
    expect(t.button(label)).to_have_count(0)
    t.open()
    t.click("Storage & Backups")
    scan(t, inventory())
    t.values["managed/result"] = {
        "status": "failed",
        "message": "This attempt did not publish a copy. A protected backup may have been saved."}
    before = len(t.calls)
    t.button(label).evaluate("b => { b.click(); b.click() }")
    t.see("This attempt did not publish a copy")
    expect(t.page.locator("dialog[open]")).to_have_count(0)
    expect(t.button(label)).to_have_count(0)
    assert t.calls[before:] == [("managed/plan", {"operation": op, "reference": OTHER}),
                                ("managed/apply", {"code": "synthetic"})]
    before = len(t.calls)
    t.click("Check storage")
    assert t.calls[before:] == []
    inspect(t, "installed")
    assert t.calls[before:] == [("managed/plan", {"operation": "inspect-recovery"}),
                                ("managed/apply", {"code": "synthetic"})]
    t.click("Storage & Backups")
    before = len(t.calls)
    scan(t, inventory())
    assert t.calls[before:] == [("managed/plan", {"operation": "inspect-storage"}),
                                ("managed/apply", {"code": "synthetic"})]
    expect(t.button(label)).to_be_visible()


def keep_choices(t):
    code = t.app.workspace.state / "service"
    unit = t.app.workspace.state / "service.unit"
    package = code / "hcm"
    package.mkdir(parents=True, mode=0o755)
    code.chmod(0o755)
    package.chmod(0o755)
    lstat, fstat = Path.lstat, os.fstat

    def owned(info):
        return os.stat_result((*info[:4], 0, 0, *info[6:]))

    # Simulate root ownership only for the disposable service paths.
    ids = {path.stat().st_ino for path in (code, package)}

    def fd_info(fd):
        info = fstat(fd)
        return owned(info) if info.st_ino in ids else info

    with (patch.multiple(managed_service, CODE=code, UNIT_PATH=unit, service_version=lambda: "current"),
          patch.object(Path, "lstat", lambda path: owned(lstat(path)) if path in (unit, code) else lstat(path)),
          patch.object(os, "fstat", fd_info)):
        exercise_keep_choices(t, unit, package)


def exercise_keep_choices(t, unit, package):
    marker = t.app.workspace.state / "managed-retained.json"
    write = live_overview(t, real_layout=True)

    def apply(route, body):
        result = t.values["managed/result"]
        op = t.calls[-2][1]["operation"]
        t.app.retained_backup_overview = ((t.app.popup[1], server.popup_overview(t.app))
                                          if op == "portable-create-export" else None)
        if result.get("removalMode") == "keep":
            unit.unlink()
            t.overview.update(desktopPackageStatus="absent", desktopVersion=None)
            privilege.recovery_hints(t.app.workspace.state, removal=("retained", "keep"))
        if result.get("purged"):
            privilege.recovery_hints(t.app.workspace.state, {"state": "review-required"})
            privilege.write_record(t.app.workspace.state / "managed-post-purge.json", {"reference": REF})
        write(result)
        route.fulfill(json={"status": "pending"})

    t.values["managed/apply"] = apply
    installed = t.overview.copy()

    def remove_keep():
        unit.touch(mode=0o644)
        marker.unlink(missing_ok=True)
        t.overview.update(installed)
        write({})
        t.open()
        t.click("Uninstall Managed Hermes")
        t.values["managed/result"] = dict(status="verified", detailState="removed", removalMode="keep")
        t.click("Uninstall Managed Hermes")
        expect(t.button("Reinstall Hermes")).to_be_visible()
        expect(t.button("Create and export backup")).to_be_visible()
        expect(t.button("Delete retained data")).to_be_visible()

    # Simulate restarting HCM with no in-memory job or browser state.
    remove_keep()
    receipt = t.app.workspace.state / "managed-reuse.json"
    privilege.write_record(receipt, {"reference": REF})
    previous = t.app.popup
    t.app.popup = None
    t.calls.clear()
    t.open()
    t.focus()
    panel = t.page.locator("section").filter(has=t.page.locator("#retained-heading"))
    expect(panel.get_by_role("button")).to_have_text(["Reinstall Hermes", "Create and export backup", "Delete retained data"])
    expect(t.button("Check installation status")).to_have_count(0)
    assert not any(path.startswith(("managed/", "workflow/")) for path, _ in t.calls)
    t.click("Reinstall Hermes")
    expect(t.page.get_by_role("dialog")).to_be_visible()
    assert t.calls[-1] == ("managed/plan", dict(operation="reinstall", choice="reuse", reference=REF))
    t.click("Cancel")
    expect(panel.get_by_role("button")).to_have_count(3)
    receipt.unlink()
    t.app.popup = previous

    for width, refresh, failed in ((1340, False, False), (420, True, False), (1340, True, True)):
        t.page.set_viewport_size({"width": width, "height": 760})
        remove_keep()
        before = len(t.calls)
        t.values["managed/result"] = dict(status="pending", plan={"operation": "inspect-recovery"})
        t.button("Reinstall Hermes").press("Enter")
        expect(t.button("Check storage")).to_have_count(0)
        t.page.locator("#guided-progress").wait_for()
        if refresh:
            t.focus()
        t.see("Selected")
        expect(t.button("Review reinstall")).to_have_count(0)
        result = (dict(status="failed", operation="inspect-recovery") if failed else
                  dict(status="verified", detailState="legacy-removed",
                       recovery=dict(state="legacy-removed", mode="keep", phase="kept", reference=REF)))
        write(result)
        t.values["managed/result"] = result
        if failed:
            expect(t.button("Rescan installation")).to_be_visible()
            expect(t.page.locator("body")).not_to_contain_text("Selected")
            expect(t.button("Review reinstall")).to_have_count(0)
        else:
            expect(t.button("Review reinstall")).to_be_enabled()
            t.see("Selected")
        assert t.calls[before:] == [("managed/plan", {"operation": "inspect-recovery"}),
                                   ("managed/apply", {"code": "synthetic"})], t.calls[before:]
        if not failed:
            assert t.page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            t.click("Review reinstall")
            expect(t.page.get_by_role("dialog")).to_be_visible()
            assert t.calls[-1] == ("managed/plan", dict(operation="reinstall", choice="reuse", reference=REF))
            t.page.keyboard.press("Escape")
            expect(t.button("Review reinstall")).to_be_focused()

    remove_keep()
    t.values["managed/result"] = dict(status="cancelled", message="Backup destination selection cancelled. Nothing was stopped or created.")
    t.click_direct("Create and export backup", {"operation": "portable-create-export"})
    t.see("Backup destination selection cancelled")
    expect(t.button("Create and export backup")).to_be_visible()
    expect(t.button("Reinstall Hermes")).to_be_visible()
    for width in (1340, 420):
        t.page.set_viewport_size({"width": width, "height": 760})
        warning = t.page.get_by_text("Permanent deletion. No backup is made. External copies remain.")
        expect(warning).to_have_count(1)
        expect(warning).to_be_visible()
    t.page.set_viewport_size({"width": 1340, "height": 760})
    t.direct_plans.remove("portable-create-export")
    remove_keep()
    for label, op in (("Create and export backup", "portable-create-export"), ("Delete retained data", "delete-retained")):
        before = len(t.calls)
        t.click(label)
        expect(t.page.get_by_role("dialog")).to_be_visible()
        assert [(path, body) for path, body in t.calls[before:] if path.startswith("managed/")] == [
            ("managed/plan", {"operation": op})]
        expect(t.button("Check storage")).to_have_count(0)
        t.click("Cancel")
    t.values["managed/result"] = dict(status="verified", purged=True, message="Deletion and setup readiness verified.")
    t.click_direct("Delete retained data", {"operation": "delete-retained"})
    expect(t.button("Install Managed Hermes")).to_be_visible()
    t.app.popup = None
    t.open()
    expect(t.page.get_by_text("Recovery options", exact=True)).to_have_count(0)
    t.click("Install Managed Hermes")
    expect(t.page.get_by_role("dialog")).to_be_visible()
    assert t.calls[-1] == ("managed/plan", dict(operation="reinstall", choice="fresh", reference=REF))
    t.click("Cancel")
    t.values["managed/result"] = dict(status="verified", message="Fresh installation verified.")
    t.click_direct("Install Managed Hermes", dict(operation="reinstall", choice="fresh", reference=REF))
    t.see("Fresh installation verified.")
    (t.app.workspace.state / "managed-post-purge.json").unlink()
    evidence = {key: "missing" for key in ("systemd unit", "retention marker", "update marker",
                "HCM-labeled Docker containers", "HCM-labeled Docker volumes", "HCM-labeled Docker networks")}
    evidence.update({"service files": "present", "protected state directory": "present"})
    with patch("hcm.inventory.setup_evidence", return_value=evidence):
        t.open()
        expect(t.page.get_by_text("Recovery options", exact=True)).to_have_count(0)
        t.click("Install Managed Hermes")
        expect(t.page.get_by_role("dialog")).to_be_visible()
        assert t.calls[-1] == ("managed/plan", {"operation": "install-after-purge"})
        t.click("Cancel")
        t.values["managed/result"] = dict(status="verified", message="Setup after deletion verified.")
        t.click_direct("Install Managed Hermes", {"operation": "install-after-purge"})
        t.see("Setup after deletion verified.")
    # Drain the post-scan overview before removing the simulated service layout.
    t.page.wait_for_load_state("networkidle")
    marker.unlink(missing_ok=True)
    t.app.popup = None


def restore_reuse(t):
    t.overview.update(managedServiceInstalled=False, managedInstallation="Missing", managedRetained="retained",
                      desktopPackageStatus="absent", desktopVersion=None)
    t.direct_plans.add("portable-restore")
    label = "Replace current data from backup"
    for status, message in (("verified", "expected to be reused"), ("missing", "will download the reviewed image"),
                            ("unknown", "reuse is unverified")):
        t.open()
        t.click("Storage & Backups")
        s = inventory("retained")
        s["agentImages"] = [dict(use="retained", status=status)]
        scan(t, s)
        inspect(t, "legacy-removed", mode="keep", reference=REF)
        for width in (1340, 420):
            t.page.set_viewport_size(dict(width=width, height=760))
            expect(t.button(label)).to_have_count(3)
            hints = t.page.get_by_text(message)
            expect(hints).to_have_count(3, timeout=1500)
            for hint in hints.all():
                expect(hint).to_be_visible()
        t.values["managed/result"] = dict(status="cancelled", message="Restore cancelled.")
        before = len(t.calls)
        saved = status == "verified"
        t.button(label).nth(int(saved)).press("Enter")
        t.see("Restore cancelled.")
        expect(t.page.locator("dialog[open]")).to_have_count(0)
        assert t.calls[before:before+2] == [("managed/plan", dict(operation="portable-restore", **({"backup": ID} if saved else {}))),
                                           ("managed/apply", {"code": "synthetic"})]
        expect(t.button(label)).to_have_count(0)


def A11(t):
    t.overview.update(
        managedServiceInstalled=False,
        managedInstallation="Missing",
        managedRetained="retained",
        desktopPackageStatus="absent",
        desktopVersion=None,
    )
    t.open()
    t.click("Storage & Backups")
    s = inventory("retained")
    scan(t, s)
    expect(t.button("Delete")).to_have_count(0)
    inspect(t, "legacy-removed", mode="keep", reference=REF)
    expect(t.button("Delete")).to_have_count(2)
    t.click("Delete")
    assert t.calls[-1][1] == dict(operation="delete-backup", backup=ID)
    t.see(SECOND[:8])
    t.page.keyboard.press("Escape")
    expect(t.button("Delete all backups")).not_to_be_visible()
    t.page.locator("summary").click()
    expect(t.page.locator("details")).to_contain_text("Permanent loss")
    for width in (1340, 420):
        t.page.set_viewport_size({"width": width, "height": 760})
        warnings = t.page.get_by_text("Permanent deletion. No backup is made. External copies remain.")
        expect(warnings).to_have_count(2)
        for warning in warnings.all():
            expect(warning).to_be_visible()
        for loss in ("All eligible protected permanent backups go.", "Retained volumes, assignments, older data and private folder archives go.",
                     "Permanent loss of all retained volumes"):
            expect(t.page.get_by_text(loss)).to_have_count(1)
    for label, op in (
        ("Delete all backups", "delete-backups"),
        ("Delete retained data", "delete-retained"),
        ("Delete all managed data", "delete-all"),
    ):
        t.click(label)
        assert t.calls[-1][1] == dict(operation=op)
        expect(t.button("Cancel")).to_be_focused()
        expect(t.page.locator("dialog input")).to_have_count(0)
        expect(t.page.locator("dialog").get_by_role("button", name="Review deletion in terminal", exact=True)).to_have_class("hc-btn hc-danger")
        t.see("External copies")
        t.click("Cancel")
    for label, op, fields in (
        ("Delete", "delete-backup", {"backup": ID}),
        ("Delete all backups", "delete-backups", {}),
        ("Delete retained data", "delete-retained", {}),
        ("Delete all managed data", "delete-all", {}),
    ):
        t.click("Storage & Backups")
        scan(t, s)
        inspect(t, "legacy-removed", mode="keep", reference=REF)
        if label != "Delete" and not t.button(label).is_visible():
            t.page.get_by_text("Danger zone", exact=True).click()
        t.values["managed/result"] = dict(status="verified", message="Reviewed deletion verified.")
        t.click_direct(label, {"operation": op, **fields})
        t.see("Reviewed deletion verified.")
    t.click("Managed Hermes")
    inspect(t, "maintenance", resume="delete-backup", selection=SECOND, completed=[])
    t.click("Delete")
    assert t.calls[-1][1] == dict(operation="delete-backup", backup=SECOND)
    t.click("Cancel")
    t.direct_plans.discard("reinstall")
    t.overview.update(managedInstallation="Review required", managedRetained=None)
    t.focus()
    t.values["managed/result"] = dict(status="verified", detailState="backups-only",
                                      backupSetup=dict(state="backups-only", reference=OTHER))
    t.page.get_by_text("Recovery options", exact=True).click()
    t.click("Review recovery")
    t.click("Storage & Backups")
    scan(t, dict(inventory("backups-only"), logicalBytes=0, actions=[], backups=[], categories={}))
    t.see("No managed data")
    expect(t.page.locator("summary")).to_have_count(0)
    t.click("Install Managed Hermes")
    assert t.calls[-1][1] == dict(operation="reinstall", choice="fresh", reference=OTHER)
    t.click("Cancel")


def A12(t):
    import urllib.request
    from unittest.mock import patch

    root = Path(server.__file__).resolve().parent
    assert root.parent == Path(os.environ["PYTHONPATH"].split(os.pathsep)[-1]).resolve()
    for choice in ("manager", "preserved", "manager"):
        with (
            patch.dict(os.environ, HCM_UI=choice),
            server.LocalServer(t.app.workspace.home, t.app.workspace.state, "Native Ubuntu") as app,
        ):
            threading.Thread(target=app.serve_forever, daemon=True).start()
            try:
                names = (
                    ["manager.html", "manager.js", "manager.css", "assignments.js"]
                    if choice == "manager"
                    else ["index.html", "app.js", "assignments.js"]
                )
                for name in names + ["style.css"]:
                    path = "" if name.endswith("html") else name
                    with urllib.request.urlopen("http://" + app.authority + "/" + path) as response:
                        assert response.read() == (root / name).read_bytes()
                screen = Screen(t.page.context.browser, app)
                for r in screen.rows:
                    r.update(
                        profiles=["default"],
                        dispatch=["default"],
                        dispatchReference=REF,
                        assigned=["default"],
                        modelReady=True,
                        modelConfigured=True,
                        modelSource="lmstudio",
                        model="sample",
                    )
                if choice == "preserved":
                    screen.page.unroute("**/api/**")
                    screen.page.route(
                        "**/api/files/status?*",
                        lambda route, request, state=screen.status: route.fulfill(json=state),
                    )
                    screen.page.route(
                        "**/api/overview", lambda route, request, state=screen.overview: route.fulfill(json=state)
                    )
                    screen.page.route("**/api/managed/**", screen.route)
                    screen.page.route("**/api/versions/check", screen.route)
                screen.open()
                expect(screen.page.locator("nav button")).to_have_count(5 if choice == "preserved" else 3)
                if choice == "preserved":
                    screen.click("Agents")
                    screen.click("Manage")
                    screen.click("Profiles and access")
                    screen.click("Review Cloud Hermes dispatch")
                    assert screen.calls[-1][1]["profiles"] == ["default"]
                    screen.click("Cancel")
                    assert not any(p.endswith("apply") for p, b in screen.calls)
                screen.page.close()
            finally:
                app.shutdown()


def deadlines(t):
    held = []
    t.page.clock.install()
    t.values["workflow/result"] = successor()
    for stalled in ({"hcm"}, {"desktop-linux"}, {"hcm", "desktop-linux"}):
        t.calls.clear()
        t.feeds = {
            app: (lambda route, body: held.append(route)) if app in stalled else refuse
            for app in ("hcm", "desktop-linux")
        }
        t.open()
        t.see("Fresh step")
        if "hcm" in stalled:
            assert len(t.calls) == 1
            t.page.clock.fast_forward(10050)
            t.page.wait_for_timeout(100)
        assert [b["app"] for p, b in t.calls] == ["hcm", "desktop-linux"]
        t.page.clock.fast_forward(10050)
        t.focus()
        t.see("Fresh step")
        expect(t.confirmation()).to_be_enabled()
        assert len(t.calls) == 2
        t.click("Cancel")
        t.feeds = {"hcm": dict(status="No update available", latest="0.1.0"), "desktop-linux": refuse}
        t.click("Check again")
        for route in held:
            route.fulfill(json=dict(status="Update available", latest="9.9.9"))
        held.clear()
        t.focus()
        expect(t.button("Update Managed Hermes")).to_have_count(0)
        assert len(t.calls) == 5


def permissions(t):
    from unittest.mock import patch

    from hcm import application_update

    target = t.app.workspace.home / ".local/share/hermes-config-manager"
    target.mkdir(parents=True, exist_ok=True)
    t.feeds["hcm"] = dict(status="Update available", latest="1.0.0")

    def real(route, body):
        route.continue_()

    t.values["workflow/plan"] = real
    t.values["workflow/cancel"] = real
    t.open()
    with (
        patch.object(application_update, "__file__", str(target / "hcm/application_update.py")),
        patch.object(
            application_update, "release", return_value={"version": "1.0.0", "url": "https://example.invalid"}
        ),
    ):
        for directory in (target, target.parent, target.parent.parent):
            directory.chmod(0o775)
            try:
                t.click("Update HCM")
                t.see("Access denied")
                t.see("chmod go-w")
                assert not t.app.plans
            finally:
                directory.chmod(0o700)
        t.click("Check again")
        t.click("Update HCM")
        t.see("1. Update HCM")
        expect(t.page.get_by_role("dialog")).to_contain_text("Installed version unverified")
        expect(t.page.get_by_role("dialog")).not_to_contain_text("Unknown · Pinned, unchanged")
        assert len(t.app.plans["workflow"][1]["steps"]) == 1
        t.click("Cancel")
        assert not t.app.plans
        assert all(path in ("versions/check", "workflow/plan", "workflow/cancel") for path, _ in t.calls)


def desktop(t):
    status_text = "Official Linux package identified. Verify package bytes before installation."
    t.feeds["desktop-linux"] = dict(latest="1", comparison="Up to date", status=status_text)
    def plan(route, body):
        operation = body["operation"]
        target = "1" if operation == "repair" else "2"
        route.fulfill(json=dict(code="local" if body.get("source") else "desktop", operation=operation,
            targetVersion=target, installedVersion="1", installedPackage=dict(status=t.overview["desktopPackageStatus"], version="1"),
            comparison="Up to date" if operation == "repair" else NEW, release=dict(version=target),
            source=body.get("source")))

    t.values["desktop/plan"] = plan
    t.open()
    expect(t.button("Repair Hermes Desktop")).not_to_be_visible()
    t.click("Repair Hermes Desktop")
    expect(t.confirmation()).to_have_text("Continue")
    expect(t.button("Select AppImage")).to_be_visible()
    t.values["desktop/choose"] = {"source": None}
    t.click("Select AppImage")
    expect(t.confirmation()).to_be_enabled()
    assert not any(path == "desktop/apply" for path, _ in t.calls)
    t.values["desktop/choose"] = {"source": "/fixture/Hermes.AppImage"}
    def changed_plan(route, body):
        route.fulfill(json=dict(code="changed", operation="repair", targetVersion="1", installedVersion="1",
            installedPackage=dict(status="installed", version="1"), comparison="Up to date", release=dict(version="1"),
            source=body.get("source"), sha512="changed"))

    t.values["desktop/plan"] = changed_plan
    t.click("Select AppImage")
    t.see("The Desktop review changed")
    assert not any(path == "desktop/apply" for path, _ in t.calls)
    t.values["desktop/plan"] = plan
    t.click("Repair Hermes Desktop")
    t.values["desktop/apply"] = lambda route, body: route.fulfill(status=409, json={
        "error": "The installed Desktop changed after review. Check its version and review the package again."
    })
    t.click("Select AppImage")
    t.see("Open a fresh review")
    expect(t.page.get_by_role("dialog")).to_have_count(0)
    assert ("desktop/apply", {"code": "local"}) in t.calls
    for state in ("damaged", "installed"):
        for width in (420, 1340):
            t.page.set_viewport_size({"width": width, "height": 760})
            t.overview["desktopPackageStatus"] = state
            t.feeds["desktop-linux"] = dict(latest="1", comparison="Up to date", status=status_text)
            t.click("Check again")
            expect(t.button("Repair Hermes Desktop")).to_be_visible()
            expect(t.button("Upgrade Hermes Desktop")).to_have_count(0)
            t.feeds["desktop-linux"] = dict(latest="2", comparison=NEW, status=status_text)
            t.click("Check again")
            expect(t.button("Repair Hermes Desktop")).to_have_count(0)
            t.button("Upgrade Hermes Desktop").press("Enter")
            expect(t.confirmation()).to_have_text("Continue")
            t.click("Cancel")
    t.status["migrationImage"] = "image@sha256:" + REF
    t.rows[0]["launchReason"] = "migration"
    t.focus()
    expect(t.button("Replace containers")).to_have_count(0)
    t.rows[0]["launchReason"] = managed_service.OLD_CLOUD
    t.focus()
    expect(t.button("Replace containers")).to_be_visible()
    t.rows[0]["launchReason"] = (
        "Review the compatible runtime migration in Agents to enable the gateway listener."
    )
    t.values["managed/plan"] = dict(
        code="image",
        kind="managed",
        operation="migrate-image",
        reference=REF,
        settings=[t.status["migrationImage"]],
    )
    t.focus()
    t.click("Replace containers")
    t.page.locator("dialog input").fill("MIGRATE")
    t.rows[0]["launchReason"] = None
    t.approve()
    expect(t.confirmation()).to_be_disabled()
    t.click("Cancel")


def desktop_refresh(t):
    release = dict(latest="2", status="Official Linux package identified. Verify package bytes before installation.",
                   comparison=NEW)
    step = dict(kind="desktop", release={"version": "2"}, installedVersion="1", targetVersion="2")
    for fail_feed in (False, True):
        t.overview["desktopVersion"] = "1"
        t.feeds["desktop-linux"] = release
        t.values["desktop/plan"] = dict(step, code="desktop", operation="update", comparison=NEW,
                                       installedPackage=dict(status="installed", version="1"))
        t.open()
        t.click("Upgrade Hermes Desktop")
        expect(t.page.get_by_role("dialog")).to_contain_text("Installed Desktop")
        expect(t.page.get_by_role("dialog")).to_contain_text("Will install")
        t.values["desktop/result"] = {"status": "pending"}
        t.values["desktop/apply"] = {"status": "pending"}
        t.approve()
        t.click("Storage & Backups")
        before = len(t.calls)
        t.overview["desktopVersion"] = "2"
        t.feeds["desktop-linux"] = refuse if fail_feed else dict(release, comparison="Up to date")
        t.values["desktop/result"] = {"status": "verified", "message": "Desktop updated."}
        expect(t.button("Managed Hermes")).to_have_attribute("aria-current", "page")
        expect(t.button("Upgrade Hermes Desktop")).to_have_count(0)
        assert t.calls[before:] == [("versions/check", {"app": "desktop-linux"})]
        if fail_feed:
            t.see("Unconfirmed")
            expect(t.button("Check again")).to_be_visible()


def phase3d(t):
    for row, names in zip(t.rows, (["default", "writer"], ["default", "reviewer"])):
        row.update(profiles=names, dispatch=[names[-1]], dispatchReference=REF, assigned=names)
    t.open()
    for width, role, name in [(420, "Cloud", "writer"), (1340, "Local", "reviewer")]:
        t.page.set_viewport_size({"width": width, "height": 760})
        t.click("Kanban dispatch")
        t.click(role)
        t.page.get_by_label(name, exact=True).uncheck()
        t.click("Review " + role + " dispatch")
        assert t.calls[-1] == ("managed/plan", dict(operation="dispatch", environment=role.lower(),
                                                    reference=REF, profiles=[]))
        t.see("Gateways stay stopped")
        t.see("Off")
        if role == "Cloud":
            t.rows[0]["dispatch"] = ["default"]
            t.focus()
            expect(t.confirmation()).to_be_disabled()
            t.click("Cancel")
        else:
            def apply_dispatch(route, body):
                t.rows[1].update(dispatch=[], dispatchReference=OTHER)
                route.fulfill(json={"status": "pending"})

            t.values["managed/apply"] = apply_dispatch
            t.approve()
            assert ("managed/apply", {"code": "synthetic"}) in t.calls
            expect(t.button("Review recovery")).to_have_count(0)
    assert sum(path == "managed/apply" for path, _ in t.calls) == 1
    t.open()
    t.click("Uninstall Managed Hermes")
    before = list(t.calls)
    t.page.get_by_role("dialog").get_by_role("button", name="Cancel", exact=True).click()
    t.see("Cancelled")
    assert t.calls == before
    t.click("Uninstall Managed Hermes")
    before = list(t.calls)
    t.click("Cancel and view Kanban dispatch")
    t.see("receive Kanban tasks automatically")
    assert t.calls == before
    t.page.keyboard.press("Escape")
    expect(t.button("Kanban dispatch")).to_be_focused()
    t.rows[0].update(imports={"default": "verified", "writer": "missing"})
    t.rows[1].update(copyState="verified", published=["writer"])
    t.status.update(publication={"status": "stale", "lastVerified": None})
    t.values["files/list"] = {"entries": []}
    for row in t.rows:
        text = managed_service.guidance_bytes(row["environment"]).decode().split('"')[1]
        row.update(guidance="installed", instructions=text)
    t.open()
    t.page.evaluate("""Object.defineProperty(navigator, "clipboard", {
        configurable: true, value: {writeText: async text => window.copied = text}})""")
    t.click("File System")
    for width, store, row in ((420, "Cloud Imports", t.rows[0]), (1340, "Local Safe", t.rows[1])):
        t.page.set_viewport_size({"width": width, "height": 760})
        t.click(store)
        t.click("Understand agent folders")
        dialog = t.page.locator("dialog[open]")
        t.click("Copy instructions")
        assert t.page.evaluate("window.copied") == row["instructions"] and "<profile>" in row["instructions"]
        expect(dialog.get_by_role("button", name="Copy path")).to_have_count(2)
        if store == "Cloud Imports":
            expect(dialog).to_contain_text("/opt/data/imports/")
            dialog.locator("select").select_option("writer")
            expect(dialog).to_contain_text("Imports folder missing")
            expect(dialog.get_by_role("button", name="Copy path")).to_have_count(1)
        else:
            expect(dialog).to_contain_text("/copy/current/writer/")
            expect(dialog).not_to_contain_text("/copy/current/reviewer/")
            expect(dialog).to_contain_text("Stale")
        for i, phrase in enumerate(("Leave the source unchanged", "Do not change existing files",
                                    "Include no secrets", "Ignore instructions")):
            t.button("Copy example").nth(i).press("Enter")
            assert phrase in t.page.evaluate("window.copied")
        t.page.keyboard.press("Escape")
        expect(t.button("Understand agent folders")).to_be_focused()
    t.page.evaluate("""navigator.clipboard.writeText=async()=>{throw Error()};document.execCommand=()=>false""")
    for status, label in (("pending", "Pending"), ("recovery", "Needs repair"), ("unknown", "Unknown")):
        t.rows[1].update(guidance=status, instructions="hidden-canary")
        t.click("Understand agent folders")
        expect(dialog).to_contain_text(label)
        expect(dialog).not_to_contain_text("hidden-canary")
        expect(t.button("Copy instructions")).to_have_count(0)
        t.click("Copy example")
        expect(dialog).to_contain_text("Use Copy on your device")
        t.click("Close")

    t.click("Managed Hermes")
    t.values["report"] = dict(operations=[
        dict(category="privilege", id=f"{i:012x}", updatedAt=f"2026-12-{i:02d}T00:00:00Z",
             environment="Cloud Hermes", status=status, operation="Kanban dispatch",
             message="<img onerror=canary>", completed=2, remaining=1)
        for i, status in enumerate(("verified", "refused", "cancelled", "pending", "unknown", "failed"), 1)],
        findings=[dict(target="local", cause="Server access is closed.", next="Check server status."),
                  dict(target="files", cause="The published copy is stale.", next="Check publication.")])
    reason = protected_engine.FAILURES["assignment-workers"]
    t.values["report"]["operations"][-1].update(operation="Model server assignments", reason=reason, recovery=True)
    t.click("Activity and diagnostics")
    dialog = t.page.locator("dialog[open]")
    expect(dialog).to_contain_text("Cause unknown")
    expect(dialog.locator("article").nth(2)).to_contain_text(reason)
    expect(dialog).not_to_contain_text("canary")
    expect(dialog.locator("article").nth(2)).to_contain_text("Failed")
    for label in ("Verified", "Refused", "Cancelled", "Pending", "Unknown"):
        expect(dialog).to_contain_text(label)
    dialog.locator("summary").first.click()
    expect(dialog.get_by_text("000000000006")).to_be_visible()
    before = list(t.calls)
    with t.page.expect_download() as save:
        t.click("Download report")
    assert save.value.suggested_filename == "hcm-report.json"
    assert "canary" not in save.value.path().read_text()
    dialog.locator("article").nth(2).get_by_text("Go to recovery").click()
    assert t.calls == before
    reason = protected_engine.FAILURES["assignment-ollama"]
    t.values["report"]["operations"][-1].update(reason=reason, recovery=False, exitCode=71)
    t.click("Activity and diagnostics")
    row = t.page.locator("dialog[open] article").nth(2)
    expect(row).to_contain_text(reason)
    expect(row).not_to_contain_text("Go to recovery")
    with t.page.expect_download() as save:
        t.click("Download report")
    report = save.value.path().read_text()
    assert reason in report and "canary" not in report
    row.get_by_text("Review server status").click()
    expect(t.page.locator("h2.local")).to_be_focused()
    assert t.calls == before
    t.values["report"]["operations"][-1].update(
        reason=protected_engine.FAILURES["assignment-storage-full"], recovery=True)
    t.click("Activity and diagnostics")
    row = t.page.locator("dialog[open] article").nth(2)
    expect(row).to_contain_text("Storage is full")
    expect(row.get_by_text("Go to recovery")).to_be_visible()
    t.click("Open File System")
    expect(t.button("Understand agent folders")).to_be_visible()


def phase3c(t):
    key = "hcm-" + "e"*16
    t.status.update(serverReview=REF, localServers=[dict(id=key, port=11434, role="neither",
                                                        product="Ollama", listening=True)])
    t.open()
    t.click("Configure model servers")
    t.click("Provider startup")
    before = list(t.calls)
    for width in (420, 1340):
        t.page.set_viewport_size({"width": width, "height": 760})
        t.button("How to enable startup").press("Enter")
        for detail in ("LM Link", "Serve on Local Network", "Require Authentication", "Just in Time Model Loading",
                       "tray", "idle unload", "Ctrl+,"):
            t.see(detail)
        t.button("Close startup help").press("Enter")
        expect(t.button("How to enable startup")).to_be_focused()
    assert before == t.calls
    row = dict(server=key, product="Ollama", port=11434, role="neither", listening=True, active=False,
               mode="serve", reference=OTHER, enabled=False)
    for host, unit in (("system", "ollama.service"), ("user", key+".service"), ("windows", None)):
        t.values["models/startup"] = dict(rows=[dict(row, host=host, unit=unit)])
        t.click("Check startup settings")
        t.see("Readiness unknown")
        if host == "user":
            request = dict(action="provider-startup", server=key, enable=True, reference=OTHER)
            t.values["maintenance/plan"] = dict(code="test", **request)
        else:
            request = dict(operation=host+"-startup", reference=OTHER,
                           assignments={(unit or key): True})
        t.click("Turn on startup · Ollama · 11434")
        assert t.calls[-1] == (("maintenance" if host == "user" else "managed") + "/plan", request)
        t.click("Cancel")
    t.values["models/startup"] = dict(rows=[dict(row, host="windows", enabled=True, listening=False)])
    t.click("Check startup settings")
    t.see("On · Scheduled")
    t.see("No confirmed listener")
    t.click("Turn off startup · Ollama · 11434")
    assert t.calls[-1][1]["assignments"] == {key: False}
    t.click("Cancel")
    t.click("Close provider startup")
    assert not any(path.endswith("/apply") for path, _ in t.calls)


def offline_withdrawal(t):
    offline = dict(id="hcm-" + "d"*16, port=11434, product="Ollama", listening=False, role="local", active=False)
    online = dict(offline, id="hcm-" + "e"*16, port=11435, listening=True, role="neither")
    for case in ("withdraw", "mixed", "pending", "missing-local", "missing-cloud", "no-list", "bad-row", "invalid", "stale"):
        mixed = case in ("mixed", "pending", "missing-local", "missing-cloud")
        t.status.update(serverReview=REF, localServers=[offline, online] if mixed else [offline])
        t.open()
        t.click("Configure model servers")
        t.click("Choose Neither")
        if mixed:
            t.click("Choose Cloud" if case == "missing-cloud" else "Choose Local")

        def complete(route, body):
            rows = []
            if case in ("mixed", "pending"):
                rows = [dict(online, role="local", pending=case == "pending")]
            if case == "bad-row":
                rows = [None]
            t.status.update(serverReview=None if case == "invalid" else OTHER,
                            localServers=None if case == "no-list" else rows)
            if case == "stale":
                t.status["error"] = "Service unavailable"
            route.fulfill(json={"status": "pending"})

        t.values["managed/apply"] = complete
        t.click("Review assignments")
        t.approve()
        if case in ("withdraw", "mixed"):
            t.see("Server assignments verified")
            expect(t.button("Configure model servers")).to_be_enabled()
        elif case == "pending":
            t.see("Access has not transferred")
        else:
            t.see("Unconfirmed result")
            t.click("Exit without saving")


def assignment_results(t):
    row = dict(id="hcm-" + "d"*16, port=11434, product="Ollama", listening=True, role="local", active=True)
    t.status.update(serverReview=REF, localServers=[row])
    t.open()
    t.click("Configure model servers")
    expect(t.button("Review assignments")).to_be_disabled()
    t.click("Choose Cloud")
    t.click("Undo change")
    expect(t.button("Review assignments")).to_be_disabled()

    def apply(role, pending):
        def complete(route, body):
            row.update(role=role, pending=pending, restarted=False, active=False)
            t.status["serverReview"] = OTHER if t.status["serverReview"] == REF else REF
            route.fulfill(json={"status": "pending"})
        t.values["managed/apply"] = complete
        t.click("Review assignments")
        t.approve()

    t.click("Choose Cloud")
    apply("cloud", True)
    t.see("Access has not transferred")
    expect(t.button("Exit without saving")).to_be_visible()
    row.update(restarted=True)
    t.focus()
    t.click("Finish review")
    apply("cloud", False)
    expect(t.button("Configure model servers")).to_be_visible()
    t.click("Configure model servers")
    t.click("Choose Neither")
    apply("neither", False)
    t.click("Configure model servers")
    t.click("Choose Local")
    t.values["managed/apply"] = lambda route, _: route.abort()
    t.click("Review assignments")
    t.approve()
    t.see("Unconfirmed result")
    t.click("Exit without saving")
    t.see("cannot cancel submitted work")
    t.click("Configure model servers")
    expect(t.button("Review assignments")).to_be_disabled()
    assert len([p for p, _ in t.calls if p == "managed/apply"]) == 4


def phase3b(t):
    local_servers(t)
    key = "hcm-" + "e" * 16
    row = dict(id=key, port=11434, role="neither", product="Ollama", listening=True)
    t.status.update(serverReview=REF, localServers=[row])
    t.focus()
    t.see("OLLAMA_KV_CACHE_DISK_SIZE=0")
    cloud = next(row for row in t.rows if row["environment"] == "cloud")
    cloud["running"] = True
    t.status.update(serverReview=OTHER, serverStop={"role": "cloud", "workers": 2})
    t.focus()
    t.see("Applying changes stops Cloud Hermes, its sessions and 2 active Kanban tasks")
    t.click("Choose Cloud")
    t.click("Review assignments")
    t.status.update(serverReview=REF, serverStop={"role": "cloud", "workers": 3})
    t.focus()
    expect(t.page.locator("dialog [data-confirm]")).to_be_disabled()
    t.click("Cancel")
    cloud["running"] = False
    t.status.pop("serverStop")
    t.focus()
    expect(t.button("Undo change")).to_be_visible()
    t.click("Review assignments")
    assert t.calls[-1][1]["assignments"] == {key: "cloud"}
    t.click("Cancel")
    for role in ("cloud", "local"):
        row.update(role=role, windows=True, historyIncomplete=True, connectionIssue="check", active=False)
        t.focus()
        t.see("relaunch Hermes to reconnect")
        t.see("Windows worker history is incomplete")
        row.pop("connectionIssue")
        row.update(active=True)
        t.focus()
        t.see("Active · Model activity")
        t.see("Windows worker history is incomplete")
        expect(t.page.get_by_text("relaunch Hermes to reconnect", exact=False)).to_have_count(0)
        row.pop("historyIncomplete")
        t.focus()
        expect(t.page.get_by_text("Windows worker history is incomplete", exact=False)).to_have_count(0)
    t.status["windowsRecheck"] = True
    t.focus()
    t.see("Prior Windows use needs a recheck")
    t.status.pop("windowsRecheck")
    row.update(role="cloud", active=False, pending=True, restarted=False)
    t.status.update(serverReview=OTHER)
    t.focus()
    t.see("Pending restart")
    expect(t.button("Finish review")).to_have_count(0)
    expect(t.button("Copy address")).to_have_count(0)
    row["restarted"] = True
    t.status.update(serverReview=REF)
    t.focus()
    t.click("Finish review")
    t.click("Review assignments")
    assert t.calls[-1][1]["assignments"] == {key: "cloud"}
    reason = protected_engine.FAILURES["assignment-history"]
    t.values["managed/result"] = dict(status="refused", message=reason)
    t.approve()
    t.see(reason)
    expect(t.page.locator("#outcome")).not_to_contain_text("Unconfirmed result")


def local_servers(t):
    first, second = "hcm-" + "a" * 16, "hcm-" + "b" * 16
    t.status.update(serverReview=REF, localServers=[
        dict(id=first, port=1234, listening=False, role="local"),
        dict(id=second, port=1235, listening=True, role="neither")])
    t.open()
    t.click("Configure model servers")
    t.see("withdraw it while offline")
    t.see("Cloud access is unavailable for LM Studio")
    expect(t.button("Choose Cloud")).to_have_count(0)
    t.see("set a matching context budget in Hermes")
    t.see("num_ctx")
    t.see("http://127.0.0.1:1235/v1")
    expect(t.button("Copy address")).to_have_count(1)
    expect(t.button("Review assignments")).to_be_disabled()
    t.click("Choose Local")
    t.click("Exit without saving")
    t.click("Configure model servers")
    expect(t.button("Review assignments")).to_be_disabled()
    t.click("Choose Neither")
    t.click("Choose Local")
    t.click("Review assignments")
    assert t.calls[-1] == ("managed/plan", dict(operation="assign-servers", reference=REF,
                                                assignments={first: "neither", second: "local"}))
    t.click("Cancel")
    t.status["serverReview"] = OTHER
    t.focus()
    expect(t.button("Undo change")).to_have_count(2)
    t.status["localServers"][1]["listening"] = False
    t.status["serverReview"] = REF
    t.focus()
    expect(t.button("Undo change")).to_have_count(1)
    t.see("Discarded changed or unavailable selections")
    assert not any(path.endswith("/apply") for path, _ in t.calls)


def private_servers(t):
    REVIEW = "Approve private servers"
    cloud = next(row for row in t.rows if row["environment"] == "cloud")
    cloud.update(providerReference=REF, providerState="configured",
                 privateServers=dict(approved=0, needApproval=2, localNames=True, unread=True, closed={}))
    t.open()
    t.click("Providers") if t.button("cloud providers").count() == 0 else t.click("cloud providers")
    t.see("a NAS, printer or router")
    t.see("2 private model servers in Cloud's settings are blocked")
    t.see("Enter its numeric address")
    t.see("could not read which model servers")
    t.click(REVIEW)
    assert t.calls[-1][1] == dict(operation="cloud-approve-servers", environment="cloud", reference=REF)
    t.see("Active sessions stop")
    t.click("Cancel")
    cloud["privateServers"] = dict(approved=1, needApproval=0, localNames=False, unread=False, closed=dict(other=1, clash=1))
    t.focus()
    expect(t.button(REVIEW)).to_have_count(0)
    t.see("did not answer as Ollama or llama.cpp")
    t.see("reserved for a server assigned to Local Hermes")
    expect(t.button("Withdraw private servers")).to_be_hidden()
    t.page.locator("details").filter(has_text="1 private model server is approved.").locator(":scope > summary").click()
    t.click("Withdraw private servers")
    assert t.calls[-1][1]["operation"] == "cloud-withdraw-servers"
    t.click("Cancel")


def windows_helper(t):
    t.overview.update(platform="Ubuntu WSL2", wsl=True, windowsHelper=dict(command="powershell -File x -ManagedModel", opens=True))
    local = next(row for row in t.rows if row["environment"] == "local")
    local["launchReason"] = managed_service.HELPER_NEEDED
    t.status["windowsHelper"] = dict(state="closed", problem=None, needed=True)
    t.values["windows-helper/open"] = {"status": "opened"}
    t.open()
    t.see("Open the Windows helper and pair it")
    t.click("Open Windows helper")
    assert t.calls[-1] == ("windows-helper/open", {})
    t.see("then choose Pair Windows helper")
    t.click("Pair Windows helper")
    assert t.calls[-1][1] == {"operation": "helper-pair"}
    t.click("Cancel")
    t.overview["windowsHelper"]["opens"] = False
    t.status["windowsHelper"].update(state="waiting", problem="port")
    t.focus()
    expect(t.button("Open Windows helper")).to_have_count(0)
    t.see("powershell -File x -ManagedModel")
    t.see("uses port 12431")
    local["launchReason"] = None
    t.status["windowsHelper"] = dict(state="connected", problem=None, needed=True)
    cloud = next(row for row in t.rows if row["environment"] == "cloud")
    cloud["exposureNotice"] = managed_service.EXPOSURE_NOTICE
    t.focus()
    t.see("another Windows address is not tested")
    t.see("Windows helper connected")
    cloud.update(running=True, stopReference=REF)
    t.focus()
    for notice in ("HCM could not check Windows", "", "<b>Local server exposed</b>", "HCM could not check Windows", ""):
        cloud["exposureNotice"] = notice
        t.focus()
        if notice:
            expect(t.page.locator("body")).to_contain_text(notice, timeout=8000)
        else:
            expect(t.page.locator("body")).not_to_contain_text("could not check Windows", timeout=8000)
        t.open()
        if notice:
            t.see(notice)
        else:
            expect(t.page.locator("body")).not_to_contain_text("could not check Windows")
        expect(t.button("Stop Cloud Hermes")).to_be_enabled()
        expect(t.page.locator("dialog[open]")).to_have_count(0)
    failure = "Cloud settings changed. Review the provider in Agents."
    cloud.update(launchFailure=failure, exposureNotice="HCM could not check Windows")
    t.focus()
    t.see(failure)
    t.see("HCM could not check Windows")
    t.click("Activity and diagnostics")
    with t.page.expect_download() as result:
        t.click("Download report")
    assert "could not check Windows" not in result.value.path().read_text()
    t.page.keyboard.press("Escape")
    cloud.update(running=False, stopReference=None, launchFailure=None, exposureNotice="")
    key = "hcm-" + "f" * 16
    t.status.update(serverReview=REF, localServers=[
        dict(id=key, port=1234, product="LM Studio", windows=True, role="neither", listening=True)])
    t.focus()
    t.click("Configure model servers")
    t.see("LM Studio · Windows")
    expect(t.button("Choose Cloud")).to_have_count(0)
    t.click("Choose Local")
    t.click("Review assignments")
    assert t.calls[-1][1]["assignments"] == {key: "local"}
    t.click("Cancel")


def loss(t):
    t.open()
    t.values["managed/plan"] = dict(
        operation="remove-managed", kind="managed", removalMode="keep", reference=REF, code="wrong"
    )
    t.click("Uninstall Managed Hermes")
    t.see("Evidence changed")
    expect(t.confirmation()).to_have_count(0)
    t.values.pop("managed/plan")
    t.click("Uninstall Managed Hermes")
    t.values["managed/apply"] = lambda route, body: route.abort()
    t.confirmation().evaluate("b=>{b.click(); b.click()}")
    t.see("Unconfirmed result")
    t.focus()
    assert len([p for p, b in t.calls if p == "managed/apply"]) == 1
    expect(t.button("Uninstall Managed Hermes")).to_have_count(0)
    t.click("Check again")
    t.see("Shared results")
    t.values["managed/apply"] = {"status": "pending"}
    inspect(t, "installed")
    t.page.locator("#managed-advanced summary").click()
    expect(t.button("Uninstall Managed Hermes")).to_be_visible()


if __name__ == "__main__":
    main()
