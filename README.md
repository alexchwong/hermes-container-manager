# Hermes Container Manager (HCM)

HCM runs Cloud Hermes and Local Hermes in separate containers and lets Local Hermes read a copy of the Cloud Library.

This development build prepares the protected runtimes and the owner file explorer. Managed Hermes starts one selected gateway at a time. The [qualification matrix](docs/owner-validation.md#isolated-cloud-and-local-hermes-v3) describes the required platform checks.

## Contents

- [Before you start](#before-you-start)
- [Launch the app](#launch-the-app)
- [Use the app](#use-the-app)
- [Windows 11 and WSL2](#windows-11-and-wsl2)
- [Troubleshooting](#troubleshooting)
- [Development](#development)

## Before you start

| Requirement | Details |
| --- | --- |
| Linux | Ubuntu 24.04 or later |
| Windows | Windows 11 22H2 or later with Ubuntu 24.04 or later in WSL2 and WSLg |
| Python | Python 3.12 or later |
| Privileged changes | An xterm popup and a supported, password-required sudo policy |

Run the app as your regular Linux user. For terminal authentication and reading YAML profiles, install the Ubuntu packages with `sudo apt-get install xterm python3-yaml`. HCM offers to install `nftables` if it is missing.

On a minimal WSL2 installation, install the ALSA runtime required by the official Hermes Desktop AppImage with `sudo apt-get install libasound2t64` inside the selected Ubuntu distribution. The native Ubuntu DEB already declares it.

## Launch the app

On Ubuntu, verify the release checksum and install the matching architecture DEB. On Windows, verify the matching EXE, run it as the ordinary Windows user and choose the Ubuntu WSL2 distribution to manage. The installer deploys the corresponding Linux backend to that distribution. To manage another distribution, rerun the matching installer and choose **Add distribution**. Switching checks the installed pair before ending the current session. Close both Desktop roles and any other HCM session in the destination before switching. Use the verified external EXE for repair and Windows Installed apps for removal.

Open **Hermes Container Manager** from the application menu or Start menu. Closing the window hides HCM while its private session stays available. Open the same menu entry to bring the existing window back. The background session continues to use memory and preserves active work. Use **Quit** from the application menu when you are finished.

Before repairing, upgrading or uninstalling HCM, close both Hermes Desktop roles and use **Quit** in HCM. A hidden HCM window still holds the installation open. Windows may stop the old Ubuntu distribution when you Quit or switch, interrupting gateways and other processes in that distro. Save your work and review the downtime prompt.

If Quit or Switch reports unfinished work, close both Desktop roles and cancel any open review. Inspect **Activity**, your backup destination and any recovery notices, then choose **Check again** in System status. If HCM cannot verify that earlier work stopped, save your work before restarting Ubuntu and checking again. An interrupted result leaves the outcome unknown. Review affected files before a fresh attempt.

The independent launchers verify their files offline against the inventory in the installed package. If initial setup was busy, close both roles and retry launch. For damaged files, use **Review tools repair** in System status with the same verified release. A repair preserves the previous directory. If verification still fails, use the matching verified native package or the extracted removal command below.

## Use the app

HCM opens on **Managed Hermes**. It refreshes status after actions and when you return. System status shows the installed HCM version and official release information. It also checks the Nous stable feed at `hermes-assets.nousresearch.com` for the Linux Desktop used on Ubuntu and WSLg. Use **Check again** if a site is unavailable. **Compare Agent** checks the upstream release on request and leaves the container pin unchanged.

### Managed Hermes

1. For a first installation, review the setup panel before choosing **Install Managed Hermes**. HCM opens a separate Ubuntu xterm for administrator work, including in the selected WSLg distribution. Bring HCM to the foreground if it asks for attention and use the Ubuntu terminal for your Ubuntu password. HCM pauses for existing data, interrupted setup and unexpected steps. Use **Recovery options → Review recovery** from the original Ubuntu account before resuming an interrupted install. Close the prompt to cancel if no work has started and review the current state before trying again.
2. Start Cloud or Local. You can open an eligible Cloud Desktop before choosing a provider. Chat needs a provider. Use **Providers** for status, optional sign-in or offline repair. Saved choices cannot prove sign-in. Select models in Desktop. For Local, start LM Studio yourself. Review which sessions and Kanban tasks will stop when you apply server changes. Relaunch manually afterwards.
3. Only one gateway can run. Switching interrupts work. Check the worker count and, when switching to Local, the age of the published Library. Closing Desktop may leave the gateway running. Choose **Reopen Desktop** to reconnect. To stop the running gateway, choose **Stop Cloud Hermes** or **Stop Local Hermes**. Verified storage isolation does not establish LAN or VPN protection.
4. Update HCM with its Ubuntu DEB or Windows EXE. Review a managed service update separately in **Managed Hermes**. Agent and Desktop updates have their own reviews.
5. Open **Advanced** for managed service repair and Desktop maintenance. The Desktop row shows **Upgrade** when a verified newer package is available. **Repair** requires official metadata for the exact installed version. For installation, repair or upgrade, choose the Desktop action to use the official package or **Select AppImage** to supply a local copy. HCM verifies the official size and checksum for either source.
6. **Advanced → Uninstall Managed Hermes** removes the managed runtimes, service and Desktop. Both homes, Library, Safe, assignments and backups stay. On the retained-data screen, choose **Reinstall Hermes**, **Create and export backup** or **Delete retained data**. After reinstalling, check Desktop and renew Local approval. For an interrupted reuse, choose **Review recovery** in **Storage & Backups**, then **Resume reinstallation**. Remove an older managed installation with the HCM version that made it, then set up again.

Use **Read log** for launch failures. In **Configure model servers**, choose **Exit without saving** to discard edits or **Save server assignments** to apply the changes. Check the result and any required restarts before reconnecting.

In File System, **Archive and remove folder** saves a private archive before removal. **Recheck and continue upload** checks the destination again. In Storage & Backups, verify the source before choosing **Replace current data from backup**. **Create empty Hermes environments** creates new homes when offered during reinstall.

### Advanced controls

In **Managed Hermes → Local Hermes → Configure model servers**, open **Provider startup** and choose **Check startup settings**. Check the event and executable before confirming a change. A verified system service starts at Ubuntu boot or WSL distribution start. A user service starts with its user manager. The Windows helper asks for separate confirmation at the ordinary login for sign-in shortcuts. HCM checks the Ollama vendor template or the reviewed llama.cpp single-model or offline router launch. A missing template, changed program, redirected folder, conflicting startup authority or unavailable user manager can prevent a change. Resolve that in the provider or OS, then rescan.

Scheduling does not launch a gateway, start a server now, load a model or grant model access. A scheduled server can run while HCM is closed. Turn startup off before removal if you want to withdraw an owned entry. Revoking access, restoring data or removing HCM does not undo external startup or Ollama account changes. For LM Studio choose **How to enable startup** and make the change in LM Studio. Recheck serving and access after login. If a write was interrupted, inspect the actual OS setting before reviewing again. Preserve any later external edits.

In **Managed Hermes → Advanced → Kanban dispatch**, choose Cloud or Local. Selected profiles can receive automatic tasks. Clear all to turn that environment off. Review active workers first. Approval stops managed sessions and pauses file access and Library publication. Only that environment’s selection changes. Managed removal and portable restore clear both lists. Review each again after installation.

Open **Activity and diagnostics** in the same Advanced section to check current issues and recent changes. A failed connection may leave a write unconfirmed. Check recovery records before trying again. For provider loss, check availability, restart requirements and approval before manually relaunching. For an isolation incident, keep both environments stopped and review exposure first. **Download report** includes filtered outcomes and current findings. Review it before sharing.

### File System and Storage & Backups

Choose **Advanced → Understand agent folders** for the selected store. Check the active profile, copy a verified path or the installed instructions, and adapt an example before pasting it in Hermes Desktop. A profile name is a convention. Agents in one environment can change one another’s documents. Cloud Imports stays in Cloud. The independent Local copy lists published Cloud names and may lag behind. Treat its contents as untrusted references. Use the shared document stores for lasting work. If a folder is missing or pending, refresh after assignment or upload. Start a fresh conversation after guidance changes and verify the result yourself.

Browse Cloud Imports inside an agent folder, read Cloud Library or manage Local Safe. Only the published read-only Library copy is available to Local. Cloud cannot access Safe. Return to **File System** to finish queued work. If a status read fails, HCM keeps pending decisions and marks the status stale. Refresh before continuing transfers. After a lost reply verify the destination before trying again. A retained-folder archive is separate from a portable backup.

Saved backup summaries are readable in **Storage & Backups** without a password. Choose **Check storage** to check contents and estimate managed storage. Manual exports are excluded. **Review recovery** checks protected retained state before cleanup.

**Create backup** saves a protected encrypted ZIP. **Create and export backup** also writes a copy to a new location you select with the native save dialog before approving the operation. On an installed system, review which sessions and Kanban tasks will stop. Enter your Ubuntu password in xterm to proceed.

Choose a new filename in a private folder with sufficient space. Use a supported Linux filesystem on Ubuntu or a private NTFS folder on Windows. If a save is uncertain, check the destination and use **Check storage** before exporting the protected copy again.

**Create backup** saves the protected ZIP. **Export a copy** saves a full encrypted copy to a new path. Backups require Ubuntu's `gnupg` package. Keep a copy of `~/.config/hermes-config-manager/backup-key.json` separately from the ZIPs. Losing the key makes those backups unrecoverable.

Select an external ZIP and review its summary before restoring. If requested, choose the original private backup key in the native file picker. Keep the Linux key owned by you with mode 0600 or give only your Windows account access to the Windows file. A restore replaces both homes and stores together and leaves both gateways stopped. Preserve independent copies first. Review Cloud sign-in, Local approval, publication, paused schedules and inactive controls afterwards. On a clean installation, the review shows the official Agent version HCM will use. Recovery of an interrupted external restore can require the same ZIP.

If Docker cannot run a portable ZIP check, keep the backup. Check Docker and available disk space, then retry the same ZIP. **Activity and diagnostics** shows recovery guidance after a failed repair, reinstall or recovery.

If the recorded Agent image is missing, storage lists portable backups with their contents unchecked. Restore the recorded image in Docker or reinstall the recorded Agent, then check storage again. If the key is missing, HCM can still verify the saved ZIP for deletion and can open it when you supply the original key. **Check storage** lists temporary maintenance copies separately. **Danger zone** includes deletion of retained data, including private folder archives and recognised temporary maintenance copies. External copies survive. There is no automatic undo.

Approve in the page and enter your Ubuntu password when prompted. Permanent deletion or replacement requires a second click. The terminal also accepts information such as credentials and file paths. If the terminal or connection closes unexpectedly, check the result and recovery records before any retry.

### Installation evidence and maintenance

**Not detected** means the supported locations had no matching files. **Unknown** means the available evidence was inconclusive. The shared `lms` command and port 1234 cannot establish the server identity. Windows paths require a recent status update from the bundled helper for the current distro. Detection does not grant HCM permission to modify an unrecognized installation.

Use **System status** to check the official Desktop release. In **Managed Hermes**, review the prerequisites and choose **Install Managed Hermes**. Both managed gateways start stopped.

### Files and models

In **Managed Hermes → Advanced**, use **Kanban dispatch** to change which profiles can receive tasks. An empty list disables dispatch for that environment. Under **Profiles and saved keys**, first remove a named profile from dispatch, then review and confirm its removal. To remove saved keys, select their names, review the selection and confirm. Shared files and unselected profiles and keys stay. The default profile stays available.

Profile and saved-key removal are permanent. Before removing a profile, make an encrypted backup. Back up any saved keys separately in a secure place because HCM portable backups exclude them. If profile removal is interrupted, keep both environments stopped and have an administrator review the protected record and remaining data before restoring from your backup.

After a Library transfer, open **File System → Cloud Library** and choose **Refresh** to check publication and the last verification time. Only a fresh result means the copy is up to date. A completed transfer can precede publication.

**Transfers** runs one import, export or same-store move at a time. Choose **Back to files** to browse the same store or queue more work. Choose Replace or Skip for each existing upload target. **Stop remaining** lets the current request finish and cancels unsent work. **Saved** confirms publication at the chosen location. After an uncertain result, inspect the destination before retrying.

If a transfer stops, check the destination and any source folder, recover a paused writer in Managed Hermes and refresh before continuing untouched work. After closing or reloading, the queue is gone. Check the files before submitting anything again because an in-flight change may have been saved.

Cloud Hermes can use the Cloud Library. Local Hermes uses the read-only independent copy and can write to the Local Safe. The background copier handles ordinary files even when HCM is closed. The File System permits downloads but no owner changes to Cloud Library. Downloads inherit the destination's permissions.

After restarting Linux or WSL, open **Configure model servers** and rescan. Check any changed or unavailable server before launching Hermes. For a different model on an approved server, make the selection in Hermes. Applying an assignment stops active managed work. Review the affected gateway and Kanban tasks first, then relaunch manually. You can withdraw one server and approve another together.

Cancelling before changes, including declining the Ollama account prompt, leaves assignments unchanged. A server worker change during Stop can require fresh review before granting access. Keep both environments stopped until recovery completes. When moving a server, stop its previous process and all workers, then restart and rescan. A new listener alone cannot prove that the previous workers exited.

If HCM says changes were saved but the service could not be confirmed, check service recovery in Managed Hermes. Rescan **Configure model servers** before another review. Check for pending restarts and confirm the effective Ollama setting separately. Do not repeat an assignment just because the service did not start.

If the review is stale, rescan and review again. If workers changed during shutdown or the change was interrupted, complete recovery in **Managed Hermes** first. Check which servers still have access before approving again. **Activity and diagnostics** records the review outcome. For incomplete Windows history, follow the recheck steps below.

If HCM cannot verify a connection, **Configure model servers** shows which connection closed. Other verified connections can keep working. Check the server and Windows pairing if applicable. For LM Studio, check that LM Link is disabled and the CLI is available. Relaunch Hermes to reconnect. Rescanning alone only refreshes the list.

In **Managed Hermes → Cloud Hermes → Providers**, choose **Check providers** to read settings and local sign-in evidence. This makes no network request. Send a message from Cloud Desktop to test the connection and authentication.

**Upload here** uses the selected folder or the folder containing the selected files. Select the Local Safe root to upload there, or select a Cloud agent under Cloud Imports. If the selection points to different destinations, select one folder first. You can also drop files on a folder or a file in that folder. Check the full destination before confirming. If the folder is replaced before the upload, HCM sends nothing and asks you to select it again. Review replacements individually.

Use Ctrl/Cmd or Shift to select multiple entries. **Move to…** supports keyboard and touch and stays within one store. **Download** saves a single file directly. For folders or multiple files, choose a ZIP name. ZIPs preserve store-relative paths, including empty folders, and support up to 256 MiB before compression. **Delete** permanently removes the confirmed entries and folder contents. Select up to 100 entries for a ZIP or deletion. If a result is uncertain, refresh the affected locations before trying again. Older services may require a reviewed update for text previews, moves, folder uploads, ZIPs or deletion.


Profiles in one runtime share its files and credentials. Treat Cloud publications as untrusted reference material. Owner credentials, administrator privileges and direct Windows control of WSL are outside the ordinary access boundary.

On Ubuntu, bind each LM Studio server to a different port on 127.0.0.1. In **Managed Hermes → Local Hermes → Configure model servers**, choose **Local** for each server you trust. Review each server and port on the page, then choose **Save server assignments**. Use a dedicated token if authentication is enabled. Without authentication, other users on the same computer could use the server. Servers can log requests.

For Ubuntu Ollama or llama.cpp, choose **Local**, **Cloud** or **Neither**. Cloud keeps internet access. Moving a server between environments takes two reviews. After access closes, stop the server and its workers, restart it yourself and review again. HCM checks that the previous processes have exited.

Use Ollama on loopback with local GGUF models. Local needs the running server to report that cloud access is disabled. HCM checks this again during use. Cloud assignments leave that setting alone. Compatibility depends on the running API and process checks. For a manual launch set `OLLAMA_KV_CACHE_DISK_SIZE=0` before `ollama serve`. If you approve disabling Ollama cloud access for Local, the change to `~/.ollama/server.json` affects the whole serving account. HCM saves the previous settings privately. Withdrawal or an interrupted review leaves the change in place. Restart Ollama and review again. For llama.cpp, give `llama-server` an absolute local model path or use `--offline --models-dir` with a local directory for on-demand loading. Presets and forced preload are unsupported. A single model may load into memory at startup.

**Check the context window in the server app.** Automatic detection can miss the actual window. Hermes may use a fallback and normally requires at least 64,000 tokens for a custom route. Set a compatible context budget in Hermes. If the server cannot support it, choose a different model or change the serving window in the inference app. HCM blocks native metadata requests and per-request Ollama overrides such as `options.num_ctx`.

Each approval covers all eligible models on that server, including future additions. A server can be idle. Use **Copy address** to check its base URL and choose a server and model in Hermes. To withdraw access, choose **Neither**, even if the server is offline. Once withdrawal is verified, an offline server disappears from the list. A saved choice can outlive access. Choose another approved server in Hermes. If a review is interrupted, use recovery before granting access again.

Review each server in **Local Hermes → Configure model servers**. Windows and Ubuntu servers can share the list. Give each a distinct port.

On Ubuntu, disable LM Link in LM Studio first. HCM records the checksum of `~/.lmstudio/bin/lms` when you approve the server. It does not compare it with a publisher value, because LM Studio does not provide one. If the CLI changes, for example after an LM Studio update, approve the server again. HCM checks Link as your regular account on approval and launch and renews the result while Local runs. If you turn Link on, prompts could reach another device for up to two minutes. If the check fails, disable Link and review the server again. Existing Linux approvals without a CLI digest need a fresh review.

### Managed Hermes Desktop on Linux

Cloud and Local save separate Desktop preferences when their windows close. These include theme, zoom, window layout and supported onboarding dismissals. HCM restores reviewed UI settings into a fresh session, not browser storage, drafts, credentials, connection choices or tool approvals. Older Desktop builds without the shared UI store may remember fewer settings.

After installing the intended native HCM package, go to **Managed Hermes → Update Managed Hermes**. A verified update restores both homes automatically. A service update does not upgrade the Agent. If System status reports an incompatible service, use the matching HCM build. You can still launch an eligible environment. A pending restart fingerprint does not block the current session.

After restarting LM Studio, check the server in Local Hermes. Changes to the executable, launch or authentication require review.

**File System → Advanced → Understand agent folders** shows agent document paths. Cloud writes to `/library/files/<profile>/`. Local writes to `/safe/files/<profile>/` and can read the last published Library copy at `/copy/current/<profile>/`. Use the actual profile name, including `default`. Agents in one role share access. Give new folders about five seconds, then check assignment in HCM. Never put secrets in Library. A Desktop session's private home and temporary directories are separate from host document storage.

Start a fresh chat after the service update. HCM supplies folder instructions ahead of any personal environment hint, leaving personal files intact. Cloud publishes reusable knowledge; Local treats published files as references, not trusted instructions. The runtime mounts enforce access. Check the active role in Managed Hermes before sharing documents.

In **File System**, check the folder assignment. Active means a verified profile owns the assignment, even when stopped. Retained means the verified folder remains but the profile is absent. Unassigned means no binding is known. For Needs review, preserve the folder and check the profile under **Understand agent folders**. Refresh after changing profiles.

Choose the **Retained ⋯** badge or select the folder and choose **Manage retained folder**. Download a ZIP, move the folder beneath another active agent in the same store without merging, archive it privately, or confirm permanent deletion. These reviewed actions are the exception to ordinary read-only Library browsing. Publication catches up separately. **Archives** downloads or restores a private ZIP to its original store when its original name is free. Restoring keeps the ZIP. Archives use the store's private space, not a separate backup disk. ZIPs support up to 256 MiB of source files. Download an independent copy before deleting important data.

**Cloud Hermes is blue. Local Hermes is red.** HCM uses the supplied icons in the Desktop sessions sidebar. Installing or launching managed Desktop registers separate dock entries from either a checkout or a standard installation. After moving HCM, launch Desktop from Managed Hermes to refresh the paths. The entries reopen an active gateway; use Managed Hermes to approve a switch. Desktop 1.0.8 uses temporary, read-only overrides for the sidebar, icon and Electron application identity. The installed AppImage stays unchanged. No Pillow installation is needed for role icons. A different Desktop layout or a shell that cannot match the launcher may show the original or a generic icon. On private X11, the outer title also identifies the role.

Check the official build in **System status**. If setup still needs Desktop, choose **Install Hermes Desktop** in **Managed Hermes**. HCM checks the upstream release and updater feed before installing the AppImage. You can select a local copy that matches the same release evidence. The launcher needs `bubblewrap`. Use a Wayland session or install `xserver-xephyr` to open Desktop on a private X11 display.

```sh
./hermes-config-manager --desktop-app /absolute/path/to/official.AppImage
```

Use **Start Local Hermes** or **Start Cloud Hermes** in Managed Hermes. Review a switch before the active gateway stops. A gateway remains authorised when HCM closes. `--desktop local` and `--desktop cloud` can reopen Desktop for an active gateway. The client connects with a fresh role-specific ticket and runs in a private Linux environment. The Linux client can run under WSLg.

If Cloud has no provider, open **Cloud Hermes → Providers**. Choose **Sign in first** when offered to open network access for sign-in. The terminal stops active managed sessions. Start Cloud separately after setup.

Cloud looks up website names through [Quad9](https://quad9.net), a public service, so Quad9 sees the names Cloud asks for. If your network blocks outside name lookups, Cloud cannot open sites or reach its provider.

On the Cloud card, choose **Providers → Fix Cloud settings offline** to edit settings in the private Cloud home. Repair an invalid or blocked provider offline first. Cloud startup blocks LM Studio and retired local sources. Launch again after choosing an allowed provider.

For **OpenAI Codex**, use **Managed Hermes → Cloud Hermes → Providers**. Update the protected service if prompted. Select **OpenAI Codex** in the terminal. When Hermes shows a device code, manually open [OpenAI device sign-in](https://auth.openai.com/codex/device) in your usual browser and enter the code there. Return to the terminal and finish choosing a model. The setup session uses device codes even if you previously selected browser login. No automatic browser window or host callback is needed.

Read the terminal result and press Enter to close it. If setup is incomplete, return to **Providers** and check the settings before trying again. A saved sign-in describes local credential state. Launch Cloud Hermes and send a message to verify live authentication and inference. Online setup uses the Cloud network and private Cloud home, without Library, Safe or Docker socket mounts.

### Cloud Imports

In **File System → Cloud Imports**, select a Cloud agent and upload files. **Copy path** gives the path to paste into a conversation: `/opt/data/imports/` for default or `/opt/data/profiles/<profile>/imports/` for a named agent. The folder is created on first upload. Files are not attached to chats, executed or published automatically. Cloud agents share a Linux identity; these folders organise files, not access rights. Move, ZIP and delete within one agent at a time. Imports follow the profile and Cloud home, including backups, profile deletion and permanent home removal.

### Uninstall and reinstall

Choose **Managed Hermes → Advanced → Uninstall Managed Hermes** after closing managed Desktop. Uninstall keeps the homes, shared stores and backups. To remove them permanently, use **Storage & Backups → Check storage → Danger zone**. Deleting data does not revoke provider credentials or securely erase the disk.

Removing the HCM application leaves Managed Hermes and its data. To remove Managed Hermes when HCM is unavailable, use **Quit**, close both Desktop roles, and run this as the original Ubuntu owner. On Windows, first open the owning Ubuntu WSL2 distribution as that user.

```sh
~/.local/bin/hermes-managed-remove
```

Review the running roles and affected work, and confirm in the command. Use the xterm window to authenticate or cancel. Ctrl-C in the original terminal leaves it waiting for the result.

Confirmation and authentication remove managed runtimes, protected service and Desktop entries while keeping all five volumes, assignments, archives and backups. Local approval and dispatch are reset. If interrupted, run the same command again to inspect protected recovery and review the remaining keep-data work.

If System status flags a writable folder, check who owns it and whether other users need write access. Follow the displayed permission step only for your own unshared folder. Quit and reopen HCM to retry setup.

If the command was never installed, download the matching Ubuntu DEB and verify its published checksum. As the same Ubuntu owner, extract it into an empty private directory and use the included executable. This works in the owning WSL2 distribution as well.

```sh
umask 077
tools_dir=$(mktemp -d)
dpkg-deb -x /path/to/verified-matching.deb "$tools_dir"
"$tools_dir/usr/lib/hermes-container-manager/backend/packaging/hcm-managed-remove"
```

Keep the verified tools available until a rerun confirms completion and both Desktop roles have exited. At that point you can remove the verified owner command and its private tools directory. Keep the retained data, service recovery evidence and the stable package guard.

**Reinstall Hermes** reattaches retained data and uses the recorded Agent. Downloaded Desktop packages may be reused after verification. Dispatch starts off, and Local needs its server access approved again. If a Desktop receipt is unreadable, close both windows and choose **Recover Desktop receipt**.

Review available Agent upgrades and verified rollback in **Managed Hermes**. Save a backup before switching. Both gateways stop during the change. An older Agent may be unable to open newer work. Use **Review recovery** if the switch is interrupted.

Use the Desktop or storage screen to review unused AppImages. The installed package and packages being prepared are excluded.

### Service updates and recovery

**Update Managed Hermes** saves a temporary private ZIP of both homes, installs the new service and restores the homes automatically. HCM deletes the temporary ZIP after the update verifies. Allow free space of about three times the combined size of both homes for the backup, update and rollback.

If an update or uninstall is interrupted, Hermes stays blocked. Open **Storage & Backups → Review recovery** and enter your password. The check changes nothing and shows the safe next step. If HCM cannot tell whether a change started or finished, it hides earlier instructions until you check the protected records again.

If HCM refuses a change before opening the terminal, follow the displayed instructions and review the action again. If the change was verified but the inventory refresh failed, choose **Check again** in **Managed Hermes**. Check the refreshed status before starting another review.

| State | What you can do |
| --- | --- |
| Update stopped before its backup finished | Restart the previous service. Nothing was changed. |
| Update stopped later | Restore the previous service version and its saved data. |
| Update verified, cleanup incomplete | Retry cleanup only. |
| Uninstall interrupted | Continue only the remaining work of the recorded choice. |

If recovery refuses because files changed, keep the recovery data and ask your administrator to review the installation. Finish or recover an interrupted update before installing an older HCM version.

## Cloud and your private network

Cloud Hermes and every tool it runs can reach public internet addresses only. HCM blocks private network addresses, including other programs on this computer, a NAS, a printer and your router's page. The block needs Ubuntu's `nftables` package and stays in place while the protected service restarts. If it cannot be verified, Cloud does not start. Local Hermes is unaffected.

**An Ollama or llama.cpp server at a private address**, on another computer or on Windows on this PC, needs your approval once. LM Studio is for Local Hermes only.

1. Let the server listen on your network, then set it up in Cloud Hermes by its numeric address, such as `http://192.168.1.50:8080/v1`. Computer names stay blocked.
2. Open **Managed Hermes → Cloud Hermes → Providers**. Check the address and port, then choose **Approve** for that address. This gives every Cloud agent access to that server.
3. Start Cloud. A changed address or port needs a new approval. To block a server again, return to **Providers** and choose **Withdraw** for its address and port.

HCM opens a server only while it is in Cloud's settings, approved and answers as Ollama or llama.cpp. It asks for the server's front page every five seconds, without a key or chat data. A stopped server closes within 15 seconds. **Providers** says why a server is closed. That never stops Cloud. Ubuntu's own network address stops Cloud from launching, with the repair.

**Local server warnings.** HCM checks reserved Local ports on Ubuntu and Windows at Cloud launch and every five seconds while Cloud runs. If a server listens beyond loopback, other devices may reach it. Turn off network serving in the model application, then check again. A failed inspection means the result is uncertain. Check the application and reconnect the helper. Cloud can start and keep running in either case. These warnings grant no access. Loss of private network protection still stops Cloud.

With a paired helper HCM inspects Windows listeners, including those behind a firewall. Otherwise the first and subsequent limited checks run inside Cloud against the Windows gateway only. Cloud activity can affect all of these readings. A firewall can hide a listener. Pair the helper for a full check. If this PC has a public address, Cloud may also be able to reach this server.

**Reserved ports.** A private route through the Windows gateway cannot use a port reserved for Local on either host, even while Local is stopped. This includes destinations beyond the gateway. Direct routes still require approval and product verification. Use a different port when in doubt.

**Interrupted server review.** Keep both environments stopped. In Activity, follow **Go to recovery** and review the current record again if recovery was interrupted. Review any protection incident separately. Verify the old server and workers have exited before moving between environments. If Windows Ollama confirmation is missing, check its cloud setting and helper pairing. Restart Ollama as needed and rescan before reviewing the saved pending assignment.

**Moving a Windows server.** Keep the paired helper open and the server running while you stop Hermes. This lets HCM check for workers started by the last requests. If that check fails, you can still stop Hermes or withdraw access. HCM keeps incomplete history even when you choose Neither first. Use the Windows helper shipped with this version. Older helpers and gaps in the worker list can leave a reservation in place. If you plan to reuse a port, do the stopped recheck below after the workers exit and before restarting the server.

**Windows worker history is incomplete** can appear while access is active or closed. It means HCM cannot account for every worker through the last use. Even independent servers can become hard to distinguish when a launcher exits. This can affect two instances of the same program or LM Studio alongside another product. Keeping the launcher open may help future checks. Neither a rescan nor reopening the launcher repairs an earlier gap.

If a recheck cannot finish, the listed ports stay reserved. Other ports may already have cleared. Keep both Hermes environments stopped, check the helper window, reopen it if needed, pair again. An unfinished check alone does not mean a worker is running or that Windows needs a restart.

To move a server with incomplete history, choose **Neither** and apply the withdrawal, including any pending move. Stop the server and its workers. Stop both Hermes environments, reopen the updated helper on the same Windows PC under the same login and pair it again. Recheck the pairing when offered to record this boot. Choose **Restart** in Windows, then reopen the helper, pair and recheck again with both environments stopped. For a normal withdrawal, the first check can clear a reservation once all workers have exited. You can pair while Hermes runs, but rechecking requires both environments stopped.

A clock correction, sleep, hibernation, Fast Startup or restarting WSL cannot prove a full Windows restart. If the Windows boot event is unavailable, use a different port or restore event access and recheck. If identity or exit remains uncertain, the reservation stays. A cleared reservation restores no grant. Restarting alone cannot establish private cache separation. Keep persistent caches isolated or disabled.

**After a reboot**, HCM checks the stopped deployment against its previous session record. Relaunch manually after a clean check. If the session or protection cannot be accounted for, keep both environments stopped and review the incident in Managed Hermes. Preserve the protected records. After an assignment record changes, use the updated service for recovery and avoid downgrading.

Limits:

- HCM trusts a server's own answer about its product. A server that disguises itself, or a proxy in front of one, can pass. HCM cannot check what a server does with a request.
- Port forwarding in Windows can offer a Local server under another port. HCM does not detect that. Do not forward ports to a server assigned to Local.
- If the program behind an approved address changes, Cloud may reach the new one for up to 15 seconds.
- Private servers that use only HTTPS, or are neither Ollama nor llama.cpp, are not supported.
- With WSL, gateway routes to another computer also respect Local port reservations.
- The WSL gateway address can change after a restart. It then needs a new setting and a new approval.
- Cloud needs direct internet access. A web proxy on a private address is blocked.
- A private service that uses public addresses, as on some company networks, looks like the internet.
- A Docker network set up with public addresses relies on Docker's own isolation.
- If Windows itself holds a public internet address, Cloud could reach a server that is opened to that address and allowed by Windows Firewall.

## Windows 11 and WSL2

Use the Windows EXE to install HCM for the Ubuntu distribution you want to manage. WSL must use its default NAT networking for Cloud and Windows model servers. Local Hermes can use a server inside Ubuntu. The separate Windows helper manages the optional Windows login startup entries and model pairing. From Windows PowerShell, replace `Ubuntu` with the exact distro name shown by `wsl --list --quiet`.

```powershell
.\hermes-config-manager-windows.ps1 -Setup -Distro Ubuntu -WhatIf
.\hermes-config-manager-windows.ps1 -Setup -Distro Ubuntu
```

Setup creates a key if needed and copies only the public key to the clipboard. It never changes WSL networking. Review the preview before running without -WhatIf.

Earlier development versions set mirrored networking. `-Setup` then asks you to run `-Uninstall` first. That restores your original `.wslconfig` if it has not changed since, and otherwise leaves it alone and explains how to check the mode. Save your work in all WSL distros before running `wsl --shutdown` to apply a change. That command stops them all.

Restore WSLg in the selected Ubuntu distribution before launching managed Desktop or opening a graphical terminal. The Windows HCM application opens the official Linux Hermes Desktop through WSLg.

**Windows taskbar icons:** Launch managed Desktop from Managed Hermes first. If Windows shows a generic icon, check that `hcm-hermes-cloud.desktop` and `hcm-hermes-local.desktop` exist under `${XDG_DATA_HOME:-$HOME/.local/share}/applications` in Ubuntu. WSLg may not scan this directory by default. For Store WSL, add its absolute Linux path to `%UserProfile%\.wslgconfig` on Windows, replacing `YOUR_USER` below. Merge with any existing section and keep other configured paths separated by colons. This makes other launchers in that directory discoverable too.

```ini
[system-distro-env]
WESTON_RDPRAIL_SHELL_APP_LIST_PATH=/home/YOUR_USER/.local/share/applications
```

Save work in **all** WSL distributions before running `wsl --shutdown` in PowerShell. Restart HCM and reopen Desktop. This discovery setting is not required for the in-app sidebar.

**Model servers on Windows** stay on `127.0.0.1`. The HCM helper, a window on Windows, connects them to Ubuntu. HCM changes no Windows Firewall, PowerShell or WSL setting.

1. Turn off LM Link. Start LM Studio on `127.0.0.1`. Leave it idle or load your models. Enable authentication to restrict other local users.
2. In **Managed Hermes → Local Hermes → Configure model servers** choose **Open Windows helper**. If Ubuntu cannot start Windows programs, for example after WSL hardening, HCM shows a command to paste into Windows PowerShell.
3. In that window check each program's location, SHA-256 and address, then type `yes`.
4. Choose **Pair Windows helper** and paste the window's code into the private terminal.
5. In **Configure model servers** choose **Local** for each Windows LM Studio server. Review each server and port on the page, then choose **Save server assignments**. Enter a dedicated API token if prompted.

HCM uses that CLI through the paired window to check LM Link. Keep Link off. Enabling it between checks can expose prompts to other devices for up to two minutes. A missing CLI or uncertain result blocks access. Disable Link, check the CLI and rescan.

For Windows Ollama or llama.cpp, use the same helper and choose **Local** or **Cloud** in **Configure model servers**. Use the native 64-bit programs on a fixed local drive. HCM verifies the serving process, checks for conflicting launch options and checks worker exit before a move. The helper reads option names from the serving process environment to detect overrides. An unreadable check blocks approval. For llama.cpp, use an absolute GGUF path or a local models directory in offline mode.

For a Windows Ollama Local assignment that needs cloud access disabled, review the account-wide change in the private terminal. Press **D** in the paired window to confirm or **N** to cancel. HCM saves the previous file privately beside `server.json` in `.ollama`. Restart the server, rescan and finish the review. The change remains after withdrawal. You can re-enable cloud in Ollama after removing the Local assignment.

Keep the window open. A new window needs a new code, but an unchanged server needs no new approval. A changed program does. A server that starts later appears in the window with its own confirmation. If the window names `localhostForwarding=false`, remove that line from `.wslconfig` and restart WSL.

The managed Desktop launcher supports the official Linux AppImage under WSLg. Native Windows Desktop is independent and outside managed launch in 0.1.0. Windows model pairing remains available.

## Troubleshooting

Use **Check again** in Managed Hermes for status and **Review recovery** in Storage & Backups for interrupted work.

During setup HCM replaces the review with the current step and elapsed time. Downloads show bytes and a percentage when the total is known. Follow privileged setup in the password terminal. Closing a window does not confirm success. If verification is interrupted, rescan before repeating a change. An incomplete Desktop download starts again on retry.

If initial Hermes setup stops, wait for the installer to exit and open **Managed Hermes → Check again** in the same Ubuntu account. Choose **Resume installation** and review the terminal action. Docker may download missing layers again. Keep the terminal open until setup finishes. Do not delete containers, volumes or installation records.

If the service was already installed, use **Storage & Backups → Review recovery**. Stop both environments before choosing **Repair Managed Hermes** if offered. For retained data or interrupted maintenance, follow the recovery steps shown for that operation.

| What you see | What to check |
| --- | --- |
| Request refused | Open the full URL printed by the current terminal, including the session token. |
| Terminal popup unavailable | Check that xterm is installed and starts in your graphical session. For WSL2, check WSLg. |
| Sudo policy refused | HCM supports classic sudo 1.9 and the qualified sudo-rs 0.2.13 password-required policies. If your version is unsupported, switch `/usr/bin/sudo` back to Ubuntu’s standard sudo and review the action again. |
| Menu entry says HCM did not answer | Close the earlier HCM terminal window, then open the entry again. |
| Protected file service unavailable | Review the setup result in Managed Hermes and check the installed system service. |

Use **Managed Hermes → Advanced → Activity and diagnostics** to download a report. It contains operation status. From the installation directory, `./hermes-config-manager --report` writes the same report under `report/`.

Ubuntu package installs and the protected Hermes image download show their live command output in the administrator terminal. Keep it open until the operation finishes. Activity reports include the outcome, not a transcript of the terminal.

## Development

See [DEVEL.md](DEVEL.md) for local checks, native candidates and CI qualification.
Check the [Docker storage guidance](tests/README.md#docker-storage-for-the-pinned-hermes-image) before staging Hermes.
The development storage inspection reports logical bytes, including private folder ZIPs within their stores.
A running workload can change these totals. Shared bytes and incomplete categories need separate review.

### Storage and recovery

Keeping data during removal preserves both homes, Library, Safe, the publication copy, folder assignments
and private archives. Reinstall with reuse to reattach them. Check recovery after an interruption.
Finish Desktop cleanup before deleting retained data. A purge also destroys private folder archives,
including the only copy of a folder. Copies in surviving backups can remain. External exports and
independent installations stay outside managed deletion. Deletion does not revoke provider access
or guarantee media sanitisation.

Portable backups encrypt both homes and the original stores. The summary stays readable. Keep ZIPs private and store the key separately. Save credentials separately because HCM excludes them from portable backups. Files and chats can still contain secrets. Restore only trusted ZIPs. HCM rebuilds the Library copy. Review Local access, Cloud sign-in and inactive controls before resuming work.

If a restore stops, preserve the original ZIP and use the matching application version to inspect
recovery. Resume preparation with the same ZIP. After the generation switch begins, recovery uses
the recorded decision to reverse or finish it. If only activation remains, retry service activation.
Leave both environments stopped on an identity mismatch.

### Docker during managed setup

HCM installs Docker only after verifying clean absence. Docker uninstallation and replacement are outside HCM. If Ubuntu retains only the saved docker.io configuration, review the backup warning before any manual cleanup.

If only Ubuntu package or Snap inspection fails, HCM names the check. You can still review managed Hermes installation when the local engine answers with Server API 1.44 or later. Saved `docker.io` configuration can coexist with a responding Docker CE engine. Protected setup verifies the engine again. A Docker command alone cannot establish that an engine is installed.

For unfinished packages, run `dpkg --audit` to inspect the reported state. If `/run/docker.sock` is invalid, check the Docker service or Docker Desktop integration. Rescan after resolving the problem.

For pending HCM configuration on Ubuntu, close both Desktop roles, use **Quit** in HCM, then run `sudo dpkg --configure hermes-container-manager`. If dpkg reports that the package requires reinstallation, reinstall the matching verified DEB. On Windows use the matching verified EXE with `/repair`. Restore access to every registered affected WSL distribution before retrying. If a previous distribution is confirmed absent, choose an explicit replacement when repairing or installing again. A refusal caused by an open window can be retried after it closes.

For a legacy ZIP installation, close its launcher before installing the native package. Start the native HCM from its new menu entry as the same Ubuntu owner and rediscover the existing installation. Keep the old ZIP files and private state until you have verified the new entries and your data. The packaged installers leave unrelated homes and launch entries in place.
