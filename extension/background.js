"use strict";

const HOST = "external_downloader";
const ENGINES = {
  curl: "curl",
  wget: "wget",
  aria2c: "aria2c",
  jdownloader: "JDownloader",
};
const DEFAULTS = {
  enabled: true,
  engine: "curl",
  folder: "",          // empty = ~/Downloads (resolved by the native host)
  passCookies: true,   // forward the site's cookies so logged-in downloads work
  extraArgs: { curl: "", wget: "", aria2c: "" }, // per engine, e.g. --limit-rate 5M
  jdPort: 9666,        // JDownloader Click'n'Load port
  jdAutostart: true,   // start in JDownloader right away instead of waiting in LinkGrabber
  notify: true,
};
const MAX_FINISHED = 25; // finished jobs kept in the popup list

let settings = { ...DEFAULTS };

// id -> job { id, engine, name, url, status: active|done|sent|failed|cancelled,
//             received, total, percent, speed, eta, path, error, started, port }
const jobs = new Map();
let nextId = 1;

const engineLabel = (e) => ENGINES[e] || e;

async function loadSettings() {
  const stored = await browser.storage.local.get(DEFAULTS);
  settings = { ...DEFAULTS, ...stored, extraArgs: { ...DEFAULTS.extraArgs, ...stored.extraArgs } };
  if (!ENGINES[settings.engine]) settings.engine = "curl";
  updateBadge();
  updateMenu();
}

function updateMenu() {
  browser.contextMenus.update("external-download-link", {
    title: `Download link with ${engineLabel(settings.engine)}`,
  }).catch(() => { /* menu not created yet */ });
}
browser.storage.onChanged.addListener(loadSettings);
loadSettings();

function updateBadge() {
  const active = [...jobs.values()].filter((j) => j.status === "active");
  let text = "";
  let color = "#0060df";
  if (!settings.enabled) {
    text = "OFF";
    color = "#b00020";
  } else if (active.length === 1 && active[0].percent != null) {
    text = `${active[0].percent}%`;
  } else if (active.length > 0) {
    text = String(active.length);
  }
  browser.browserAction.setBadgeText({ text });
  browser.browserAction.setBadgeBackgroundColor({ color });
  browser.browserAction.setTitle({
    title: `External Downloader (${engineLabel(settings.engine)}): ${settings.enabled ? "ON" : "OFF"}` +
      (active.length ? ` · ${active.length} downloading` : ""),
  });
}

function notify(title, message) {
  if (!settings.notify) return;
  browser.notifications.create({
    type: "basic",
    iconUrl: browser.runtime.getURL("icon.svg"),
    title,
    message: String(message || "").slice(0, 300),
  });
}

function pruneFinished() {
  const finished = [...jobs.values()].filter((j) => j.status !== "active");
  for (const j of finished.slice(0, Math.max(0, finished.length - MAX_FINISHED))) {
    jobs.delete(j.id);
  }
}

async function cookieHeader(url, storeId) {
  const opts = { url };
  if (storeId) opts.storeId = storeId;
  let cookies = [];
  try {
    // firstPartyDomain: null returns cookies even with first-party isolation on.
    cookies = await browser.cookies.getAll({ ...opts, firstPartyDomain: null });
  } catch {
    try { cookies = await browser.cookies.getAll(opts); } catch { /* ignore */ }
  }
  return cookies.map((c) => `${c.name}=${c.value}`).join("; ");
}

async function buildJob({ url, referrer, filename, incognito, cookieStoreId }) {
  const engine = settings.engine;
  return {
    action: "download",
    engine,
    url,
    referrer: referrer || "",
    filename: filename || "",
    folder: settings.folder,
    extraArgs: settings.extraArgs[engine] || "",
    jdPort: settings.jdPort,
    jdAutostart: settings.jdAutostart,
    userAgent: navigator.userAgent,
    cookie: settings.passCookies ? await cookieHeader(url, cookieStoreId) : "",
    incognito: !!incognito,
  };
}

function guessName(url) {
  try {
    const last = new URL(url).pathname.split("/").filter(Boolean).pop();
    return last ? decodeURIComponent(last) : url;
  } catch {
    return url;
  }
}

// Hand a job to the native host, which runs the chosen engine and streams progress back.
function handOff(msg) {
  const label = engineLabel(msg.engine);
  const job = {
    id: nextId++,
    engine: msg.engine,
    name: msg.filename || guessName(msg.url),
    url: msg.url,
    status: "active",
    received: 0,
    total: 0,
    percent: null,
    speed: 0,
    eta: null,
    path: "",
    error: "",
    started: Date.now(),
    port: null,
  };
  jobs.set(job.id, job);
  updateBadge();

  let port;
  try {
    port = browser.runtime.connectNative(HOST);
  } catch (e) {
    jobs.delete(job.id);
    fallback(msg, e.message);
    updateBadge();
    return;
  }
  job.port = port;

  const finish = (status, extra = {}) => {
    Object.assign(job, { status, port: null }, extra);
    try { port.disconnect(); } catch { /* already closed */ }
    pruneFinished();
    updateBadge();
  };

  port.onMessage.addListener((m) => {
    switch (m.type) {
      case "started":
        if (m.name && !/^[a-z]+:\/\//i.test(m.name)) job.name = m.name;
        break;
      case "progress":
        Object.assign(job, {
          received: m.received,
          total: m.total,
          percent: m.percent,
          speed: m.speed,
          eta: m.eta,
        });
        updateBadge();
        break;
      case "done":
        if (m.handedOff) {
          // JDownloader owns it now; we can't follow its progress.
          finish("sent", { path: "" });
          notify(`Sent to ${label}`, job.name);
          break;
        }
        if (m.path) job.name = m.path.split(/[\\/]/).pop();
        if (m.ok) {
          finish("done", { path: m.path, percent: 100, received: job.total || job.received });
          notify("Download complete", m.path);
        } else if (m.cancelled) {
          finish("cancelled", { error: "Cancelled" });
        } else {
          finish("failed", { error: m.error || `${label} exit ${m.code}` });
          notify(`${label} failed (exit ${m.code})`, m.error || job.url);
        }
        break;
      case "error":
        if (m.fallback) {
          // Engine missing or not running: give the download back to Firefox.
          job.status = "fallback";
          jobs.delete(job.id);
          try { port.disconnect(); } catch { /* already closed */ }
          updateBadge();
          fallback(msg, m.error);
          break;
        }
        finish("failed", { error: m.error });
        notify(`${label} error`, m.error);
        break;
    }
  });

  port.onDisconnect.addListener((p) => {
    if (job.status !== "active") return;
    // Host never got going (not installed, crashed): give it back to Firefox.
    if (!job.received) {
      jobs.delete(job.id);
      updateBadge();
      fallback(msg, p.error ? p.error.message : "Native host exited unexpectedly");
    } else {
      Object.assign(job, { status: "failed", port: null, error: "Native host exited unexpectedly" });
      updateBadge();
    }
  });

  port.postMessage(msg);
}

// If the native host is missing/broken, give the download back to Firefox
// rather than silently losing it.
function fallback(msg, reason) {
  notify(`${engineLabel(msg.engine)} unavailable, using Firefox`, reason);
  const opts = { url: msg.url, incognito: msg.incognito };
  if (msg.filename) opts.filename = msg.filename;
  browser.downloads.download(opts).catch((e) => notify("Download failed", e.message));
}

browser.downloads.onCreated.addListener(async (item) => {
  if (!settings.enabled) return;
  if (item.byExtensionId === browser.runtime.id) return; // our own fallback downloads

  const url = item.finalUrl || item.url;
  // blob:, data:, and similar only exist inside the browser; no external tool can fetch them.
  if (!/^(https?|ftp):\/\//i.test(url)) return;

  try { await browser.downloads.cancel(item.id); } catch { /* may already be done */ }
  try { await browser.downloads.erase({ id: item.id }); } catch { /* ignore */ }

  const filename = item.filename ? item.filename.split(/[\\/]/).pop() : "";
  handOff(await buildJob({
    url,
    referrer: item.referrer,
    filename,
    incognito: item.incognito,
    cookieStoreId: item.cookieStoreId,
  }));
});

// Right-click a link -> "Download link with <engine>" (works even when interception is off).
browser.contextMenus.create({
  id: "external-download-link",
  title: `Download link with ${engineLabel(settings.engine)}`,
  contexts: ["link"],
}, updateMenu);
browser.contextMenus.onClicked.addListener(async (info, tab) => {
  if (info.menuItemId !== "external-download-link") return;
  handOff(await buildJob({
    url: info.linkUrl,
    referrer: tab && tab.url,
    filename: "",
    incognito: tab && tab.incognito,
    cookieStoreId: tab && tab.cookieStoreId,
  }));
});

// ---- Popup API ----
function publicJob(j) {
  const { port, ...rest } = j;
  return rest;
}

browser.runtime.onMessage.addListener((m) => {
  switch (m && m.type) {
    case "getState":
      return Promise.resolve({
        enabled: settings.enabled,
        engine: settings.engine,
        engines: ENGINES,
        jobs: [...jobs.values()].reverse().map(publicJob),
      });
    case "toggle":
      return browser.storage.local.set({ enabled: !settings.enabled });
    case "setEngine":
      if (!ENGINES[m.engine]) return Promise.resolve();
      return browser.storage.local.set({ engine: m.engine });
    case "cancel": {
      const j = jobs.get(m.id);
      if (j && j.port) j.port.postMessage({ action: "cancel" });
      return Promise.resolve();
    }
    case "reveal":
      return browser.runtime.sendNativeMessage(HOST, { action: "reveal", path: m.path });
    case "clearFinished":
      for (const [id, j] of jobs) if (j.status !== "active") jobs.delete(id);
      updateBadge();
      return Promise.resolve();
  }
});
