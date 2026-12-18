"use strict";

const NOW_MS = 5000;
const DAY_MS = 60000;
const LATE_S = { usb: 60, cloud: 300 };
const DOWN_S = 1800;
const HOT_C = 70;
const RESTING_W = 50;
const SUN_W = 20;

const $ = (id) => document.getElementById(id);
const SVG = "http://www.w3.org/2000/svg";
const TITLES = {
  sun: "Running on sun",
  sun_battery: "Running on sun and battery",
  sun_grid: "Running on sun and grid",
  battery: "Running on battery",
  grid: "Running on grid",
  off: "No power to the house",
};

let device = null;
let reading = null; // last answer and when it arrived
let failed = false;

function setText(id, text) {
  if ($(id).textContent !== text) $(id).textContent = text;
}

function setPower(id, watts) {
  const large = Math.abs(watts) >= 1000;
  const unit = document.createElement("small");
  unit.textContent = large ? "kW" : "W";
  $(id).replaceChildren(large ? (Math.abs(watts) / 1000).toFixed(2) : String(Math.abs(watts)), unit);
}

function subtitle(now) {
  const charging = now.battery_w < -RESTING_W;
  switch (now.state) {
    case "sun":
      return charging ? "Spare power is charging the battery" : "Nothing from the grid";
    case "sun_battery":
    case "battery":
      return "Nothing from the grid";
    case "sun_grid":
      return `The sun covers ${Math.round((100 * (now.house_w - Math.min(now.grid_w, now.house_w))) / now.house_w)}% of the house`;
    case "grid":
      if (charging) return "The sun is charging the battery first";
      return now.solar_w < SUN_W ? "No sun right now" : "";
    default:
      return "The inverter is not supplying power";
  }
}

function toggle(id, visible) {
  $(id).classList.toggle("off", !visible);
}

function show(now) {
  $("app").dataset.state = now.state;
  setText("title", TITLES[now.state]);
  setText("subtitle", subtitle(now) || "\u00a0");
  setPower("solar", now.solar_w);
  setPower("grid", now.grid_w);
  setPower("battery", now.battery_w);
  setPower("house", now.house_w);

  const sunny = now.solar_w >= SUN_W;
  const charging = now.battery_w < -RESTING_W;
  const supplying = now.battery_w > RESTING_W;
  const fromGrid = now.grid_w > 0;
  setText("grid-note", fromGrid ? "Supplying" : "Not in use");
  setText("solar-note", sunny ? "Producing" : "No sun");
  setText("battery-note", charging ? "Charging" : supplying ? "Supplying" : "Resting");

  toggle("sun", sunny);
  toggle("moon", !sunny);
  $("panels").classList.toggle("on", sunny);
  $("pole").classList.toggle("on", fromGrid);
  toggle("idle-wire", !fromGrid);
  $("window").classList.toggle("on", now.house_w > 0);
  toggle("flow-solar", sunny);
  toggle("flow-grid", fromGrid);
  toggle("flow-house", now.house_w > 0);
  toggle("flow-battery", charging || supplying);
  $("flow-battery").classList.toggle("back", charging);

  const known = now.soc_percent !== null;
  const level = known ? now.soc_percent : 0;
  toggle("cell-level", known);
  const height = Math.max(4, 0.58 * level);
  $("cell-level").setAttribute("height", height);
  $("cell-level").setAttribute("y", 236 - height);
  setText("charge", known ? `Battery ${now.soc_percent}%` : "Battery");
  setText("volts", now.battery_v === null ? "\u2013" : `${now.battery_v.toFixed(1)} V`);
  $("bar").classList.toggle("off", !known);
  $("bar-fill").style.width = `${level}%`;
  // Some inverters only report the limit below which they move to the grid.
  const back = now.state === "grid" && now.limit_high_v !== null;
  const limit = back ? now.limit_high_v : now.limit_low_v;
  setText(
    "limit",
    limit !== null
      ? `${back ? "Takes over again at" : "Switches to the grid at"} ${limit.toFixed(1)} V`
      : known ? "Switch limits are not available" : "This inverter does not report its charge level",
  );
  showDetails(now);
}

function showDetails(now) {
  const items = [];
  const add = (name, value, hot) => items.push([name, value, hot]);
  if (now.line1_w !== null) add("House line 1", `${now.line1_w} W`);
  if (now.line2_w !== null) add("House line 2", `${now.line2_w} W`);
  for (const [key, name] of [["solar", "Solar stage"], ["inverter", "Inverter stage"], ["transformer", "Transformer"]]) {
    const value = now.temperatures[key];
    if (value !== null) add(name, `${value} \u00b0C`, value >= HOT_C);
  }
  add("Data source", now.source === "usb" ? "USB, every 10 s" : "DessMonitor cloud");
  $("details").replaceChildren(
    ...items.flatMap(([name, value, hot]) => {
      const term = document.createElement("dt");
      const detail = document.createElement("dd");
      term.textContent = name;
      detail.textContent = value;
      if (hot) detail.className = "hot";
      return [term, detail];
    }),
  );
}

function shape(name, attributes, text) {
  const node = document.createElementNS(SVG, name);
  for (const [key, value] of Object.entries(attributes)) node.setAttribute(key, value);
  if (text) node.textContent = text;
  return node;
}

const hourName = (hour) => `${hour % 12 || 12} ${hour < 12 ? "am" : "pm"}`;

function showDay(day) {
  setText("solar-day", `${day.solar_kwh.toFixed(1)} kWh`);
  setText("house-day", `${day.house_kwh.toFixed(1)} kWh`);
  setText("grid-day", `${day.grid_kwh.toFixed(1)} kWh`);
  setText("day-title", day.grid_kwh < 0.05 ? "The inverter used no grid power today" : `The inverter took ${day.grid_kwh.toFixed(1)} kWh from the grid today`);

  const total = (hour) => (hour ? hour.sun + hour.battery + hour.grid : 0);
  const top = Math.max(200, Math.ceil(Math.max(...day.hours.map(total)) / 100) * 100);
  const chart = [
    shape("path", { class: "scale", d: "M0 10H350" }),
    shape("text", { x: 350, y: 24, "text-anchor": "end" }, top >= 1000 ? `${top / 1000} kW` : `${top} W`),
  ];
  day.hours.forEach((hour, index) => {
    const x = index * 14.4 + 1.5;
    const group = shape("g", { "data-hour": index });
    if (!hour) {
      group.append(shape("rect", { class: "empty", x, y: 156, width: 11, height: 4, rx: 2 }));
      chart.push(group);
      return;
    }
    let y = 160;
    const parts = ["battery", "sun", "grid"].filter((kind) => (hour[kind] * 150) / top >= 1);
    parts.forEach((kind, position) => {
      const gap = position ? 2 : 0;
      const height = Math.max(1, (hour[kind] * 150) / top - gap);
      y -= height + gap;
      group.append(shape("rect", { class: kind, x, y, width: 11, height, rx: Math.min(3, height / 2) }));
    });
    const label = `${hourName(index)}: ${["sun", "battery", "grid"].filter((kind) => hour[kind] > 0).map((kind) => `${kind} ${hour[kind]} W`).join(", ") || "0 W"}`;
    const hit = shape("rect", { class: "hit", x: x - 1.7, y: 0, width: 14.4, height: 164, tabindex: 0, role: "button", "aria-label": label });
    const pick = () => {
      setText("bar-detail", label);
      for (const other of $("chart").querySelectorAll("g[data-hour]")) other.classList.toggle("dimmed", other !== group);
    };
    hit.addEventListener("click", pick);
    hit.addEventListener("focus", pick);
    group.append(hit);
    chart.push(group);
  });
  for (const hour of [0, 6, 12, 18]) chart.push(shape("text", { x: hour * 14.4 + 1.5, y: 180 }, hourName(hour)));
  const picked = $("chart").querySelector("g[data-hour]:not(.dimmed)");
  const keep = $("chart").querySelector(".dimmed") && picked ? Number(picked.dataset.hour) : null;
  $("chart").replaceChildren(...chart);
  if (keep !== null) $("chart").querySelector(`g[data-hour="${keep}"] .hit`)?.dispatchEvent(new Event("click"));
}

function ago(seconds) {
  if (seconds < 60) return `${seconds} s ago`;
  if (seconds < 3600) return `${Math.floor(seconds / 60)} min ago`;
  return `${Math.floor(seconds / 3600)} h ago`;
}

function showAge() {
  if (!reading) {
    $("freshness").dataset.level = failed ? "down" : "wait";
    setText("age", failed ? "No connection" : "Connecting");
    return;
  }
  const age = reading.value.age_s + Math.round((Date.now() - reading.at) / 1000);
  const level = failed || age >= DOWN_S ? "down" : age >= LATE_S[reading.value.source] ? "late" : "live";
  $("freshness").dataset.level = level;
  const source = failed ? "Offline" : reading.value.source === "cloud" ? "Cloud" : level === "live" ? "Live" : "Late";
  setText("age", `${source}, ${ago(age)}`);
}

async function load(path) {
  const reply = await fetch(`${path}?device=${encodeURIComponent(device)}`, { cache: "no-store", signal: AbortSignal.timeout(12000) });
  if (!reply.ok) throw new Error(reply.status);
  return reply.json();
}

async function refreshNow() {
  const asked = device;
  try {
    const value = await load("/api/now");
    if (asked !== device) return;
    reading = { value, at: Date.now() };
    failed = false;
    show(value);
  } catch {
    if (asked !== device) return;
    failed = true;
    if (!reading) setText("title", "No data");
  }
  showAge();
}

async function refreshDay() {
  const asked = device;
  try {
    const day = await load("/api/day");
    if (asked === device) showDay(day);
  } catch {
    // The age at the top already reports a lost connection.
  }
}

function choose(name) {
  device = name;
  reading = null;
  failed = false;
  try { localStorage.setItem("device", name); } catch { /* private mode */ }
  for (const button of $("devices").children) button.setAttribute("aria-pressed", String(button.textContent === name));
  setText("title", "Loading");
  setText("subtitle", "\u00a0");
  $("app").dataset.state = "loading";
  $("chart").replaceChildren();
  setText("bar-detail", "Tap a bar to see its values");
  for (const id of ["solar", "grid", "battery", "house", "volts", "solar-day", "house-day", "grid-day"]) setText(id, "\u2013");
  for (const id of ["grid-note", "battery-note", "solar-note", "limit"]) setText(id, "\u00a0");
  setText("charge", "Battery");
  for (const id of ["panels", "pole", "window"]) $(id).classList.remove("on");
  setText("day-title", "Today");
  showAge();
  refreshNow();
  refreshDay();
}

async function start() {
  let names;
  try {
    names = await (await fetch("/api/devices")).json();
  } catch {
    failed = true;
    setText("title", "No data");
    showAge();
    setTimeout(start, NOW_MS);
    return;
  }
  $("devices").replaceChildren(
    ...names.map((name) => {
      const button = document.createElement("button");
      button.type = "button";
      button.textContent = name;
      button.addEventListener("click", () => name !== device && choose(name));
      return button;
    }),
  );
  let saved = null;
  try { saved = localStorage.getItem("device"); } catch { /* private mode */ }
  choose(names.includes(saved) ? saved : names[0]);
  const visible = (action) => () => document.hidden || action();
  setInterval(visible(refreshNow), NOW_MS);
  setInterval(visible(refreshDay), DAY_MS);
  setInterval(visible(showAge), 1000);
  document.addEventListener("visibilitychange", visible(() => { refreshNow(); refreshDay(); }));
}

start();
