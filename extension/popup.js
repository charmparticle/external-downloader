"use strict";

const $ = (id) => document.getElementById(id);

function fmtBytes(n) {
  if (!n) return "0 B";
  const u = ["B", "KB", "MB", "GB", "TB"];
  const i = Math.min(Math.floor(Math.log(n) / Math.log(1024)), u.length - 1);
  return `${(n / 1024 ** i).toFixed(i ? 1 : 0)} ${u[i]}`;
}

function fmtEta(eta) {
  // curl gives H:MM:SS (drop a leading "0:"); wget and aria2c give e.g. 1m30s.
  return eta ? eta.replace(/^0:/, "") : "";
}

let engines = {};

function metaText(j) {
  switch (j.status) {
    case "active": {
      const parts = [j.total ? `${fmtBytes(j.received)} of ${fmtBytes(j.total)}` : fmtBytes(j.received)];
      if (j.speed) parts.push(`${fmtBytes(j.speed)}/s`);
      if (j.eta) parts.push(`${fmtEta(j.eta)} left`);
      return parts.join(" · ");
    }
    case "done": return `Done · ${fmtBytes(j.received)}`;
    case "sent": return `Sent to ${engines[j.engine] || j.engine}`;
    case "cancelled": return "Cancelled";
    default: return j.error || "Failed";
  }
}

function render(state) {
  $("enabled").checked = state.enabled;
  engines = state.engines;
  const sel = $("engine");
  if (sel.options.length === 0) {
    for (const [value, label] of Object.entries(engines)) sel.append(new Option(label, value));
  }
  if (document.activeElement !== sel) sel.value = state.engine;
  const list = $("list");
  list.textContent = "";
  if (!state.jobs.length) {
    const d = document.createElement("div");
    d.className = "empty";
    d.textContent = "No downloads yet.";
    list.append(d);
    return;
  }
  for (const j of state.jobs) {
    const row = document.createElement("div");
    row.className = `job ${j.status}`;

    const top = document.createElement("div");
    top.className = "top";
    const name = document.createElement("span");
    name.className = "name";
    name.textContent = j.name;
    name.title = `${j.path || j.url}\n(${engines[j.engine] || j.engine})`;
    top.append(name);

    if (j.status === "active") {
      top.append(button("Cancel", () => browser.runtime.sendMessage({ type: "cancel", id: j.id })));
    } else if (j.status === "done" && j.path) {
      top.append(button("Show in folder", () => browser.runtime.sendMessage({ type: "reveal", path: j.path })));
    }

    const track = document.createElement("div");
    track.className = "track";
    const indeterminate = j.status === "active" && j.percent == null;
    if (indeterminate) track.classList.add("indeterminate");
    const fill = document.createElement("div");
    fill.className = "fill";
    fill.style.width = `${j.status === "active" ? j.percent || 0 : 100}%`;
    track.append(fill);

    const meta = document.createElement("div");
    meta.className = "meta";
    meta.textContent = (j.status === "active" && j.percent != null ? `${j.percent}% · ` : "") + metaText(j);

    row.append(top, track, meta);
    list.append(row);
  }
}

function button(label, onClick) {
  const b = document.createElement("button");
  b.textContent = label;
  b.addEventListener("click", onClick);
  return b;
}

async function refresh() {
  render(await browser.runtime.sendMessage({ type: "getState" }));
}

$("engine").addEventListener("change", (e) =>
  browser.runtime.sendMessage({ type: "setEngine", engine: e.target.value }).then(refresh));
$("enabled").addEventListener("change", () => browser.runtime.sendMessage({ type: "toggle" }).then(refresh));
$("clear").addEventListener("click", () => browser.runtime.sendMessage({ type: "clearFinished" }).then(refresh));
$("settings").addEventListener("click", () => { browser.runtime.openOptionsPage(); window.close(); });

refresh();
setInterval(refresh, 500);
