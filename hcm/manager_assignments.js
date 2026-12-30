function createAssignmentEditor() {
  "use strict";
  let draftReview, draftRoles = {}, previous = [], advice = "";
  const identity = row => JSON.stringify([row.id, row.product, row.windows, row.port, row.role,
    row.pending, row.restarted, row.listening, row.historyIncomplete, row.connectionIssue]);
  const label = role => role[0].toUpperCase() + role.slice(1);
  const ollamaCloud = "If cloud is enabled, approving Local disables it for all clients of this account. The setting stays after withdrawal.";
  const restart = "Access stays closed. Restart the listed servers and workers, then rescan to finish the review.";
  const waits = (row, role) => (row.product || "LM Studio") !== "LM Studio" &&
    role !== "neither" && !(row.restarted && row.role === role);
  const changesAccess = "Change access to the selected servers. Both gateways will be stopped.";
  const warnings = ["File access pauses while the protected service restarts. Review affected choices in Hermes.",
    "Approval covers all eligible models, including later additions. Enter credentials only in the terminal."];
  function review(boundary, changes) {
    const rows = new Map((boundary?.localServers || []).map(row => [row.id, row]));
    const settings = [];
    let awaitRestart = false, grants = false;
    for (const id of Object.keys(changes).sort()) {
      const row = rows.get(id);
      const next = changes[id];
      if (!row || (row.role === next && !row.restarted) || (next !== "neither" && !row.listening)) return;
      const product = row.product || "LM Studio";
      if (product === "LM Studio" && next === "cloud") return;
      const host = row.windows ? "Windows" : "Ubuntu";
      const before = row.pending ? "Pending restart" : label(row.role);
      settings.push(`${product} on ${host} · http://127.0.0.1:${row.port}/v1 · ${before} → ${label(next)}`);
      if (waits(row, next)) {
        awaitRestart = true;
        if (product === "Ollama" && next === "local") settings.push(ollamaCloud);
      } else if (next !== "neither") grants = true;
    }
    if (awaitRestart) settings.push(restart);
    const stop = boundary?.serverStop;
    if (stop) settings.push(`Stop ${label(stop.role)} Hermes, its sessions and ${stop.workers} active Kanban tasks.`);
    return {effect: changesAccess, settings, warnings, awaitRestart, mixed: grants && awaitRestart};
  }
  let startupOpen = false, helpOpen = false, snapshot, sequence = 0;
  function startup(ui) {
    const {api, data, available, paint, button, desc, line, changeStartup} = ui;
    const toggle = (label, action, selector) => button(label, () => {
      action();
      paint();
      document.querySelector(selector + " button")?.focus();
    });
    const inspect = async () => {
      const generation = ++sequence;
      snapshot = null;
      paint();
      try {
        const report = await api("models/startup");
        if (generation === sequence) snapshot = report;
      } catch {
        if (generation === sequence) snapshot = {error: true};
      }
      if (generation === sequence) paint();
    };
    let html = '<div data-provider-startup>' + line("Advanced", "Provider startup") +
      toggle(startupOpen ? "Close provider startup" : "Provider startup", () => {
        startupOpen = !startupOpen;
        snapshot = undefined;
        helpOpen = false;
        sequence++;
      }, "[data-provider-startup]");
    if (!startupOpen) return html + "</div>";
    html += desc("Startup changes apply at the next event. The server can run while HCM is closed. No server starts or stops now. Assignments stay unchanged.") +
      '<div data-startup-help>' + line("LM Studio", "Configure in LM Studio") +
      toggle(helpOpen ? "Close startup help" : "How to enable startup", () => {
        helpOpen = !helpOpen;
      }, "[data-startup-help]");
    if (helpOpen) html += desc("Open Settings (Ctrl+,) in LM Studio. Enable running the LLM server on login. Check that LM Link is disabled.") +
      desc("In Developer, leave Serve on Local Network off. Require Authentication is optional. If enabled, enter the key only in the private terminal when asked.") +
      desc("Turn on Just in Time Model Loading to load on request. Set idle unload to free memory. Start the server so LM Studio can restore its running state at sign-in. Check the tray after login. Sign-in happens after boot.") +
      desc("Return here and rescan servers. Detection alone cannot confirm a working route.");
    html += "</div>" + button("Check startup settings", inspect, "scan");
    const report = snapshot;
    if (report === null) html += desc("Checking startup settings…");
    if (report?.error) html += desc("Check the installed service and try again.");
    if (report?.rows) {
      if (data.platform?.includes("WSL2") && !report.paired)
        html += desc("Pair the Windows helper again to check Windows sign-in settings.");
      if (!report.rows.length)
        html += desc("Start Ollama or llama.cpp on loopback outside HCM, then check startup settings again.");
      for (const row of report.rows) {
        const event = row.host === "windows" ? "At sign-in" : row.host === "user" ? "At user manager start" :
          row.host === "system" ? (data.platform?.includes("WSL2") ? "At WSL distribution start" : "At system boot") : "Ubuntu";
        const label = row.product + " · " + row.port;
        const known = typeof row.enabled === "boolean";
        html += line(label, event) +
          line("Startup", known ? row.enabled ? "On · Scheduled" : "Off" : "Unknown or externally managed") +
          line("Server", row.listening ? "Running · Listening" : row.running ? "Running · Check listener" : "No confirmed listener") +
          line("Assignment", (row.pending ? "Pending · " : "") + row.role) +
          line("Serving", row.active && known ? row.mode === "single" ? "Active · Single model" : "Ready on request" : "Readiness unknown");
        if (!known) {
          html += desc(row.host === "windows" ? "Check the paired window, provider program and Windows startup policy." :
            "Check the active user manager, service ownership and overrides. Use a loopback server without command-line secrets.");
          continue;
        }
        if (row.mode === "single") html += desc("This model normally loads at startup and occupies memory until the server stops.");
        const current = () => available() && data.serviceVersion === "current" && report === snapshot;
        if (!current()) continue;
        const title = (row.enabled ? "Turn off startup" : "Turn on startup") + " · " + label;
        const enable = !row.enabled;
        const verb = enable ? "Enable " : "Disable ";
        const single = enable && row.mode === "single";
        if (row.host === "user") {
          const effect = verb + row.product.toLowerCase() + " on port " + row.port +
            " at user manager startup. This only changes future starts. The server can run while HCM is closed. Running servers and assignments stay unchanged." +
            (single ? " The model normally loads at startup and occupies memory until the server stops." : "");
          html += desc(effect) + changeStartup(title, {action: "provider-startup", server: row.server,
            enable, reference: row.reference}, current, plan => plan.effect === effect, "maintenance");
        } else {
          const system = row.host === "system";
          if (!system && row.host !== "windows") continue;
          const target = (system ? "Ubuntu " : "Windows ") + row.product + " on port " + row.port;
          const effect = verb + target + (system ? " at Ubuntu boot or WSL distribution start." :
            " at sign-in. Confirm in the paired Windows window.");
          const expected = ["Running servers and assignments stay unchanged. Enabled servers can run while HCM is closed."];
          if (single) expected.push("This model normally loads at startup and occupies memory until the server stops.");
          html += desc(effect) + changeStartup(title, {operation: row.host + "-startup", reference: row.reference,
            assignments: {[system ? row.unit : row.server]: enable}}, current,
          plan => plan.effect === effect && plan.target === target && JSON.stringify(plan.settings) === JSON.stringify([effect]) &&
            JSON.stringify(plan.warnings) === JSON.stringify(expected), "managed");
        }
      }
    }
    return html + "</div>";
  }
  function render(ui) {
    const {data, boundary, available, currentReview, desc, line, button, copy,
      esc, paint, actions, managed, refresh} = ui;
    const ref = boundary.serverReview;
    if (!ui.exit && draftReview !== ref) draftRoles = {};
    if (ui.exit && Object.keys(draftRoles).length) {
      const dropped = [];
      for (const id of Object.keys(draftRoles)) {
        const before = previous.find(row => row.id === id);
        const now = boundary.localServers.find(row => row.id === id);
        if (!before || !now || !ref || identity(before) !== identity(now)) {
          dropped.push(before ? (before.product || "LM Studio") + " on port " + before.port : id);
          delete draftRoles[id];
        }
      }
      if (dropped.length) advice = "Discarded changed or unavailable selections: " + dropped.join(", ") + ". Review again.";
      else if (draftReview !== ref) advice = "Server evidence changed. Review the remaining choices again.";
    }
    draftReview = ref;
    if (ui.exit) previous = boundary.localServers.map(row => ({ ...row }));
    const current = () => available() && data.serviceVersion === "current" &&
      typeof ref === "string" && /^[a-f0-9]{64}$/.test(ref) && currentReview() === ref &&
      ["local", "cloud"].every((role) => {
        const row = boundary.environments?.find((item) => item.environment === role);
        return row && row.running === (boundary.serverStop?.role === role) && !row.paused;
      });
    let html = desc(
      "Local Hermes works offline. Cloud Hermes has internet access. Only Local can use LM Studio. Approval covers every eligible model on a server, including later additions. Choose the server and model in Hermes.",
    ) + desc(
      "Disable LM Link first. If you turn it on later, prompts could reach other devices for up to two minutes. HCM keeps server tokens outside Hermes. Servers may log requests. Without authentication, other users on this computer may have access.",
    );
    if (boundary.localServers.length)
      html += desc("Hermes may not detect the context window. Check it in the server app and set a matching context budget in Hermes. HCM blocks per-request Ollama options such as num_ctx.");
    if (!current()) html += desc("Check the service and any paused gateway, then rescan before changing access.");
    else if (boundary.serverStop)
      html += desc(`Applying changes stops ${boundary.serverStop.role === "cloud" ? "Cloud" : "Local"} Hermes, its sessions and ${boundary.serverStop.workers} active Kanban tasks. Relaunch manually.`);
    const recheck = "Withdraw the affected assignment or pending move. Stop both environments. Pair the updated helper on this PC and recheck before and after choosing Restart in Windows.";
    if (boundary.windowsRecheck) html += desc("Prior Windows use needs a recheck. " + recheck);
    if (!boundary.localServers.length)
      html += desc("No eligible server found. Start a server on loopback and rescan.");
    for (const row of boundary.localServers) {
      const base = `http://127.0.0.1:${row.port}/v1`;
      const product = row.product || "LM Studio";
      const saved = !row.pending && row.role !== "neither";
      const changed = draftRoles[row.id];
      const select = (role, title) => button(title, () => {
        if (role) draftRoles[row.id] = role;
        else delete draftRoles[row.id];
        paint();
      }, "", "", title + " " + row.id);
      html += line(product + " · " + (row.windows ? "Windows" : "Ubuntu"), row.listening ? "Listening" : "Unavailable") +
        `<code>${esc(base)}</code>` +
        (saved ? button("Copy address", (el) => copy(el, base), "copy", "", "copy " + row.id) : "") +
        line("Assignment", (row.pending ? "Pending restart · " : "") + label(row.role) + (changed ? " → " + label(changed) : "")) +
        line("Access", (row.active ? "Active" : "Closed") + " · Model activity " + (row.active && row.modelActivity || "unknown"));
      if (row.pending)
        html += desc(row.restarted ? "The previous processes exited. Review access again." :
          "Restart the server and its workers outside HCM, then rescan. Withdrawing leaves any Ollama cloud change in place.");
      else if (row.connectionIssue === "link")
        html += desc("HCM could not verify LM Link. Disable LM Link, check the CLI and relaunch Hermes.");
      else if (row.connectionIssue === "check")
        html += desc("HCM could not verify this connection. Check the server and pairing, then relaunch Hermes to reconnect.");
      else if (!row.listening) html += desc("Start the saved server and rescan, or withdraw it while offline.");
      if (row.windows && row.historyIncomplete)
        html += desc("Windows worker history is incomplete. Recheck before moving this server. " + recheck);
      if (product === "LM Studio") html += desc("Cloud access is unavailable for LM Studio.");
      if (product === "Ollama")
        html += desc(row.windows ? "Use ollama serve. Local requires Ollama cloud disabled. Confirm any account change in the paired window." : "Set OLLAMA_KV_CACHE_DISK_SIZE=0 before starting Ollama. Local also requires Ollama cloud disabled.");
      if (product === "Ollama" && changed === "local" && waits(row, changed)) html += desc(ollamaCloud);
      if (product === "llama.cpp")
        html += desc("Use a local GGUF file or start an offline router with --offline and --models-dir.");
      if (!current()) continue;
      if (changed) html += select(null, "Undo change");
      else {
        if (row.listening && !row.pending) {
          if (row.role !== "local") html += select("local", "Choose Local");
          if (product !== "LM Studio" && row.role !== "cloud") html += select("cloud", "Choose Cloud");
        }
        if (row.pending && row.restarted) html += select(row.role, "Finish review");
        if (saved || row.pending) html += select("neither", "Choose Neither");
      }
    }
    const planned = review(boundary, draftRoles);
    const ready = () => current() && planned && !planned.mixed && Object.keys(draftRoles).length;
    const effects = ready() ? desc(changesAccess) + warnings.map(desc).join("") +
      (planned.awaitRestart ? desc(restart) : "") : planned?.mixed ? desc("Review restarts separately from new access.") : "";
    const options = { current, direct: true, requireDirect: true };
    if (ui.exit) {
      const apply = ready()
        ? managed("Save server assignments", "assign-servers", { reference: ref, assignments: { ...draftRoles } }, options, "hc-primary")
        : '<button class="hc-btn hc-primary" disabled>Save server assignments</button>';
      return html + button("Rescan servers", () => { snapshot = undefined; sequence++; return refresh(); }, "scan") +
        startup(ui) + (advice ? desc(advice) : "") + effects + ui.footer(apply);
    }
    if (ready())
      html += effects + actions(managed("Save server assignments", "assign-servers",
        { reference: ref, assignments: { ...draftRoles } },
        options,
        "hc-primary"),
        button("Discard changes", () => { draftRoles = {}; paint(); }));
    return html + button("Rescan servers", () => { snapshot = undefined; sequence++; return refresh(); }, "scan") + startup(ui);
  }
  function applied(plan) {
    if (plan.action === "provider-startup" || ["system-startup", "windows-startup"].includes(plan.operation)) {
      sequence++;
      snapshot = undefined;
    }
  }
  return { render, applied, review, hasDraft: () => Object.keys(draftRoles).length > 0,
    reset() { previous = []; advice = ""; draftRoles = {}; snapshot = undefined; sequence++; } };
}
