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

const KINDS = { solar: "sun", battery: "battery", grid: "grid" };
let shownDay = null; // the day on the chart
let pickedHour = null; // the hour whose values the legend shows
const kwh = (value, digits) => `${value.toFixed(digits)} kWh`;

// Energy each source gave the house that day, scaled so it adds up to the measured total.
function daySplit(day) {
  const sums = { sun: 0, battery: 0, grid: 0 };
  for (const hour of day.hours) if (hour) for (const kind in sums) sums[kind] += Math.max(0, hour[kind]);
  const all = sums.sun + sums.battery + sums.grid;
  for (const kind in sums) sums[kind] = all ? (sums[kind] / all) * day.house_kwh : 0;
  return sums;
}

function showHeader() {
  const day = shownDay;
  if (!day) return;
  const hour = pickedHour === null ? null : day.hours[pickedHour];
  const name = selected === null ? "Today" : LONG.format(asDate(day.date));
  setText("day-name", name);
  setText("legend-name", hour ? hourName(pickedHour) : "Whole day");
  const split = hour ? { sun: hour.sun / 1000, battery: hour.battery / 1000, grid: hour.grid / 1000 } : daySplit(day);
  const digits = hour ? 2 : 1;
  setText("day-total", kwh(day.house_kwh, 1));
  for (const item of $("day-legend").children) {
    const value = Math.max(0, split[KINDS[item.dataset.kind]]);
    item.querySelector("b").textContent = kwh(value, digits);
    item.classList.toggle("zero", value < 0.005);
  }
}

function showDay(day) {
  shownDay = day;
  setText("solar-day", kwh(day.solar_kwh, 1));
  showHeader();

  const total = (hour) => (hour ? hour.sun + hour.battery + hour.grid : 0);
  const top = Math.max(200, Math.ceil(Math.max(...day.hours.map(total)) / 100) * 100);
  const chart = [
    shape("path", { class: "scale", d: "M0 10H350" }),
    shape("text", { x: 350, y: 24, "text-anchor": "end" }, `${(top / 1000).toFixed(1)} kWh per hour`),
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
    const label = `${hourName(index)}: ${["sun", "battery", "grid"].filter((kind) => hour[kind] > 0).map((kind) => kwh(hour[kind] / 1000, 2).replace(/^/, `${kind} `)).join(", ") || "0 kWh"}`;
    const hit = shape("rect", { class: "hit", x: x - 1.7, y: 0, width: 14.4, height: 164, tabindex: 0, role: "button", "aria-label": label });
    const pick = () => {
      pickedHour = pickedHour === index ? null : index; // a second tap goes back to the whole day
      for (const other of $("chart").querySelectorAll("g[data-hour]")) other.classList.toggle("dimmed", pickedHour !== null && other !== group);
      showHeader();
    };
    hit.addEventListener("click", pick);
    hit.addEventListener("keydown", (event) => (event.key === "Enter" || event.key === " ") && (event.preventDefault(), pick()));
    group.append(hit);
    chart.push(group);
  });
  for (const hour of [0, 6, 12, 18]) chart.push(shape("text", { x: hour * 14.4 + 1.5, y: 180 }, hourName(hour)));
  const keep = pickedHour;
  pickedHour = null;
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

async function load(path, date) {
  const query = new URLSearchParams({ device });
  if (date) query.set("date", date);
  const reply = await fetch(`${path}?${query}`, { cache: "no-store", signal: AbortSignal.timeout(12000) });
  if (!reply.ok) throw new Error(reply.status);
  return reply.json();
}

let selected = null; // null: today, live; otherwise a past date "YYYY-MM-DD"
let week = [];
const WEEKDAY = new Intl.DateTimeFormat("en", { weekday: "short", timeZone: "UTC" });
const LONG = new Intl.DateTimeFormat("en", { weekday: "long", month: "short", day: "numeric", timeZone: "UTC" });
const asDate = (text) => new Date(`${text}T00:00:00Z`);

function showWeek() {
  const today = week[week.length - 1]?.date;
  const top = Math.max(1, ...week.map((day) => day.house_kwh));
  $("days").replaceChildren(
    ...week.map((day) => {
      const button = document.createElement("button");
      button.type = "button";
      const isToday = day.date === today;
      button.setAttribute("aria-pressed", String((selected ?? today) === day.date));
      button.setAttribute("aria-label", `${isToday ? "Today" : LONG.format(asDate(day.date))}: house ${day.house_kwh.toFixed(1)} kWh`);
      const pair = document.createElement("span");
      pair.className = "pair";
      const bar = document.createElement("span");
      bar.style.height = `${(72 * day.house_kwh) / top}px`;
      pair.append(bar);
      const name = document.createElement("span");
      name.textContent = isToday ? "Today" : WEEKDAY.format(asDate(day.date));
      const number = document.createElement("b");
      number.textContent = String(asDate(day.date).getUTCDate());
      button.append(pair, name, number);
      button.addEventListener("click", () => pickDay(isToday ? null : day.date));
      return button;
    }),
  );
}

async function pickDay(date) {
  selected = date;
  showWeek();
  $("back").classList.toggle("off", date === null);
  $("chart").replaceChildren();
  pickedHour = null;
  shownDay = null;
  setText("day-total", "\u2013");
  for (const item of $("day-legend").children) { item.querySelector("b").textContent = "\u2013"; item.classList.remove("zero"); }
  const asked = device;
  try {
    const day = await load("/api/day", date);
    // Another tap or another inverter may have come first.
    if (asked !== device || selected !== date) return;
    showDay(day);
  } catch {
    // The age at the top already reports a lost connection.
  }
  $("day-name").scrollIntoView({ behavior: "smooth", block: "start" });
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
    week = await load("/api/days");
    if (asked !== device) return;
    showWeek();
    if (selected !== null) return; // past days do not change
    const day = await load("/api/day");
    if (asked === device && selected === null) showDay(day);
  } catch {
    // The age at the top already reports a lost connection.
  }
}

function choose(name) {
  device = name;
  selected = null;
  $("back").classList.add("off");
  reading = null;
  failed = false;
  try { localStorage.setItem("device", name); } catch { /* private mode */ }
  for (const button of $("devices").children) button.setAttribute("aria-pressed", String(button.textContent === name));
  setText("title", "Loading");
  setText("subtitle", "\u00a0");
  $("app").dataset.state = "loading";
  $("chart").replaceChildren();
  pickedHour = null;
  for (const id of ["solar", "grid", "battery", "house", "volts", "solar-day", "day-total"]) setText(id, "\u2013");
  shownDay = null;
  for (const item of $("day-legend").children) { item.querySelector("b").textContent = "\u2013"; item.classList.remove("zero"); }
  for (const id of ["grid-note", "battery-note", "solar-note", "limit"]) setText(id, "\u00a0");
  setText("charge", "Battery");
  for (const id of ["panels", "pole", "window"]) $(id).classList.remove("on");
  setText("day-name", "Today");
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

$("back").addEventListener("click", () => pickDay(null));
start();
