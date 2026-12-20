"use strict";

const DEFAULTS = {
  enabled: true,
  engine: "curl",
  folder: "",
  passCookies: true,
  extraArgs: { curl: "", wget: "", aria2c: "" },
  jdPort: 9666,
  jdAutostart: true,
  notify: true,
};
const ENGINE_INFO = {
  curl: { label: "curl", hint: "Built into macOS, Windows 10+, and most Linux distros.",
          placeholder: "--limit-rate 10M --retry 5" },
  wget: { label: "wget", hint: "Install with your package manager (brew install wget, winget install GNU.Wget2 …).",
          placeholder: "--limit-rate=10m --tries=5" },
  aria2c: { label: "aria2c", hint: "Fast, multi-connection. Install with brew install aria2, apt install aria2, winget install aria2.aria2 …",
            placeholder: "--split=8 --max-connection-per-server=8" },
  jdownloader: { label: "JDownloader", hint: "Links are sent to the running JDownloader 2 app, which then handles them. " +
                 "Progress shows in JDownloader, not in this add-on's popup.", placeholder: "" },
};

const $ = (id) => document.getElementById(id);
const status = (msg, ok) => { $("status").textContent = msg; $("status").className = ok ? "ok" : "bad"; };

let extraArgs = { ...DEFAULTS.extraArgs }; // edited per engine, saved together
let shownEngine = "curl";

function showEngine(engine) {
  // Keep what was typed for the engine we're leaving.
  if (shownEngine in extraArgs) extraArgs[shownEngine] = $("extraArgs").value.trim();
  shownEngine = engine;
  const info = ENGINE_INFO[engine];
  $("engineHint").textContent = info.hint;
  const isJd = engine === "jdownloader";
  $("jdBox").hidden = !isJd;
  $("argsBox").hidden = isJd;
  $("folderHint").firstChild.textContent = isJd
    ? "Leave empty to use JDownloader's own download folder. "
    : "Absolute path or ~/… . Leave empty for ~/Downloads. Created if it doesn't exist.";
  if (!isJd) {
    $("argsEngine").textContent = info.label;
    $("extraArgs").placeholder = info.placeholder;
    $("extraArgs").value = extraArgs[engine] || "";
  }
}

async function load() {
  const s = await browser.storage.local.get(DEFAULTS);
  extraArgs = { ...DEFAULTS.extraArgs, ...s.extraArgs };
  $("enabled").checked = s.enabled;
  $("engine").value = ENGINE_INFO[s.engine] ? s.engine : "curl";
  $("folder").value = s.folder;
  $("passCookies").checked = s.passCookies;
  $("notify").checked = s.notify;
  $("jdPort").value = s.jdPort;
  $("jdAutostart").checked = s.jdAutostart;
  shownEngine = $("engine").value;
  $("extraArgs").value = extraArgs[shownEngine] || "";
  showEngine(shownEngine);
}

$("engine").addEventListener("change", () => showEngine($("engine").value));

function jdPort() {
  const p = parseInt($("jdPort").value, 10);
  return p > 0 && p < 65536 ? p : 9666;
}

$("save").addEventListener("click", async () => {
  if (shownEngine in extraArgs) extraArgs[shownEngine] = $("extraArgs").value.trim();
  await browser.storage.local.set({
    enabled: $("enabled").checked,
    engine: $("engine").value,
    folder: $("folder").value.trim(),
    extraArgs,
    passCookies: $("passCookies").checked,
    jdPort: jdPort(),
    jdAutostart: $("jdAutostart").checked,
    notify: $("notify").checked,
  });
  status("Saved.", true);
});

$("test").addEventListener("click", async () => {
  status("Contacting native host…", true);
  try {
    const r = await browser.runtime.sendNativeMessage("external_downloader", {
      action: "ping",
      folder: $("folder").value.trim(),
      jdPort: jdPort(),
    });
    if (!r.ok) return status(`Host replied with an error:\n${r.error}`, false);
    if (!r.engines) {
      return status("The native host is an older version. Re-run the installer in native-host/ and restart Firefox.", false);
    }
    const chosen = $("engine").value;
    const lines = Object.entries(r.engines).map(([name, e]) =>
      `${e.ok ? "✓" : "✗"} ${ENGINE_INFO[name].label}: ${e.detail}${name === chosen ? "   ← selected" : ""}`);
    lines.push(`Saving to: ${r.folder}`);
    status(`Host OK\n${lines.join("\n")}`, r.engines[chosen] && r.engines[chosen].ok);
  } catch (e) {
    status(`Could not reach native host: ${e.message}\nRun the installer in native-host/ and restart Firefox.`, false);
  }
});

load();
