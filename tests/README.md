# Test guide

Run commands from the checkout root. Use Python 3.12 or later and python3-yaml on Ubuntu. Before each push, run the focused tests for the changed paths. At the short delivery gate use `./tests/offline.sh` with PowerShell 7 on `PATH` as `pwsh` or set `HCM_TEST_PWSH`, and record CI for the exact pushed head. Offline tests use disposable directories and loopback listeners with synthetic credentials.

## Operations and recovery

The short package guard checks run shared and exclusive opens, interrupted marker refusal and retry after release. Use `PYTHONPATH=tests:. python3 -m unittest test_package_guard` for the Linux executable, including a reader that outlives its launcher. A pseudo-terminal sends Ctrl-C twice during removal and checks that the client receives both interrupts while maintenance stays excluded. The native Windows guard cases run in `tests/windows-offline.ps1` on Windows. On Linux that script compiles the Windows guard source.

Run `PYTHONPATH=tests:. python3 -m unittest test_managed_tools` for retained inventory, desktop adoption and independent removal checks. The short offline job covers terminal cancellation via a pseudo-terminal, staged commands, private launch refusals and the isolated runner before import.

Publication tests use masks 0002, 0022 and 0077, check folder guidance and retry, and interrupt independent removal before and during dispatch. Run `PYTHONPATH=tests:. python3 -m unittest test_wsl_package_transaction` for Windows-order nested deployment and repair. Both desktop-shell platforms repeat installed publication under 0002 in an isolated home. Both desktop-terminal jobs interrupt the waiting review twice before cancelling in xterm.

Run `PYTHONPATH=tests:. python3 -m unittest test_desktop_session test_quit_refresh test_server` on Ubuntu for the private desktop backend and existing API regressions. The desktop cases use OpenSSL and Node to check the inherited readiness pipe, pinned TLS, request framing, browser refusal, session contention and refusal of a previous backend's token and approval over loopback. One case imports through a relay that closes both directions together, as WSL's Windows relay does. Run `node tests/desktop-readiness.cjs` for the main process's readiness frame validation. Quit checks cover simultaneous refreshes, download refusal, timeout and idle retry.

With the verified Electron version from `desktop/electron-release.json`, run `electron --ozone-platform=headless tests/desktop-window-smoke.cjs` on Linux. The smoke test opens the sandboxed manager and verifies that one scoped backend reply completes while the window is hidden.

The Ubuntu push check builds and installs the actual DEB on a disposable Ubuntu 24.04 runner. It verifies the fixed entry with Chromium sandboxing, private publication and a refused removal while HCM holds the guard. It also verifies that an ordinary reader under a second Ubuntu account blocks package replacement. The Windows push check builds the EXE from the pinned distribution, pairs it with the ordinary Ubuntu owner and exercises the fixed launcher, NTFS publication and private key ACL checks. Both fixtures require disposable runners.

Run `node tests/wsl-registration.cjs` to check complete WSL registration snapshots, owner and identity mismatches and proven absence. The native Windows job also reads the current user's registration store.

Use Ubuntu 24.04, Node, Playwright Chromium and iproute2 with port 1234 free. Run as an ordinary user.

```sh
umask 022
PYTHONPATH=tests:. python3 -m unittest test_server test_application_update test_version_detection test_privilege test_local_launch test_managed_desktop test_managed_generations test_server_assignments
node --check hcm/manager_assignments.js
PYTHONPATH=. python3 tests/browser_manager.py
```

The storage cases check restore wording for live, kept, backups-only and clean destinations. File downloads preserve names such as `Checks.pdf`. Run `PYTHONPATH=tests:. python3 -m unittest test_approval_gates` for the shipped approval scan and examples of forbidden comparisons, terminal reads and permitted inputs.

The main suite covers service update returns, session references and Local approval, cancelled and stale reviews, provider and display recovery, and Windows source settings. File cases hold a Safe upload while opening Cloud Imports and verify navigation after the transfer closes. See [owner validation](../docs/owner-validation.md) for live terminal and ZIP checks.

### Three-tab entry

Short selections use `PYTHONPATH=. python3 tests/browser_manager.py A6` or a group name. Use `foundation` for expiry, target, cancellation, serial deadlines and privileged progress, `managed` for setup, sessions, providers, Windows help, both stores, installation permissions, upgrades and recovery, `storage` for totals, private boundaries, restore and deletion, and `package` for the main page and its shipped assets. The `files` group exercises the explorer at both widths. Set `PYTHONPATH` to the extracted candidate to verify its assets. The short offline archive test checks that the main page loads without the preserved assets and that the launcher can reuse its session.

Run `PYTHONPATH=. python3 tests/browser_manager.py partial_setup installed_failure keep_choices offline_withdrawal` for missing owner guidance, failed inspection on a running installation, retained choices across storage and recovery checks and offline assignment results. The first three use the server's overview with disposable private results. Run `PYTHONPATH=tests:. python3 -m unittest test_guided_setup test_managed_generations test_privilege test_server_assignments` for state-only footprints, simulated Docker conflicts, terminal outcomes and assignment readback.

Run `PYTHONPATH=tests:. python3 -m unittest test_guided_setup test_managed_generations test_privilege` to check recorded Agent transfers, portable creation and restore, surviving snapshots, and safe terminal and Activity outcomes. These short tests distinguish missing images and failed Docker checks from damaged ZIPs, exercise both ZIP verification passes, and check private recovery prompts and filtered refusal reasons. The offline PortableSwitchTest checks that restore review waits for the status reader and still refuses unrelated containers. The installed restore jobs start without preloading the historical image. The source fixture removes only its own temporary image before the destination exercise.

For short first-install checks run `PYTHONPATH=. python3 tests/browser_manager.py first_install setup_guards setup_successor restore_reuse A10 A11`. The setup and restore checks cover verified, missing and unverified local images at both widths. The first uses real workflow routes with simulated host discovery, private terminals and Desktop installation. The others cover refusals and pending reviews. Use `offline_recovery` for interrupted work after stale reads, and `A6 A8` for guidance in Managed Hermes and File System. Confirm password prompts and actual installation separately on disposable hosts.

The isolated loopback fixture in `browser_fixture.py` emulates the desktop bridge for Chromium. It exercises the shipped manager. Keep real picker, trust, save and frame checks in Electron. The fixture passes Check again to `reconcile_interruptions` unless a test supplies its own result. It reports refused saves and lost replies as the desktop main process does. The installed harness copies it to the disposable fixture folder, because the test owner cannot read a runner's private checkout, and answers each sudo prompt in its real xterm. Discard the native launch fixtures' installations and never promote their output.

The browser job runs `browser_manager.py` with `PYTHONPATH` pointing at the extracted candidate. The main-page fixtures intercept private effects. The installed tests cover interrupted setup, retained data and real store transfers. Use the same Chromium prerequisites above. See [owner validation](../docs/owner-validation.md#three-tab-candidate) for real operator checks.

## Docker storage for the pinned Hermes image

Use a local, disposable Docker engine. Before a manual pull run `PYTHONPATH=. python3 tests/image_storage.py`.
The worker, installed Ubuntu and WSL2 harnesses and the corresponding vendor jobs check the Docker filesystem
before staging the image. Use overlay2 or overlayfs. Reserve at least 9 GiB free for a cold pull or 3 GiB
with the pin cached, plus space for other packages and fixtures. These are test budgets. VFS copies every parent
layer and the writable container tree, and exhausted a 32 GB volume on this pin. The guard refuses VFS before
pulling. It leaves the existing Docker daemon, other images and volumes alone.

For local diagnosis on VFS, install the verified `crane` CLI from google/go-containerregistry (tested with v0.20.6).
Run `PYTHONPATH=. python3 tests/local_vfs_policy.py` with at least 20 GiB free and 6 GiB available for temporary
files. This exports the reviewed Agent manifest once and imports a single disposable filesystem for isolated
Python probes. The helper removes its own image after the check. The merged image has a different image ID.
Only the original digest qualifies for the installed tests and CI. Do not use the merged copy to install HCM.

## CI actions

[App and managed service](../.github/workflows/app.yml) runs six independent short checks on devel pushes and pull requests targeting devel or main. These are `selection`, `offline`, `syntax`, `owner-checkers` (Ubuntu and Windows), `model-logic` and `windows-helper`. Diagnostic branches are excluded. A failed short check blocks the entire [selected graph](../.github/workflows/selected.yml).

Only the final trailer block of the pushed devel tip can select long jobs. Use one comma-separated list without spaces, for example `HCM-Long: browser,installed-ubuntu:recovery`. Use the exact job names below. Append a single part to each installed ID and a version to each sudo-policy ID, such as `sudo-policy:24.04`. A new push supersedes the prior candidate's long work even without a request. Check the event SHA, current devel head, selected parts and actual steps before accepting a result.

Real inference jobs require separate, explicit owner authorisation for each named job and a separate `HCM-Providers` trailer. Never combine the selectors. Missing exercises fail before acquisition. Use disposable CI hosts for installed tests. Routine and selected engineering jobs use synthetic model endpoints. Independent Hermes Desktop tests use the official stable feed.

## App and managed service

Run `PYTHONPATH=tests:. python3 -m unittest test_server_assignments test_privilege test_cloud_boundary test_discovery test_model_channel test_recovery_parts` for repeated recovery, interrupted Docker checks, unconfirmed Windows settings, assignments, connection closure, parallel and serial checks and installed test controls. Compare late gaps with worker changes during Stop, both move directions through Neither and directly, recovery, fixed terminal outcomes and redaction. The installed review driver checks the exact expected refusal and never prints private terminal output. `tests/windows-offline.ps1` checks intact and incomplete trees, independent servers with and without their launcher, and mixed products in both directions.

Run `PYTHONPATH=. python3 tests/browser_manager.py phase3b phase3d` for assignment review, cancellation, invalidation, worker history, connection status and Activity. The installed model-routing part also launches two synthetic Ubuntu listeners with the same model ID, checks real picker and chat delivery, then withdraws each listener. The synthetic lms command tests account and port binding. Vendor behavior is checked separately.

Platform procedures live in [local composite actions](../.github/actions/). The workflows own the gates, matrices, boot and step timeouts, and artifacts.

Run `PYTHONPATH=tests:. python3 -m unittest test_managed_folders.FolderTests.test_stale_approvals_and_reassignment` for the short offline check of delayed folder refusals and stale approvals.

The Ubuntu owner checker exercises rejected approval on its pinned historical fixture. The current offline server tests require both retired workspace routes to return 410. Run the backup cases with and without a per-user runtime directory to exercise both GnuPG socket locations.

The offline suite includes `PYTHONPATH=tests:. python3 -m unittest test_saved_removal test_retired_calls`. The removal fixture preserves a synthetic pre-retirement approval. The removable guard in test_retired_calls.py covers exercised lookups in its own process. An unexpected hit fails with `HCM_RETIRED_CALL` and the symbol. Keep normal package checks unguarded.

### Foundation

Only the six short checks above run by default. Installer, privilege and integration jobs require selection.

| Job | Coverage and command | Host |
| --- | --- | --- |
| `offline` | `python3 -m unittest discover -s tests -v` — HTTP, Desktop receipt and publication checks, Docker discovery, package dependency changes, persistence, security boundaries, model and filesystem fixtures | Ubuntu |
| `syntax` | `node --check hcm/manager_assignments.js`, `node --check hcm/manager.js` and `sh -n` on the launcher and each `tests/*.sh` | Ubuntu |
| `sudo-policy` | `./tests/sudo-policies-ubuntu.sh 24.04` and `./tests/sudo-policies-ubuntu.sh 26.04` — sudo and sudo-rs tickets, prompts and policies | Disposable Docker containers |
| `ubuntu-popup` | `./tests/run-ubuntu-popup.sh` — actual xterm password prompt and Docker package install | Disposable Docker container, Xvfb |
| `owner-checkers` | `python tests/owner-checkers-ci.py` — validate checker reports against **historical pinned source**, not current app acceptance. No integration test depends on it | Ubuntu and Windows Server, full Git history |

### Integration (long)

| Job | Coverage and command | Host |
| --- | --- | --- |
| `browser` | `PYTHONPATH=. python tests/browser_manager.py` exercises the main page, transfers, approvals, recovery and retry at both widths. | Chromium and Playwright with a free loopback port 1234 |
| `worker` | `./tests/qualify-vendor-installer.sh` traces ordinary requests for sudo. `./tests/run-contained-kanban.sh` verifies dispatch and handoff in the managed containers. | Ubuntu, Docker and the reviewed Agent image |
| `installed-ubuntu` | `tests/run-installed-browser.sh --disposable <part>` for each part below, each on its own host | Fresh Ubuntu, rootful Docker, systemd and Xephyr |
| `installed-wsl` | The same parts under WSLg. `files` adds `--after-reboot`; `windows-relay` adds `tests/wsl_windows_foundation.py`: before installation, which servers are recognised at Windows' own addresses and what Cloud then reaches, opening the helper from Ubuntu, and the transfer pattern through WSL NAT. Then the paired helper with the installed service | Windows Server with real Ubuntu WSL2 |

After the audit, use `installed-ubuntu:desktop-shell` or `installed-wsl:desktop-shell` for the native installation and maintenance paths. The native Ubuntu shell part runs on both Ubuntu 24.04 and 26.04. Use `desktop-terminal` for graphical xterm and disposable sudo. The `desktop-continuity` part compares the installed gateway, service and backend across two 185-second hide and reactivation intervals on each host. The first interval leaves independent Desktop closed. The second launches the verified official Cloud Desktop from its menu and checks that the same client stays connected. Use the existing installed role, storage and recovery parts for real protected effects.

After native Ubuntu package removal, `desktop-shell` launches each role from its retained menu entry and checks that reinstall refuses while that Desktop remains connected. The Local gateway uses the installed service's reviewed synthetic Ollama assignment.

For the native reboot check, use a fresh disposable Ubuntu 24.04 or 26.04 guest with working `sudo` and the same checkout and ordinary account on both boots. Run `HCM_DISPOSABLE_NATIVE_UBUNTU=1 bash tests/ubuntu-desktop-launch.bash desktop-shell --prepare-reboot`. After it succeeds, reboot that guest, then run `HCM_DISPOSABLE_NATIVE_UBUNTU=1 bash tests/ubuntu-desktop-reboot.bash --after-reboot`. The continuation requires a new kernel boot, verifies the retained candidate, menus and artwork, reviews and cancels keep-data removal through the matching extracted command, and launches both retained roles. The ordinary hosted `desktop-shell` job covers the immediate after-removal check.

For confirmed extracted-command recovery, use a disposable owner with standard password-required sudo and a current `sudo -v` ticket before each stage. After the native reboot check succeeds, run `HCM_DISPOSABLE_NATIVE_UBUNTU=1 bash tests/ubuntu-desktop-reboot.bash --interrupt-removal`. Reboot the same guest again and run `HCM_DISPOSABLE_NATIVE_UBUNTU=1 bash tests/ubuntu-desktop-reboot.bash --after-recovery-reboot`. The script reads the disposable password from the terminal and uses it for the actual recovery xterms. It cancels an initial re-review, resumes through the extracted command on a fresh review, and verifies the completed rerun, preserved volume identities and seeded bytes, and retired menu entries.

Windows `desktop-shell` also uninstalls while the selected Ubuntu registration is still present. It checks the retained files before and after a verified WSL reboot and uses the independent command to review and cancel keep-data removal. After reboot it opens each role from its retained menu in a disposable X11 display, checks that the Desktop connects and excludes maintenance through the WSL package guard, then verifies that the guard becomes available after each exit. The Windows install retries against the same registration when both roles have closed.

The same fixture interrupts a real keep-data uninstall after protected service deletion and reboots again. The retained command opens an authenticated terminal to inspect the pending record, cancel a re-review, resume on a fresh review and confirm a completed rerun. The fixture checks the five volume identities and seeded bytes in both homes, Library and Safe across recovery.

The Windows shell part starts the packaged backend independently after the manager exits and holds its private pipes open. The installer must refuse replacement at the WSL guard, preserve both installed manifests and succeed once the backend's input pipe closes.

Both native shell parts publish a 257 MiB fixture through the installed output helper and check the saved length and SHA-256. The `restore-reinstall` part exercises the portable ZIP export and reimport.

### Installed parts (long)

For manual compatibility, `tests/run-installed-browser.sh --disposable failure-recovery` runs restore-reinstall then deletion-recovery on one fresh host. CI schedules only the independent parts. Compare complete job elapsed times within each platform, including setup. Use group timers to investigate imbalance and count retries separately.

Linux Desktop staging and installation on Ubuntu and WSL2 use the same Nous Research stable feed, not GitHub release metadata or credentials. The installer fetches the feed again before installing and rejects a changed release. Offline tests cover both architectures, request destinations, invalid metadata and changes after review. Windows Desktop uses its separate release receipt.

Selecting `installed-wsl:files` runs the file and distribution restart checks alongside `windows-startup` on separate machines. The Linux and native Windows responders need the same loopback ports. Both jobs must pass. To retry just the paired sign-in exercise use `HCM-Long: installed-wsl:windows-startup`.

Selecting `installed-ubuntu:recovery` or `installed-wsl:recovery` schedules **writer-recovery**, **cloud-recovery**, **model-routing**, **server-moves**, **cloud-routing** and **assignment-recovery** in parallel on that platform. WSL also schedules **windows-relay** and **windows-servers**. All selected parts must pass for full recovery. For a focused fix use the exact part, for example `HCM-Long: installed-wsl:model-routing`. A partial run cannot satisfy a phase gate. Do not combine an aggregate and one of its parts on the same platform. Manual `tests/run-installed-browser.sh --disposable recovery` still runs the Linux cases in sequence.

Selecting `upgrade-maintenance` on either host schedules `service-maintenance` and `lifecycle-switch` in parallel. Both must pass. Listing either part alongside the aggregate schedules it once. Retry a failed part independently. Manual `tests/run-installed-browser.sh --disposable upgrade-maintenance` still runs service maintenance and the original switch checks together.

Each installed part gets a fresh host. Files checks the restricted Docker setup disclosure and intercepts the first workflow apply before launch. Files and deletion recovery use Xvfb on headless Ubuntu. Only service maintenance installs the pinned older service. The timed groups within a job depend on earlier state. Retry the whole failed job on a fresh host, never an individual group, including model checks, refusals and failed backups.

Select each lifecycle part independently, for example `HCM-Long: installed-ubuntu:lifecycle-fresh,installed-wsl:lifecycle-switch`. Use `installed-ubuntu:desktop` and `installed-wsl:desktop` for the companion Desktop check. The two lifecycle parts run with system Python and skip browser installation. They require disposable hosts with systemd, nftables, network namespaces and cold Docker stores. They leave synthetic images, an unrelated workload and a private test peer on the throwaway runner. Discard the host after the job. Never run these on a working Docker installation.

At each transition the test inspects the installed containers, checks image references, requests, events and a running unrelated workload, and tests connectivity to local listeners. With the supervisor stopped and its firewall retained, short-lived clients inherit the stopped roles’ mounts, image, user and network. The real copier publishes a unique marker. During interrupted changes probes leave storage untouched. After removal the test requires the managed containers and bridge to be absent.

Agent switch qualification uses the classic Docker image store on disposable native Ubuntu and the containerd image store on disposable WSL2. The older official starting point comes from a verified historical release tag and registry manifest. The fixture installs that release before exercising current review and dispatch with one cold upgrade pull. Interruption checks cover the protected owner and boundary writes and the durable commit. The upgrade exercise purges retained data and checks that fresh reinstall keeps the upgraded Agent without another pull. Restore-reinstall checks official Agent selection and interrupted preparation on a clean destination. Record an unavailable receipt or storage backend as an open qualification check.

| Part | Coverage |
| --- | --- |
| `files` | Interrupted setup, packaged File System, restart, interrupted policy, service drift, managed removal and reinstall |
| `lifecycle-fresh` | Cold official install, repair, warm reinstall, stale review, damaged encrypted portable backup and older restore |
| `lifecycle-switch` | Official Agent installation, vendor refusals, interruption and recovery across two official versions, newer work after rollback, portable restore and post-purge reinstall |
| `service-maintenance` | Same-format service upgrade, interrupted activation, rollback, temporary archive cleanup, retained uninstall and reinstall, and profile preservation |
| `restore-reinstall` | Restore from an independent portable ZIP before installing, start Cloud without a settings file after reusing retained data, recover interruptions, reinstall, exercise schedule controls and verify both stopped roles and assignments after deleting the second ZIP |
| `deletion-recovery` | Fresh install through the main page, empty backup inventory, backups-only reinstall and bulk deletion, then current install with synthetic profiles, documents in both stores and a prior backup; incomplete removal, failed backup, interrupted uninstall, reinstall, archive restoration and update recovery |
| `desktop` | Official Linux AppImage, same-version repair and warm reinstall, stale package cleanup refusal, private session state, Kanban, gateway switching, one-way publication and provider drift |
| `writer-recovery` | Ubuntu LM Studio approval and drift, Local writer pauses, owner inspection, detection and interrupted file transfer |
| `cloud-recovery` | Paused Cloud writer, provider terminal, network isolation and an approved stream across three renewals, verified crash cleanup and incident recovery after losing boundary verification during a listener warning |
| `model-routing` | Native server grants, default and named profiles, equal model names, session cleanup and withdrawal |
| `assignment-recovery` | Interrupt the installed assignment terminal after intent, drain, withdrawal, grant and service restart. Verify closed recovery and refusal of an obsolete review. Short offline tests cover worker publication during Stop, cancellation during private input, recovery guidance, and service start failure after publication. They also cover oversized merged journals, conflicting accounts and expired or failed Windows Ollama confirmations. The phase3d browser group checks recovery, server status and the downloaded report. |
| `cloud-routing` | IPv4 and IPv6 wildcards, a filtered bridge competitor, repair, status and Stop during a stalled Ubuntu listener read and a continuing approved stream. Same-name models on two assigned Cloud servers, default and named profile delivery through the pinned CLI, model changes and withdrawal with saved settings. Lose one server, restart it, confirm the sibling stays active and relaunch to recover both. |
| `server-moves` | Staged Ollama restart, Local and Cloud delivery, worker tracking, refusal while a child outlives the original Linux server, transfer after exit, paused writer recovery with retained assignments, alias refusal, single-server and idle-router llama.cpp assignments, authentication and offline withdrawal. Compiles a loopback-only C responder as the disposable owner so HCM can check the actual Linux executable, command and sockets. No inference software or weights are used. |
| `windows-startup` (WSL only) | Fresh installed service, paired ordinary Windows profile, Ollama template and two llama.cpp shortcuts, confirmation and offline reversal |
| `windows-servers` (WSL only) | Native Windows fixtures for Ollama, llama.cpp and Studio. Check an Ollama child outliving its parent, refusal then successful move, running and stopped pairing, a surviving Studio process, a replacement listener on the private WSL adapter and withdrawal after verified exit. The paired helper must observe new processes and actual launch options. Repeat `server-moves` and combine withdrawal and approval during use with an untouched sibling. For one, two and three servers, require delivery across three distinct passes, status under ten seconds, Stop under thirty seconds and complete final coverage. Compare each observation from scheduling to the shared four-second deadline. Short `test_windows_helper` and `test_cloud_boundary` cases distinguish unfinished comparisons from survivors and verified exits, including mixed batches, retry and the sanitised installed summary. Keep the stalled connection control in `windows-relay`. |
| `windows-relay` (WSL only) | Require the same running Cloud instance before and after the private server denial, a live receiver and no delivered marker. Short controls cover restarts, probe failures and sanitised diagnostics (`PYTHONPATH=tests:. python3 -m unittest test_paired_denial`). Windows foundation before installation, two real Ubuntu fixture approvals and withdrawal, then paired helper delivery, restart, Windows approval and Cloud with the helper connected, stalled, reconnected and closed. Verify renewal and Stop during the stall with Windows Ollama assigned to Cloud and Studio to Local. Check Windows boot identity across the WSL restart. Finally the disposable hosted runner reboots with `networkingMode=none`, verifies both refusals, withdraws the Windows approval and runs Local with an Ubuntu server |

Both installed desktop parts check failure first during switch, restart and launch, then a real listener, inspection failure and repair. The continuing approved stream during stalled Ubuntu inspection runs once in `cloud-routing`. The paired Windows stall remains in `windows-relay`. Check the packaged manager on refresh and reopen and keep diagnostics clean. The disposable harness temporarily masks only the installed service’s view of its TCP table or nft executable in its private mount namespace. It leaves kernel protection in place.

## Models and vendor software

### Foundation

| Job | Coverage and command | Host |
| --- | --- | --- |
| `model-logic` (short) | `python3 -m unittest` on the model, vendor and Desktop modules named in the workflow. `offline` also runs them | Ubuntu |
| `windows-helper` (short) | `./tests/windows-offline.ps1` and `python tests/windows_model_route.py` — helper, native process checks and the paired connection | Windows Server, Windows PowerShell 5.1 |
| `ubuntu-installers` (long) | `sh tests/installed-progress.sh` — interrupt and retry the Desktop download | Disposable Ubuntu |
| `wsl-installers` (long) | The same installer test in WSL2 | Windows Server with real Ubuntu WSL2, clean disk |

### Integration (long)

| Job | Coverage and command | Host |
| --- | --- | --- |
| `desktop` | `.github/actions/ubuntu-desktop` checks the pinned entry points, Cloud routing, the Linux stable package and the gateway HTTP listener | Ubuntu 24.04, Docker |
| `linux-studio`, `windows-studio-wsl` | LM Studio with the official AppImage or signed Windows installer | Ubuntu or Windows with WSL2 |
| `linux-ollama`, `windows-ollama-wsl` | Ollama CPU release | Ubuntu or Windows with WSL2 |
| `linux-llama-cpp`, `windows-llama-cpp-wsl` | llama.cpp CPU release | Ubuntu or Windows with WSL2 |

`test_selection` and `test_provider_model` use offline release metadata, synthetic model files and disposable command boundaries. Both Studio drivers check the live API with authentication off and on. Each requires explicit `other` from the production classifier on loopback. A silent listener fails. Run `PYTHONPATH=tests:. python3 -m unittest test_selection test_cloud_boundary test_server_assignments test_windows_helper test_managed_guard` for short offline controls covering selection, synthetic refusal, Windows settlement, advisory failures and independent enforcement. Run `PYTHONPATH=. python3 tests/browser_manager.py phase3b private_servers windows_helper phase3c phase3d` for focused browser checks. Real providers require a separate requested provider job. The Ollama and llama.cpp drivers use a fresh installed owner and restart the vendor outside HCM before a grant or move. The CPU model must match its published revision, size and SHA-256. These scripts are for disposable hosted runners only. Each opt-in job checks that its exercise exists before provisioning. Studio checks the current startup labels and idle loading. The native drivers check startup reversal before exercising role changes. Windows Ollama uses the verified setup release for its installed shortcut template. No ordinary job runs those acquisitions.

The installed files jobs run `installed_startup.py` with synthetic listeners, actual user manager restarts and service link read-back. WSL also runs `windows_startup.py` using a disposable console, the paired helper and synthetic binaries. It checks preset refusal, the single-model memory warning and startup entries in the test account, then withdraws them after listener exit. Only the WSL job verifies the distribution boot event. The upgrade checks reject user unit overrides. Run `tests/browser_manager.py phase3c` to exercise one-click startup changes and keyboard return in the main layout.

## Retired macOS feasibility experiment

The hosted workflow and its Ubuntu prerequisite are retired. The historical scripts remain for reference.
Run `python3 tests/macos_feasibility_checks.py` for the simulated checks only. The experiment requires
a disposable hosted Mac and does not qualify HCM.

## Cloud boundary

These checks use synthetic traffic and the installed app's own `hcm/cloud_boundary.py`. A refusal counts only when an unprotected container gets through.

| Check | Class | Command and host |
| --- | --- | --- |
| `cloud_boundary_proof.py` | Short | `sudo HCM_DISPOSABLE=1 python3 tests/cloud_boundary_proof.py` on a disposable Linux host with Docker. It covers private addresses, approved servers and their expiry, setup containers, recognising Ollama and llama.cpp, ports reserved for Local, and delivery to one approved Windows address, with network namespaces standing in for Windows and the LAN and `product_fixture.py` for the servers. It flushes the firewall, so restart Docker afterwards. Set `HCM_PROOF_IMAGE` to use the pinned Hermes image |
| `cloud_boundary_service.py` | Short | `sudo HCM_DISPOSABLE=1 python3 tests/cloud_boundary_service.py` on a disposable host with systemd 254 or later. It proves that systemd keeps the table across stop, crash, reload and an interrupted restart, with the product's unit settings |
| `wsl-cloud-boundary.sh` | Manual | `bash tests/wsl-cloud-boundary.sh` as an ordinary user in Ubuntu on Windows 11 with WSL2, in NAT or mirrored mode, and LM Studio's server running in Windows. It stops before testing if its receiver cannot start or nothing in Windows listens on port 1234. It removes its temporary Docker objects and firewall table, and saves `report/wsl-cloud-boundary.txt` with network addresses relabelled |

## Cloud network trial

A long manual test of the planned Cloud network protection. It uses its own copy of the rules and a stand-in for the protected service, so it does not test the installed app. Run it on Windows 11 with WSL2 in mirrored mode. Keep both files in one folder and use an administrator PowerShell:

```powershell
powershell -ExecutionPolicy Bypass -File .\wsl-f1-trial.ps1
```

This trial predates NAT-only support and belongs to a separate objective. HCM itself no longer supports mirrored mode.

`wsl-f1-trial.ps1` creates a separate Ubuntu named `HCM-F1-Trial`, runs `f1_trial.py` in it and saves a JSON result. It refuses to start while another WSL distribution is running, because they share one network. It downloads the approved Hermes image, but never starts Hermes or uses a home or sign-in.

| Option | Effect |
| --- | --- |
| `-Quick` | Uses a small local image instead of the Hermes image |
| `-VpnService HOST:PORT` | Asks you to connect your VPN, then checks that Cloud cannot reach that service. Use only a VPN and service you may test |
| `-Remove` | Deletes the trial Ubuntu |

Each check needs an unprotected control to arrive before a refusal counts. `PASS` held, `FAIL` did not hold, `LIMIT` is an accepted limit, and `INVALID` or `NOT RUN` proves nothing. The accepted limits are:

- Public addresses that a full-tunnel VPN leaves outside itself can stay reachable until the next check, about five seconds.
- A service on a public address behind your own router looks like a public website. This computer cannot tell them apart, so the trial does not test it.

## Additional manual probes

These do not run on an ordinary push. Use only authorized disposable environments. Physical Windows 11, interactive owner checks and real credentials remain separate; see [owner validation](../docs/owner-validation.md).

The optional `tests/contained_routes.py` probe runs inside a disposable Hermes container as UID 10000. It expects a disconnected network namespace, managed settings with dispatch disabled, a selected server and model on the assigned loopback port, and an authenticated gateway on 8675. Pass the IPv4 address of the independent fixture receiver listening on 8080. Check the receiver from a connected control before and after the probe. Keep test credentials and model files outside this repository.

A live Linux vendor test is also available as `PYTHONPATH=. python3 tests/vendor_inference_live.py --help`. Configure the vendor to require authentication and listen on IPv4 loopback, then load a single model. Use a dedicated API token. Linux LM Studio process review takes the SHA-256 of its running executable. The Windows helper's connection is tested by `tests/windows_model_route.py`, which runs the real helper on Windows and the same helper code with replaced process lookups on Linux. Use `--powershell` for a specific PowerShell executable.

The native Desktop chat check uses the actual upstream Hermes Light renderer with a separately authenticated, contained gateway and a synthetic inference receiver. For a disposable native client launched with Chromium debugging on loopback, run `node tests/native_desktop_chat.cjs http://127.0.0.1:9223 http://127.0.0.1:9120`. Set `HCM_DESKTOP_PLAYWRIGHT` to a Playwright module path if it lives in the upstream checkout. The disposable dev renderer must have an exact origin explicitly allowed by its fixture gateway. Keep Chromium debugging off in an ordinary client. The installed-service test also launches a deterministic client through HCM's ordinary Linux Desktop launcher and its isolated network. It exercises dashboard authentication and WebSocket upgrade through the selected contained runtime. Install bubblewrap, Xvfb and xauth for this check. On the disposable Ubuntu GitHub runner, CI loads `tests/apparmor/bwrap` for the system Bubblewrap binary so it can bring up loopback inside its private network namespace.


Docker decision checks cover clean absence, interrupted or uncertain discovery, the copy-only residual configuration case, engine-wide counts, retired removal requests and isolated non-Docker package transactions. The Ubuntu popup expects the guarded install command and still exercises real authentication and installation.

## Managed workflows

Run the short Python fixtures through the offline suite. Run the compatibility check against the
pre-change package with `PYTHONPATH=/path/to/previous/package python3 -B tests/retention_compatibility.py`.
Use an ordinary owner. The check compares files before and after each rejected legacy write.

For interactive checks on a disposable installation, run `python3 tests/workflow_client.py` and
enter the private session URL at the hidden prompt. The test client stays outside the package.
For an individual operation use `WorkflowClient` from that module with the same hidden input.
Its `managed(operation, approve, **fields)` calls the authenticated plan, apply and result routes.
The callback must show the exact plan and obtain the owner's consent. Never put a session URL,
key, terminal response, server file path or login material in scripts, arguments or logs.

| Operation | Review and expected outcome |
| --- | --- |
| `workflow("setup", approve)` or `workflow("upgrade", approve)` | Review missing prerequisites, verified components and interruptions. After HCM replacement use the new session and read `workflow/result`. Cancel or approve with the new code only. |
| `inspect-recovery`, `inspect-storage` | Compare protected state, locations and totals. Unknown or incomplete items require inspection. |
| `remove-managed`, `reinstall` | Supply the current reference and explicit `removalMode="keep"` or `choice="reuse"`. For backups-only use fresh or a verified legacy ZIP ID. |
| `portable-create`, `portable-export` | Create the encrypted backup from the storage page. Export a verified backup by ID to a new owner file. The export includes the full ZIP. Compare the copy with the protected ZIP in the disposable fixture. |
| `portable-create-export` | Review the roles and worker count before starting. Use the reviewed storage reference for the installed or retained data. Enter the password once and choose a private destination before work stops. If a destination fails preflight, choose another path in the same terminal or cancel while work stays running. Compare the exported bytes and the protected ZIP. |
| `portable-inspect`, `portable-restore`, `portable-recover` | Choose a managed backup ID or select the external file in the private terminal. Verify both roles stay stopped, schedules are paused, hooks and plugins stay inactive, skills and scripts are restored and old sign-in fails. |
| `delete-backup`, `delete-backups`, `delete-retained`, `delete-all` | Get the scope's reference from `inspect-storage` and pass it with `--reference`. Supply a backup ID only for one item. Compare all survivors after deletion. |
| `cloud-select-default` | Use the Cloud provider reference and exact profile. Check the staged switch only between registered custom choices. Use Hermes Desktop to add providers B and C, select each and return to A. |
| `assign-servers` | Use the current server review and only changed assignments. Pair Windows privately. Verify LM Studio is Local only, Ollama and llama.cpp moves require a restart, and withdrawal works offline. |

The long installed files, restore-reinstall and deletion-recovery jobs exercise keep and reuse, portable restore,
legacy survivor recovery and deletion with disposable data. Deletion-recovery starts with setup through the main page.
Restore-reinstall creates a backup through Storage & Backups and verifies that Docker writes during
restore interruptions are named and preserved. It also checks the private
controls export, grouped exclusions, combined backup and restore, interruption before and after staging, the first approved
launch of each gateway and the scheduler's positive control. Recovery holds an authenticated
download open during Stop and probes unverified loopback claims from another account. Desktop
uses the official app and a confined client for authenticated provider requests. The provider
buttons and live credentials still need owner checks. Upgrade-maintenance runs
`installed_self_update.py` against two complete packages and intercepts release transport outside
the application. The Ubuntu and WSL2 jobs require real systemd and Docker. The isolated vendor
Desktop probes use synthetic data without live provider credentials. Follow the owner checks for
fresh sign-in and native engine evidence.

### Advanced controls

Run `PYTHONPATH=. python3 tests/browser_manager.py phase3d` for the short disposable Chromium checks of dispatch, verified folder text, clipboard handling, navigation and diagnostics. No protected write or vendor is required. The managed group includes it. Run `PYTHONPATH=tests:. python3 -m unittest test_managed_folders.FolderEvidenceTests test_discovery test_managed_guard.MaintenanceTest.test_policy_edit_bound_to_exact_environment_and_profile_generation` for descriptor, record and policy fixtures.

On devel the long `installed-wsl:files` selection includes separate native sign-in and WSL reboot jobs. The former uses a disposable standard Windows account and private pipes to the runner’s registered distribution. The files jobs check installed protected guidance. Restore and reinstall exercise real policy edits and stale references. Deletion recovery checks archived dispatch against the restored roles. Desktop checks the effective worker path. Use only disposable hosts with the permissions described above. A skipped part, unconfirmed outcome or failed verification leaves the corresponding gate open.

### Guided workflows

Run `PYTHONPATH=tests:. python3 -m unittest test_guided_setup test_server` for disposable setup interruptions, resource comparisons and review lifetime. Docker and privileged writes are simulated. Run `PYTHONPATH=. python3 tests/browser_manager.py foundation managed storage files package` for the default interface. The installed Ubuntu files job interrupts the packaged installer during image pull and Cloud creation and checks the original owner, five volumes and a Safe marker. Run that job only on the disposable CI fixture.

The disposable continuity setup runs `native-tools-repair.py` under the installed package guard on both hosts. It uses a temporary owner directory, verifies both role locks, retries adoption in one backend, damages only the temporary copy and submits the reviewed repair over pinned TLS. It checks version refusal, Cloud contention, preserved files, launch entries and installed service evidence. The Windows desktop-shell fixture also exercises an interrupted applied transaction, an undeployed shortcut, a busy destination, cancellation, Add distribution and switching in both directions. Keep the exported clean Ubuntu fixture available until the second import.

Both installed desktop groups also run a separate sandboxed Electron entry with the installed picker, pinned session and output writers. The test controls the dialog choice and substitutes a byte producer for the protected backup operation. The shell group loses the publication acknowledgement for 257 MiB. Continuity acknowledges 1 MiB. Both reconnect to the original receipt directory and test replaced and occupied destinations. Run the protected restore and backup groups separately for real archive contents and effects.

On disposable hosts only, desktop-shell also damages the active tools with a fixture file and tests reviewed repair and each live role. Each role starts and connects while the other role's lock is held. The WSL selection includes a separate desktop-upgrade runner for the in-place LTS upgrade. The WSL role checks in desktop-shell use a private mount namespace for Xvfb so the installed launcher can bind a real filesystem socket. Desktop-continuity opens the role through WSLg. The removal fixture blocks Desktop cleanup once, then reviews and resumes from the retained checkpoint. The desktop-terminal group runs actual apt authentication and a controlled failing target per terminal contract. The cancellation matrix covers the individual verbs without authorizing them. Keep the installed operation groups for actual protected effects.

Before candidate checksums, candidate-inventory.ps1 reads the embedded Windows backend archives. candidate-inventory.py compares both archives and both DEBs with the inventory and verifier rebuilt from the candidate head. The Windows desktop-shell and desktop-upgrade groups build their first installer from a disposable checkout with a different `VERSION`, so that replacement and reinstallation use two distinct builds. They also interrupt a removal before and after the program folder moves.
