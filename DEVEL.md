# Development

Cloud Hermes must not have access to Local Safe. Library publication remains one-way, from Cloud Library to an independent read-only copy for Local Hermes. HCM must preserve the owner's Docker access without granting Docker access to either managed agent.

HCM must not install, start, restart or repair independent Hermes gateways. Preserve existing installations unless the owner reviews and approves a supported stop or removal. Keep refusal tests, not executable implementations or success tests for retired operations.

Every user-facing error must either provide an actionable resolution, direct the user to the relevant HCM functionality, or explain why automatic resolution is unsafe and identify the appropriate recovery procedure.

Use Python 3.12 or later on supported Ubuntu. See the [test guide](tests/README.md) for automatic CI, manual diagnostics and local checks.

Every test that fails because a timeout expired must log the timeout on failure. Identify the operation that timed out, the configured limit and the elapsed time. Keep the log free of credentials, private data and raw command output.

Build the internal ZIP with `python3 tools/build-zip.py /tmp/hermes-config-manager.zip`. It uses an explicit list and excludes private inputs. Get the pinned Electron distribution with `tools/fetch-electron-package.py`, then build Ubuntu with `tools/build-deb.py` or Windows with `tools/build-windows-exe.py` on Windows. Both tools verify the distribution digest and keep its licences.

## Candidate and release

Linux Hermes Desktop discovery, CI staging and installation must use the official Nous Research stable feed without GitHub API requests or credentials. Validate the vendor origin, version, architecture, filename, size and SHA-512. Recheck the reviewed release before installation. Enforce these rules with offline tests.

Fresh Managed Hermes setup binds the verified Agent release receipt and host-platform manifest to the reviewed plan. Verify local evidence before pulling. Recheck the reviewed release before any fresh pull. The classic store can report the reviewed config digest as its ID. The containerd store can report the exact reviewed child manifest linked to that config. Check the repository, platform and layer evidence in both cases. Use the recorded target offline for reinstall and recovery. Require version 1.0.0 or later for the managed Agent and Desktop. Refuse an older owner or clean-restore record before using its installation or data. [ADP-C2, ADP-C3]

### Native inventory signing

Qualification requires a protected signer outside pull-request execution. An empty `packaging/release-keys.json` blocks candidate assembly. The release maintainer provisions a reviewed public key there before freezing the head. Map the lowercase SHA-256 of the exact LF-terminated public PEM bytes to the PEM string. Never put a private key in the repository, CI variables, candidate job or build environment.

From a clean detached checkout of the frozen head, generate an unsigned inventory with `python3 tools/build-managed-tools.py /new/tools /new/inventory` in an existing empty private work directory. In a separate trusted context independently compare the project, version, full head SHA, service digest and complete sorted path and SHA-256 map against the reviewed source and approved file list. Reject extra or missing entries. Check compact sorted-key JSON with no final newline. The protected operator signs those exact verified bytes with RSA SHA-256 (OpenSSL dgst) only after this comparison. Never run checkout code in the signing context or sign arbitrary build output.

Set public repository variables `HCM_SIGNER` to the pin and `HCM_SIGNATURE` to single-line base64 of that signature. Both native builds verify the signature before assembling payloads. Compare the extracted verifier and inventory from all architectures with the approved pair. Retain the checksum-bound payloads for acceptance and publish only those bytes. Replace stale variables after a head change. Install a verified package containing the new pin before changing signers. Keep valid previous pins and versioned proofs for recovery. Remove revoked pins via a verified replacement and obtain reverified matching recovery material before using affected tools.

A pull request from `devel` to `main` builds native candidates for each architecture and checks the internal ZIP. It uploads the candidate packages and `NATIVE-SHA256SUMS`. Use disposable infrastructure for installation and vendor tests. Record platform gaps separately from synthetic test results.

Record owner acceptance against the exact PR head and SHA-256 of `NATIVE-SHA256SUMS`. Set the approved stable version and include the approved licence before qualifying those bytes. Requalify affected checks after any candidate change. The repository owner can dispatch **Candidate and release** from the accepted merge on `main` with its PR number, successful candidate run ID, head and checksums digest. The workflow compares the merged internal ZIP byte for byte and verifies the helper, managed tools evidence and the accepted native artifacts. GitHub Releases contains the DEBs, EXEs, existing provider helper and checksums. The ZIP stays internal.


See the [isolation matrix](docs/owner-validation.md#isolated-cloud-and-local-hermes-v3) for owner validation.

## Managed evidence and changes

Routine actions use one click. Destructive actions open a warning and require a second click. Bind the state shown to the exact approved action, and verify it again before changing anything. Dispatch binds the installation, role, profile identities and both environment runs. The service checks the policy, quiesces both roles, records the change and verifies the allowed file delta. Portable restore and removal start with empty dispatch lists. [ADP-R1, ADP-R2, ADP-C3]

Status inspects protected profile bindings, Imports and copy generations through directory descriptors. Copy freshness is separate from directory evidence. Only a byte match against the compiled current hint exposes its value. The report projects fixed descriptions and bounded fields from the existing private operation records and a separate current status read. No activity database or automatic retry is needed.

Provider startup is independent of assignment. The protected service handles system units, the owner handles user units and the paired helper confirms ordinary Windows sign-in changes. No vendor job runs in a normal phase gate. See [test selection](tests/README.md) and [owner validation](docs/owner-validation.md).
