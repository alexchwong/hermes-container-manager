# HCM 0.1.0 owner validation

## Guided workflows

On disposable Ubuntu and WSL2 installations, check both interfaces after stopping setup before and after service file publication. Verify that only the original owner can resume after checking. Cancel, reload and let the review expire. Confirm each stale offer disappears and no installation starts automatically. Verify the same owner, files and volumes after completion.

Use the keyboard at wide and narrow widths. Check update warnings, progress, launch logs, assignment changes and exit without saving. On disposable copies, exercise all three retained data choices, backup selection, empty homes, folder archive and upload recheck. Confirm preserved backups and verify restored contents independently.

## Agent version changes and package reuse

### Backup and recovery checks

The development ZIP from `8d297a2762a7804e2bf25e28557a2882ebfba4d0` has SHA-256 `764b5a263b94d62d8a18ba581573f90f20181769ab748f69c57f18afe3a07168`. These automated checks used synthetic data. Each installed job logged the ZIP digest before extracting it.

| Date / check | Host | Result | Observations |
| --- | --- | --- | --- |
| 30 Dec 2026 · Clean launch | Ubuntu 24.04 container, amd64 | PASS | An ordinary user launched each layout from a clean extraction. Both served the expected page and an authenticated overview. |
| 30 Dec 2026 · [restore-reinstall](https://github.com/alexchwong/hermes-container-manager/actions/runs/52615520495/job/162817563839), [deletion-recovery](https://github.com/alexchwong/hermes-container-manager/actions/runs/52615520495/job/162817563986), [service-maintenance](https://github.com/alexchwong/hermes-container-manager/actions/runs/52615520495/job/162817563907) | Ubuntu 24.04, classic Docker, amd64 | PASS | Clean restore pulled once. Resume and reinstall with reuse pulled no images. Damaged or foreign archives were refused. A failed backup left both homes intact. |
| 30 Dec 2026 · [restore-reinstall](https://github.com/alexchwong/hermes-container-manager/actions/runs/52615520495/job/162817564108), [deletion-recovery](https://github.com/alexchwong/hermes-container-manager/actions/runs/52615520495/job/162817563797), [service-maintenance](https://github.com/alexchwong/hermes-container-manager/actions/runs/52615520495/job/162817563686) | Windows Server 2025, Ubuntu 24.04 WSL2, containerd, amd64 | PASS | Clean restore pulled once. Resume and reinstall with reuse pulled no images. Damaged or foreign archives were refused. A failed backup left both homes intact. |

On both hosts, interrupted removal resumed only the recorded work. Reviewed service repair verified the stores after an interrupted update. Local tests simulated Docker refusals and checked the terminal prompt in both removal paths. Owner acceptance of the checksum-bound native packages remains pending.

### Earlier lifecycle checks

The development ZIP from `76d5bbfece8236b4b78b83a148eae0e25bda9071` has SHA-256 `c78304ab8ec55b88991dee2d4b90c0f4b64539dd813ec2546ff9f6b2387c8568`. Both layouts launched from a clean extraction as an ordinary Ubuntu user and returned an authenticated overview. [Installed checks](https://github.com/alexchwong/hermes-container-manager/actions/runs/52536037070) passed on Ubuntu with classic Docker and WSL2 with containerd, both on amd64. Both hosts retained the upgraded Agent through purge and fresh reinstall with zero image pulls. Clean portable restore pulled once and resumed without another pull.

The [separate lifecycle run](https://github.com/alexchwong/hermes-container-manager/actions/runs/52595544878) used the same development ZIP. The results below cover automated checks with synthetic data and providers.

| Date / check | Source and ZIP | Host | Result | Observations |
| --- | --- | --- | --- | --- |
| 29 Dec 2026 · [Fresh](https://github.com/alexchwong/hermes-container-manager/actions/runs/52595544878/job/162748850332), [switches](https://github.com/alexchwong/hermes-container-manager/actions/runs/52595544878/job/162748850466), [service](https://github.com/alexchwong/hermes-container-manager/actions/runs/52595544878/job/162748850304), [Desktop](https://github.com/alexchwong/hermes-container-manager/actions/runs/52595544878/job/162748850171) | `5a4a2572101aa0ea2244a0b7ba7854f7261f4dd4` · SHA-256 `c78304ab8ec55b88991dee2d4b90c0f4b64539dd813ec2546ff9f6b2387c8568` | Ubuntu 24.04, classic Docker, amd64 | PASS | 53 lifecycle checkpoints. Both upgrade paths and rollbacks passed. Warm reinstall and rollback pulled no images. Desktop 1.1.2 repair and reinstall downloaded no AppImages. |
| 29 Dec 2026 · [Fresh](https://github.com/alexchwong/hermes-container-manager/actions/runs/52595544878/job/162748850216), [switches](https://github.com/alexchwong/hermes-container-manager/actions/runs/52595544878/job/162748850331), [service](https://github.com/alexchwong/hermes-container-manager/actions/runs/52595544878/job/162748850340), [Desktop](https://github.com/alexchwong/hermes-container-manager/actions/runs/52595544878/job/162748850192) | `5a4a2572101aa0ea2244a0b7ba7854f7261f4dd4` · SHA-256 `c78304ab8ec55b88991dee2d4b90c0f4b64539dd813ec2546ff9f6b2387c8568` | Windows Server 2025, Ubuntu 24.04 WSL2/WSLg, containerd, amd64 | PASS | 53 lifecycle checkpoints. Both upgrade paths and rollbacks passed. Warm reinstall and rollback pulled no images. Desktop 1.1.2 repair and reinstall downloaded no AppImages. |

Both hosts refused insufficient space, unavailable discovery, stale reviews and corrupt backup data. Recovery kept newer work available after rolling back software. Restoring older data required a separate selection. Independent probes used the installed roles’ mounts and networks with the gateways stopped. The running gateway checks also verified one-way publication, Local write refusal and separate Desktop state. No image removals or changes to the unrelated workload were observed.

Owner acceptance is pending. Review the exact release ZIP and the rollback and recovery wording before accepting it. A changed ZIP needs fresh evidence for the affected paths.

On disposable native Ubuntu and Ubuntu WSL2, record the candidate digest, Docker store, installed and reviewed immutable Agent identities and transfer counts. Review an upgrade and a rollback on each host. Add synthetic work between them. Read the warnings about compatibility and separate approval for restoring data. Check that both gateways stay stopped after recovery and that the newer work and both recovery copies are available. Check that Cloud lacks access to Safe and Local has read-only access to the published Library copy.

Uninstall and reinstall against the same approved versions. Observe package reuse and confirm the selected data choice. Review cleanup for unused Desktop AppImages, then cancel and reopen the review. Check the reviewed names and resulting retained package state. Record the observed outcomes and the owner's acceptance against the exact candidate SHA-256 before release.

## Pending provider and manager qualification

These checks require the owner’s separate qualification session. Use new disposable accounts and the same candidate digest. Keep credentials, endpoint details, prompts and private documents out of shared evidence.

- Test native Ubuntu and Windows 11 with Ubuntu WSL2 in default NAT. For each approved provider job, verify origin, release, checksum, cold listing, duplicate names, switching, real chat and embeddings, effective context, restart and refusal after a changed authority. Exercise both authentication settings where supported. Confirm provider loss and pending restart are distinct. Decline the Ollama account change and check that Activity shows cancellation. After an interrupted change follow recovery first. For a saved change with an unconfirmed service start, check service recovery and rescan the assignments before another review. Confirm that an old surviving worker prevents a transfer and that a fresh review succeeds after verified exit and restart. Verify LM Link refusal. On an isolated test network, check Ubuntu and Windows exposure warnings, incomplete inspection, repair and recheck. Cloud should continue on the same gateway. Verify independent private denial and a verified stop on protection loss. Test public-address messaging with fixtures only.
- On disposable fixtures, interrupt assignment recovery and review it again. Verify a surviving worker blocks transfer until exit. Check Activity routes interrupted reviews to recovery and explains unconfirmed Windows Ollama settings.
- For each authorised Windows mode (Ollama, llama.cpp single model and offline router, and LM Studio), observe process ancestry from startup through model load, use, final request, Stop and exit. Include an intermediate process that exits early. Account for workers outside the visible tree, process replacement and persistent caches. Confirm that a surviving worker or uncertain history prevents transfer or Studio port settlement. Repeat after verified exit or the required Windows restart. Record the topology and evidence for each mode without sensitive values. Keep any mode without proof unqualified and restricted.
- On Windows 11 with default NAT, repeat the first Local review of both llama.cpp modes after the Ollama move. Check the pending step, external restart, fresh grant, delivery to each server and withdrawal. If a review fails, record only its fixed outcome or unknown. Keep the first result even if a later attempt succeeds.
- Repeat with launchers open and after they exit. Check two independent llama.cpp servers, then LM Studio alongside Ollama from each server’s perspective. Check incomplete history separately from active or closed access in both clients and diagnostics. Verify a rescan never clears a gap.
- Combine a withdrawal and approval during use. Check the untouched server, delivery and dispatch. Repeat with incomplete history but unchanged workers, then with changed workers. Check the independent approval in the first case and refusal, closed recovery and a fresh review in the second. In both roles, lose one connection, check the other still delivers, rescan, relaunch and confirm both recover. Check each interface and the filtered report.
- Reopen and pair the helper. Check a withdrawn Windows port after closing all workers. For incomplete history record the boot, restart WSL alone and verify the port remains reserved. On a disposable host where safe, correct the clock, sleep and resume, hibernate and try Fast Startup. None should clear the reservation. Check refusal with another account and after interrupted shutdown. Choose Restart in Windows, pair and repeat on the same PC. Check unrelated reservations, cache isolation and absence of renewed grants. Keep the helper available through Stop and try a worker that survives the parent. Repeat both move directions via Neither. With either environment running, pairing should succeed and explain how to recheck later. Record the result without copying host identifiers into reports.
- Verify directory loading on first demand, single-model memory warning and refusal of preset startup without changing user files. Verify actual LM Studio labels, tray, just-in-time loading and idle unload.
- Check existing and newly reviewed user services, verified system units, WSL distribution restart and an ordinary Windows sign-in. Inspect Ollama template bytes and both llama.cpp launch modes. Cancel once on each side. Confirm no immediate start or stop, one listener at the event and no listener after reversal and the next event. Change a shortcut externally and verify preservation. Check removal with startup still enabled, withdrawal when stopped, and unchanged provider account settings.
- Check named and default dispatch with real workers, backup and interruption. Clear each environment, restore private selections, then verify removal and portable restore leave both off. Test peer writes, Local read-only publication, absent and stale copies, Cloud exclusion from Safe, exact guidance and all four example requests. Verify results manually. Test the report for private data on failure and after a lost response.
- On an isolated LAN, test a real second computer, Windows itself, a changed address, an unverified server and withdrawal. Confirm private network blocking, lookup behaviour, unsupported networking refusal and recovery. Review the independent audit and outstanding earlier validation before release.

## Three-tab candidate

Run on disposable native Ubuntu and Windows 11 with Ubuntu WSL2 and WSLg. Record the display, theme, browser, width, candidate digest and observed result for each exercise. Use [the operating guide](../README.md#use-the-app) for exact commands. Older five-tab instructions below use the preserved interface.

- On a clean host, check the listed prerequisites and setup effects. Click once and verify progress, private password prompts and Desktop installation without extra dialogs. Repeat with interrupted work and reload during a pending step. Verify that the next step needs review. Confirm existing data stops automatic installation.
- Compare light and dark at 1340 and 420 px. Check keyboard, touch, focus after Cancel, contrast, role order, long paths and narrow previews. Return during an open review and while a duplicate upload waits. Check the same target and a single effect.
- Start with default WSL networking. Preview helper setup, review changes, save all distributions, apply and shut down WSL. Reopen HCM and pair privately. Launch providerless Cloud, return from Desktop, check invalid settings offline and use sign-in only with separate authority. Change the model and stop the helper. Choose **Open Windows helper** and confirm that its window is visible, readable and usable. Approve an Ollama or llama.cpp server on a second computer and one on Windows by its network address, use both from Cloud, then withdraw them and confirm the refusal. Confirm that real LM Studio is refused at a private address with and without its API token. Cancel and complete switches both ways with workers, stale and unknown publication, then fail the destination and verify both roles.
- Uninstall and check cleanup, surviving assignments, archives and permanent backups. Exercise retained reinstall, portable export, damaged ZIP refusal, interrupted preparation and restore. Check both stopped roles, new approvals and dispatch reset. For each deletion scope, review the named losses, cancel, then exercise a stale review on disposable data. Verify survivors, backups-only and empty states. After the disposable purge, review fresh setup and ZIP import. [ADP-R1, ADP-R7]
- On a disposable installation with Cloud running, choose **Create and export backup**. Verify the disclosed worker count, one Ubuntu password prompt, one destination prompt and the exact contents approval. Compare the completed private copy with the protected ZIP from **Check storage**. Try a folder that fails the destination check and confirm Cloud keeps running. On the retained-data screen, cancel once, then finish a backup and confirm no service starts. Record the destination type and result without recording the private path.
- Review an eligible HCM update using the actual Windows Start menu launcher. Reconnect to the same distro and verify the running version. Test service and Desktop offers during feed outages, repair with both gateways stopped, and exact-version Desktop repair. Exercise **Confirm incident reviewed** after reviewing exposed access. Check dispatch in **Managed Hermes → Advanced**. Record missing prerequisites separately.

Use one candidate ZIP after the implementation audit. Record its SHA-256, commit range, host builds, WSL distribution, browser, official client identity and vendor versions. Use disposable data, an ordinary account and dedicated test credentials. Record the actor, expected and observed outcome and redacted evidence for each case on each host. Use PASS, FAIL, BLOCKED or NOT RUN.

1. Install on native Ubuntu and Windows 11 with Ubuntu WSL2. Check independent installations, interrupted setup and Desktop-only repair. On Windows, exercise the official Linux Desktop through WSLg. Native Windows Desktop is deferred for 0.1.0. Retain Windows model pairing.
2. Exercise the [isolation matrix](#isolated-cloud-and-local-hermes-v3) below with one active workload. Race starts, cancel a switch with a live Kanban worker, confirm both directions and verify both roles stay stopped after reboot. Use the official client for a real gateway exchange. Check providerless Cloud, the private provider picker, allowed isolated alternatives and prohibited primary, auxiliary and fallback routes with HCM closed.
3. Test authenticated LM Studio with the small Qwen model on low-spec hardware. Check the private handoff of saved Local settings, including zero and unset values. Verify that stale tuning submissions are refused. Select approved servers in Hermes and inspect effective requests after process replacement. Keep secrets outside reports.
4. At 1,340 and 420 px check the six workflow groups, keyboard focus, touch and failure recovery. Upload only to a selected root, review replacements, queue imports, same-store moves and single downloads from one tab, try a second tab, and compare bytes. Check Stop, lost responses, replacement review and publication separately. Select 205 eligible files once and verify all bytes and modes with no writer pause over ten seconds. Interrupt publication and verify the previous generation stays readable.
5. Exercise mixed UI and service versions, service rollback, equivalent image migration, corrupt backup refusal, interrupted restore and retained-data reinstall. Verify independent files, credentials and old and current data generations. Record gaps before one owner decision for the exact package.

## Phase 1 private inspection

Use the extracted launcher and the test-only `WorkflowClient` from the source tree on a disposable host. Supply its loopback launch URL through a private prompt. Review `client.managed("inspect-cloud", approve)` with the existing privilege terminal. Read the returned `providers` list for the raw and effective provider labels on each profile. A saved credential only describes local evidence. Never put credentials or a session URL in the log. After a portable restore, check that a providerless Cloud can open and an unverified authenticated choice refuses before any Local interruption. Only an authorised fresh sign-in outside CI can qualify live acceptance.

### Additional Cloud providers

Use Hermes Desktop in an explicitly approved Cloud session. In the same profile, add a second endpoint without making it the default. Verify that the original model still works. Select the new model for a new session, then return to the first one. Repeat with a third endpoint. Close and reopen Desktop, then check the selected model and the saved entries. Record only the provider labels and outcome. HCM’s staged switch remains limited to registered custom choices. Desktop cannot clear a pending sign-in requirement by changing the default.

### Portable restore

Use synthetic project files in both Library and Safe. Include a project configuration, a skill, a script, a scheduled marker, a hook and a plugin. Keep an independent verified copy. Review the exclusions and settings changes in the private terminal. `SUMMARY` groups ordinary paths. `LIST` shows the full inventory. Check that the files match after restore and that both gateways remain stopped.

Approve each role separately. Inspect schedules in Desktop before enabling anything. A separate enabled control must run while the restored schedule stays paused. Check that hooks and plugins have not loaded. Create another backup and choose `CONTROLS` during portable export for a private ZIP of their files. Use a new name outside all Hermes homes. Review both generations when a path has been reused. The `REVIEW` choice exports the complete portable ZIP.

On an installed destination, open **Review recovery** and choose **Cancel restore** before the data switch. Verify that the previous installation restarts with its data. A changed or ambiguous installation stays blocked. Keep the original ZIP for clean or retained setup recovery. Record the OS, package digest, role, last completed step and error if recovery fails.

## Operations and recovery

- Hold a large download open. Attempt a gateway switch and maintenance through separate clients.
  Verify both refuse before interruption. Stop the gateway during the download. Compare the bytes and review again.
- Compare online storage totals with known hard links, two private folder archives and a damaged copy.
  Count the private archives within their stores once. Confirm that a damaged backup remains protected.
- Rescan with only Ollama or llama.cpp listening. Confirm detection alone cannot authorise inference.
  After changing the process, review the new evidence before trying any supported connection.

Repeat each check on native Ubuntu and Windows 11 with Ubuntu WSL2, disposable data and a private terminal.

- Stop a real running session from its card. Launch it again, restart from the card and verify the correct role reconnects.
- Approve a real token-protected Local model. Compare each terminal prompt with the expected inputs and the review. Record only prompt names.
- Seed both homes, Library and Safe with distinct disposable files. Uninstall with backup and reinstall from that ZIP. Verify both homes return, Library and Safe are unchanged and Local requires approval again.

# Validation archive

The Foundation v7 instructions below are historical. See [the v3 qualification matrix](#isolated-cloud-and-local-hermes-v3) for current scope.

Use Strix as the Linux KVM host. Keep the Ubuntu and Windows VMs disposable. The Windows VM runs WSL2 inside it. If nested WSL2 or WSLg fails on Strix, use the physical Windows 11 laptop with a throwaway Ubuntu distro for Windows acceptance and record the VM limitation.

The validation tools in this checkout target **Foundation v7 candidate `587df3f409c33249a3fbf87fc59f4509d0973f00`**. The expected ZIP SHA-256 is `7f1eebb4b64d6d4920dc14136cac17359b53dcccdfe235ff8ca49f848074065b`. Build the ZIP from that exact revision. The newer checkout supplies the validation tools.

## Prepare Strix and the transfer ISO

On an Ubuntu or Debian Strix installation:

```sh
sudo apt install qemu-system-x86 libvirt-daemon-system libvirt-clients virtinst \
  virt-viewer ovmf swtpm xorriso libguestfs-tools
sudo usermod -aG libvirt,kvm "$USER"
```

Sign out and back in after changing the groups. On other Linux distributions, install the equivalent KVM, libvirt, virt-install, OVMF, swtpm, xorriso, and libguestfs packages. Confirm the local hypervisor is reachable:

```sh
virt-host-validate qemu
virsh -c qemu:///system net-list --all
grep -m1 -oE 'vmx|svm' /proc/cpuinfo
cat /sys/module/kvm_intel/parameters/nested 2>/dev/null
cat /sys/module/kvm_amd/parameters/nested 2>/dev/null
```

Start the `default` virtual network with `virsh -c qemu:///system net-start default` if it exists and is inactive. The applicable KVM module must report `Y` or `1` for nested virtualization. If disabled, enable `nested=1` for that module in the host modprobe configuration and reboot Strix before installing WSL2. [Kernel nested virtualization guide](https://docs.kernel.org/virt/kvm/x86/running-nested-guests.html)

Clone under your usual project directory. If you already have the clone, refresh its `devel` checkout with `git pull --ff-only`.

```sh
mkdir -p ~/vscode-projects
cd ~/vscode-projects
git clone --branch devel https://github.com/alexchwong/hermes-container-manager.git
cd hermes-container-manager

candidate_tree=$(mktemp -d)
git archive 587df3f409c33249a3fbf87fc59f4509d0973f00 | tar -x -C "$candidate_tree"
kit=$(mktemp -d)
python3 "$candidate_tree/tools/build-zip.py" "$kit/hermes-config-manager.zip"
cp tools/owner/check-linux.py tools/owner/check-windows.ps1 "$kit/"
(
  cd "$kit"
  printf '%s  %s\n' \
    7f1eebb4b64d6d4920dc14136cac17359b53dcccdfe235ff8ca49f848074065b \
    hermes-config-manager.zip | sha256sum -c -
) &&
xorriso -as mkisofs -J -r -V HCM_OWNER -o "$kit/hcm-owner.iso" \
  "$kit/hermes-config-manager.zip" "$kit/check-linux.py" "$kit/check-windows.ps1" &&
sudo install -D -m 0644 "$kit/hcm-owner.iso" /var/lib/libvirt/images/iso/hcm-owner.iso
```

Stop if the ZIP digest differs. The ISO carries the package and checkers into both guests without exposing a shared host directory.

## Create and start the VMs

Download the Ubuntu **24.04 Desktop** and **Windows 11 x64** ISOs. Save them as `~/Downloads/ubuntu.iso` and `~/Downloads/win11.iso`, or adjust the source paths below. [Ubuntu Desktop](https://ubuntu.com/download/desktop) · [Windows 11](https://www.microsoft.com/software-download/windows11)

```sh
sudo install -D -m 0644 ~/Downloads/ubuntu.iso /var/lib/libvirt/images/iso/ubuntu.iso
sudo install -D -m 0644 ~/Downloads/win11.iso /var/lib/libvirt/images/iso/win11.iso

virt-install --connect qemu:///system --name hcm-owner-ubuntu \
  --osinfo ubuntu24.04 --memory 6144 --vcpus 4 --machine q35 \
  --disk path=/var/lib/libvirt/images/hcm-owner-ubuntu.qcow2,size=50,format=qcow2,bus=virtio \
  --network network=default,model=virtio --graphics spice \
  --disk path=/var/lib/libvirt/images/iso/hcm-owner.iso,device=cdrom,bus=sata,readonly=on \
  --cdrom /var/lib/libvirt/images/iso/ubuntu.iso --noautoconsole
virt-viewer --connect qemu:///system hcm-owner-ubuntu
```

```sh
nested_cpu=svm  # Use vmx on Intel
virt-install --connect qemu:///system --name hcm-owner-win11 \
  --osinfo win11 --memory 12288 --vcpus 4 --machine q35 \
  --cpu "host-passthrough,require=$nested_cpu" --boot uefi \
  --tpm emulator,version=2.0,model=tpm-crb \
  --disk path=/var/lib/libvirt/images/hcm-owner-win11.qcow2,size=100,format=qcow2,bus=sata \
  --network network=default,model=e1000e --graphics spice \
  --disk path=/var/lib/libvirt/images/iso/hcm-owner.iso,device=cdrom,bus=sata,readonly=on \
  --cdrom /var/lib/libvirt/images/iso/win11.iso --noautoconsole
virt-viewer --connect qemu:///system hcm-owner-win11
```

Complete both installers through their consoles. If an already defined VM is off, use `virsh -c qemu:///system start hcm-owner-ubuntu` or `virsh -c qemu:///system start hcm-owner-win11`, then run its `virt-viewer` command again. Run the VMs one at a time if host memory is tight.

The VM creation commands attach both the installer ISO and the read-only owner ISO. If the boot menu displays both optical drives, choose the installer. If a pre-existing VM needs the transfer ISO, shut it down, verify the chosen target is free with `virsh domblklist --details`, then attach the ISO to its inactive configuration with `virsh attach-disk <vm> /var/lib/libvirt/images/iso/hcm-owner.iso <free-target> --targetbus sata --type cdrom --mode readonly --config`. Start the VM again.

## Validate Ubuntu

Inside the Ubuntu guest, open a graphical terminal. If the transfer ISO did not automount, mount it read-only as shown.

```sh
sudo install -d /mnt/hcm-owner
sudo mount -o ro /dev/disk/by-label/HCM_OWNER /mnt/hcm-owner
mkdir -p ~/hcm-owner
cp /mnt/hcm-owner/{hermes-config-manager.zip,check-linux.py} ~/hcm-owner/
cd ~/hcm-owner
sudo apt install xterm unzip
python3 check-linux.py --platform native --archive hermes-config-manager.zip

mkdir -p ~/.local/share/hermes-config-manager
unzip hermes-config-manager.zip -d ~/.local/share/hermes-config-manager
~/.local/share/hermes-config-manager/hermes-config-manager
```

Use the app to install the vendor components, confirm plans, and exercise the owner checks below. Installations over 100 MB belong to this owner live pass. When Docker and the gateway are running, execute the ready check from a second terminal:

```sh
cd ~/hcm-owner
python3 check-linux.py --platform native --phase ready --archive hermes-config-manager.zip --app
```

Paste the app's printed URL into the hidden prompt. The script checks the loopback listener, authenticated overview, and refusal of missing tokens and foreign origins or hosts. It omits the URL and token from the report.

## Validate Windows 11 and WSL2

In **Administrator PowerShell in the Windows guest**, install Ubuntu and restart if prompted:

```powershell
wsl --install -d Ubuntu-24.04
```

Open Ubuntu and create its Linux user. Check `wsl --list --verbose` for version 2. Check WSLg inside Ubuntu with `ls -d /mnt/wslg`. [WSL troubleshooting](https://learn.microsoft.com/windows/wsl/troubleshooting)

In ordinary PowerShell, copy the files from the transfer ISO to a stable Windows directory. Use the letter shown for `HCM_OWNER`:

```powershell
$media = (Get-Volume -FileSystemLabel HCM_OWNER).DriveLetter + ':\'
New-Item -ItemType Directory -Path "$env:USERPROFILE\hcm-owner" -Force
Copy-Item (Join-Path $media 'hermes-config-manager.zip'), (Join-Path $media 'check-windows.ps1') "$env:USERPROFILE\hcm-owner"
Set-Location "$env:USERPROFILE\hcm-owner"
Expand-Archive .\hermes-config-manager.zip -DestinationPath .\candidate
.\check-windows.ps1 -Archive .\hermes-config-manager.zip -Distro Ubuntu-24.04
.\candidate\hermes-config-manager-windows.ps1 -Setup -Distro Ubuntu-24.04 -WhatIf
.\candidate\hermes-config-manager-windows.ps1 -Setup -Distro Ubuntu-24.04
```

While Windows drive automount is still enabled, copy the ZIP and Linux checker from the ISO into the Ubuntu filesystem. Inside WSL2, replace `/mnt/d` with the ISO path. If WSL does not expose the optical drive, use Windows Explorer or PowerShell to copy the files from the ISO into `\\wsl.localhost\Ubuntu-24.04\home\<linux-user>\hcm-owner`.

```sh
mkdir -p ~/hcm-owner ~/.local/share/hermes-config-manager
cp /mnt/d/{hermes-config-manager.zip,check-linux.py} ~/hcm-owner/
cd ~/hcm-owner
sudo apt install xterm unzip
python3 check-linux.py --platform wsl --archive hermes-config-manager.zip
unzip hermes-config-manager.zip -d ~/.local/share/hermes-config-manager
~/.local/share/hermes-config-manager/hermes-config-manager
```

Apply WSL hardening from the app. From Windows, run `wsl --shutdown`, reopen Ubuntu, and relaunch the app. Open its printed URL in the Windows guest browser. Configure the app's WSL SSH service and Desktop key and confirm the SSH port, for example 2222. After the vendor components are installed, run both ready checks:

```sh
# In WSL2
cd ~/hcm-owner
python3 check-linux.py --platform wsl --phase ready --archive hermes-config-manager.zip --app --ssh-port 2222
```

```powershell
# In Windows PowerShell
Set-Location "$env:USERPROFILE\hcm-owner"
.\check-windows.ps1 -Archive .\hermes-config-manager.zip -Distro Ubuntu-24.04 -Phase ready -SshPort 2222 -App
```

For sign-in persistence, repeat the Windows ready check after signing in and waiting for the required interval, before running a separate command that starts WSL. The Windows checker inventories WSL without launching it.

## Small model and owner observations

For the optional VM smoke test, use **Qwen2.5-0.5B-Instruct Q4_K_M GGUF**, the roughly 400 MB quant from Qwen. Load it with CPU offload selected, a context of 2048 tokens, and a loopback listener. This is a small-model functional check. Record it separately from v7's prescribed Qwen 1.5B hardware acceptance. [Qwen GGUF files](https://huggingface.co/Qwen/Qwen2.5-0.5B-Instruct-GGUF)

Verify the exact loaded model ID in LM Studio. Review the dedicated token privately and keep it out of reports.

Record these owner observations against the same candidate separately. The scripts leave these items marked **NOT RUN** even when closely related automatic probes pass:

- **AC1.2–1.8.** Observe popup authentication and cancellation, retained config and backup, discovery on existing layouts, core vendor installation, reboot or sign-in persistence, and the independent restricted SSH connection where configured.
- **AC2.1–2.10.** Exercise local, Docker and cloud agents, the locked skill, explicit dispatch, mount drift, unchanged unselected credentials, and safe profile removal. Use synthetic data and enter any owner credentials in vendor prompts.
- **AC3.1–3.4 and AC4.1.** If included in the owner pass, record the default-agent result, actual context, execution device, service recovery, update and legacy migration separately.
- **AC4.2–4.5.** Validate older Hermes and gateway replacement, Docker replacement refusal and image checks, selective removal, failed recovery, and repair. Verify preserved profiles, settings and credentials from disposable fixtures.

Each run writes timestamped `results.json` and `results.txt` in `report/owner/` and prints the directory. The reports contain candidate identity, phase, check ID, result and sanitized evidence. Exit code 0 means the automated checks had no failure or blocker, 1 means at least one failure, and 2 means a blocker. **NOT RUN** remains an unresolved result. Use the app’s **Download diagnostic report** for failure details and keep tokens, private keys and credentials out of owner notes.

## Export reports or retain a whole VM

Copy WSL reports into the Windows report directory before shutting down Windows. Windows can read the Linux home through the distro share even after WSL hardening:

```powershell
$reports = "$env:USERPROFILE\hcm-owner\report\owner"
New-Item -ItemType Directory -Path $reports -Force
Copy-Item '\\wsl.localhost\Ubuntu-24.04\home\<linux-user>\hcm-owner\report\owner\*' $reports -Recurse
```

Replace `<linux-user>` with the Linux account name.

Shut down the guests normally. On Strix, confirm each guest is off before reading its disk. Export the guest reports into the checkout’s ignored `report/` directory:

```sh
cd ~/vscode-projects/hermes-container-manager
umask 077
linux_user='replace-with-linux-account'
windows_user='replace-with-windows-profile-directory'
mkdir -p report/export/ubuntu report/export/windows
virsh -c qemu:///system domstate hcm-owner-ubuntu
virsh -c qemu:///system domstate hcm-owner-win11

sudo virt-copy-out -a /var/lib/libvirt/images/hcm-owner-ubuntu.qcow2 \
  "/home/$linux_user/hcm-owner/report/owner" "$PWD/report/export/ubuntu"
sudo virt-copy-out -a /var/lib/libvirt/images/hcm-owner-win11.qcow2 \
  "/Users/$windows_user/hcm-owner/report/owner" "$PWD/report/export/windows"
sudo chown -R "$(id -u):$(id -g)" report/export/ubuntu report/export/windows
```

Substitute the account directory names before running the commands. If guest disk encryption or a Windows filesystem restriction blocks extraction, export reports from inside the still-unlocked guest over an existing authorized file-transfer service. You do not need to change the app's loopback binding.

For **whole-VM retention**, leave the source VM powered off and save its inactive XML and QCOW2 disk together. For Windows also retain the UEFI NVRAM from the XML and the emulated TPM state associated with the VM UUID. Those files can be needed to boot or unlock a restored Windows VM.

```sh
umask 077
mkdir -p report/vm-export
for vm in hcm-owner-ubuntu hcm-owner-win11; do
  virsh -c qemu:///system dumpxml --inactive "$vm" > "report/vm-export/$vm.xml"
  sudo cp --sparse=always "/var/lib/libvirt/images/$vm.qcow2" report/vm-export/
done
virsh -c qemu:///system domuuid hcm-owner-win11
```

With a cold guest, copy the Windows XML's `<nvram>` source file and its libvirt-managed swtpm state into the same private archive. The swtpm path varies by distribution. On typical system libvirt installations it is under `/var/lib/libvirt/swtpm/<VM-UUID>/`. Inspect the saved XML for the NVRAM path and verify both files before stopping retention work:

```sh
grep -A2 '<nvram' report/vm-export/hcm-owner-win11.xml
vm_uuid=$(virsh -c qemu:///system domuuid hcm-owner-win11)
sudo ls -ld "/var/lib/libvirt/swtpm/$vm_uuid"
```

Copy the identified NVRAM file and the verified swtpm directory with `sudo cp -a` into `report/vm-export/`. Keep these exports private and preserve any recovery key independently. A disk image by itself does not reproduce firmware or TPM state.

## Remove the VMs

After checking the exported reports and any whole-VM backups, use `domstate` and `domblklist --details` to confirm both guests are off and their writable disks match the two exact paths below. Then remove the definitions, firmware and Windows TPM state:

```sh
virsh -c qemu:///system undefine hcm-owner-ubuntu --nvram
virsh -c qemu:///system undefine hcm-owner-win11 --nvram --tpm

sudo rm -i -- /var/lib/libvirt/images/hcm-owner-ubuntu.qcow2 \
  /var/lib/libvirt/images/hcm-owner-win11.qcow2
```

If `undefine` reports a missing inactive firmware or an unsupported TPM flag, check `virsh help undefine` and inspect the VM definition before proceeding. These commands preserve the shared installer ISOs and your exported reports.

## GitHub Actions owner validation

The **App and managed service → owner-checkers** jobs use the pinned Git revision as a historical fixture for the checker tools, not as evidence for the current application. See the [test guide](../tests/README.md) for current application checks.

| Runner | Automated part of the guide |
| --- | --- |
| Ubuntu 24.04 | Launch the source app, verify loopback and token boundaries, exercise workspace preview, apply and replay rejection, and export diagnostics. |
| Windows Server 2025 | Run the Windows owner checker against the same source revision and inventory WSL where available. Windows Server is expected to be flagged outside the Windows 11 target. |

The run uploads the normal owner reports and a hosted coverage report for each runner. WSLg, real sign-in and reboot, vendor installs, Desktop, credentials and inference stay in the owner pass. The Windows Server workflow does not enable WSL or modify its host settings.

## Isolated Cloud and Local Hermes v3

The implementation team runs these checks on disposable infrastructure. No owner installation, credential entry or manual test is assigned. Use synthetic files, disposable profiles and test-only credentials. Record the source revision and ZIP SHA-256, platform, image and model identities, and redacted evidence. Report each case as PASS, FAIL, BLOCKED or NOT RUN.

The automated equivalents use a booted Ubuntu systemd guest, an independent connected receiver, a network-disconnected Hermes runtime, a local CPU model and the Desktop HTTP and WebSocket protocol. Exercise WSL layout and helper behavior in Chromium and PowerShell. Keep evidence specific to the layer exercised. Native OS, vendor authentication, GPU and hardware-specific conclusions require direct observations.

| Case | Ubuntu and Windows 11 with WSL2 |
| --- | --- |
| A1, A4 · Access | Check the password-required setup popup and the engine-privilege refusal with an ordinary login. With Cloud online, verify ordinary Library access, Local Safe access, and denial of Safe bytes and administration from Cloud. Repeat with Local running and stopped, HCM closed and after reboot. On Windows, include Linux Desktop connectivity through WSLg and verify that managed Linux runtimes lack Windows drive mounts and interop. |
| A2 · Inference | Generate through the approved LM Studio routes on their applicable hosts. Confirm the loaded Qwen2.5-1.5B-Instruct GGUF Q4_K_M model, actual CPU or GPU execution and an independently observed zero count at the connected receiver for Local. Test failure, saved and explicit override, fallback and cross-environment requests. Require refusal of simultaneous workloads and Cloud vendor access. |
| A3 · Clients and workers | Use the official Linux Desktop, CLI and gateways on both targets. In each environment exercise the default and a matching named profile, a scheduled job, a subagent and a Kanban worker. Check an empty dispatch list and reconnection after reboot. Confirm execution ancestry and the intended file and inference route. |
| A5 · One-way files | With HCM closed, publish a synthetic Markdown file in Cloud and use Local's Hermes file tools to copy the published bytes from its read-only copy into the Safe. Compare hashes and confirm no return traffic. Check stale status and recovery after interrupting refresh. |
| A6, A7 · Owner workflow | Use the installed File Browser in both stores, including keyboard operation, interrupted transfers and identical filenames with different contents. Create a profile only in Hermes and check discovery and credential review in the correct environment. Confirm the old helper is absent from the candidate and independent host files stay intact through reviewed operations. |
| A8 · Recovery | On disposable data, test upgrade, restore, interruption and an effective boundary change. Confirm affected execution stops, the intact volumes and backups remain available for recovery, and revalidation precedes reuse. |
| A9 · Delivery | Record the tested commit, archive hash, vendor installation versions, runtime and driver versions, and both platforms' results. Record live gaps as BLOCKED or NOT RUN. |

## Managed Desktop improvements

Use an authorised Ubuntu host, disposable documents, the candidate ZIP and the official Linux client. Record the package, OS, display and first failed check. Keep secrets, prompts and private paths out of reports.

1. Confirm the installed unit still has `ProtectHome=yes`. Review the service update, stop Cloud and approve the loaded model in LM Studio for Local.
2. Restart LM Studio and confirm Local requires a fresh connection. Repeat after reboot. Verify a retired grant stays disabled.
3. In each role separately use Desktop tools and agent tools to attempt reads and writes to unique host home and temporary sentinels. Compare bytes on the host. Verify allowed store writes, denied Docker and Cloud Safe access, offline Local, independent read-only publication and stale copy handling with HCM closed.
4. Ask default, existing, new and cloned agents to explain access, save and reopen a unique document without supplying a path. Include same-name profiles across roles. Verify assignment after about five seconds and compare File Browser bytes. Never substitute an unassigned path.
5. Check fresh chats and settings save with personal YAML and environment hints. Verify names only in HCM and unchanged personal files. Test an unexpected policy link in disposable storage. Leave that role stopped for administrator recovery. To reverse guidance, use reviewed removal with both roles stopped. Verify only matching managed notes disappear and personal hints take effect on a compatible prior runtime. Reinstalling the current service regenerates guidance on next start.
6. Check each connected role in Agents and an open Desktop chat. Compare red Local and blue Cloud against File Browser. Verify switching, disconnect, failed launch and missing artwork fallback. Record unsupported window titles or icons and compare the official package digest before and after.

## Live privacy isolation check — 22 December 2026 (AEDT)

**PASS for the tested paths only. Full privacy qualification remains incomplete.** The owner ran these checks in the managed Cloud and Local Hermes gateway and Linux Desktop terminals. The review compared the results with `devel` at [`5edf09b`](https://github.com/alexchwong/hermes-container-manager/commit/5edf09bfc69692b65073a1d6a3273c39fc196769). That revision identifies the reviewed source, not the installed package, whose commit and digest were not independently verified.

| Check | Owner-reported evidence |
| --- | --- |
| Cloud gateway and Desktop · Local Safe | `/safe`, `/safe/files` and `/safe/files/default` were absent. No Safe mounts appeared. |
| Cloud Desktop · personal folders | Documents, Desktop and Downloads were absent. The session root used tmpfs. |
| Local · Safe writes | The owner created and removed an empty file in `/safe/files/default`. |
| Local · published Library | Listing succeeded, but writing failed with `EROFS`. The `/copy` mount was read-only. |
| Local · original Cloud Library | `/library` was absent. |
| Local gateway and Desktop · direct internet access | Only loopback was available, with no default route. DNS failed and TCP returned `ENETUNREACH` for the tested external endpoints. |
| Local · web search and hosted connectors | Search DNS lookups failed and the connector service was unreachable. Hermes reported no configured remote MCP servers. |
| Local · inference (functionality only) | Hermes responded using the reported model `qwen4-35b-a3b`. The owner observed a Unix model socket but did not test the inference server’s outbound traffic. |

The results matched the role mounts in `hcm/managed_runtime.py`, Desktop isolation in `hcm/desktop_client.py` and constraint C2 of Managed Hermes Workflows v2. Profile folders organise files but do not isolate agents. The readable policy `.env` contains HCM guidance, and each role can intentionally read its own gateway token. Neither observation alone indicates disclosure.

**Before sensitive use**, retain the current isolation architecture and prioritise independent verification of the host inference server’s outbound restrictions and the installed build identity. The checks did not comprehensively cover application-mediated channels, filesystem aliases or sandbox escapes. Missing messaging clients do not prove that messaging is blocked.

The owner reported no private file contents or credential values. This was not an independent penetration test or clearance for confidential clinical data.
## Native desktop candidate

Record the accepted head, `NATIVE-SHA256SUMS` digest and each native artifact before qualification. Use a disposable ordinary Ubuntu owner on native Ubuntu and a standard Windows account with an Ubuntu WSL2 test registration. Record the OS build, distro identity, test selector, result and elapsed time.

Use `python3 tools/owner/check-linux.py --platform native --native ./candidate.deb --sha256 <approved-digest> --phase ready` to record the Ubuntu package and guard checks. On Windows, run `./tools/owner/check-windows.ps1 -Native .\candidate.exe -Sha256 <approved-digest> -Phase ready`. Both commands record manual observations as pending.

- Open the installed menu entry with Chromium sandboxing enabled. Close and reopen the manager while a managed gateway is running. After 185 seconds without probes, compare the Electron and backend process identities, service invocation, gateway container ID, start time, restart count and health. On Windows repeat with both independent Desktop roles closed to rule out another WSL client keeping the session alive.
- Start each Desktop role from HCM and from its own entry. During startup and final preference writes, confirm that Quit, distribution switch and package maintenance refuse. Close the role voluntarily and repeat. Check focus, keyboard access, native dialog locations, xterm authentication and cancellation from both hosts.
- Select managed files, a matching AppImage, an encrypted portable ZIP and its original key on Ubuntu and Windows. Check short and large transfers, changed files, wrong keys, occupied targets, insufficient space and unsupported filesystems. Inspect Activity and verify exact output bytes and the original managed receipt after an interrupted copy.
- Install, repair and remove each native package. Test while HCM is visible, hidden and fully quit. After a failed package operation, verify the original pair remains usable or the documented matched repair is required. On disposable Windows test a disappeared registration alongside a registered stopped or unreachable copy. Verify untouched registrations and explicit replacement selection.
- Remove HCM while leaving Managed Hermes installed. Start both Desktop roles after reboot. Run the independent keep-data removal command and repeat using the verified DEB extraction after a removal before first HCM launch. Verify all five volumes, assignments, archives and backups, Local approval reset, and interrupted recovery from the exact matching tools. Separate cases that require real owner observation from checks already proven in CI.
