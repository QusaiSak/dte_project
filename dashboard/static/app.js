"use strict";

const STEP_MS = 10 * 60 * 1000;
const QUIET_AFTER_MS = 15000;
const WATCH_BELOW = 50;
const HOME_KW = 2700 / 8760;
const HOME_KWH_PER_DAY = 2700 / 365;
const COMPONENTS = {
  gearbox: {
    name: "Gearbox", lower: "gearbox",
    about: "The gearbox turns the slow rotor into the fast spin the generator needs.",
  },
  generator_bearing: {
    name: "Generator bearing", lower: "generator bearing",
    about: "The generator bearing lets the generator shaft spin smoothly.",
  },
};
const STATES = {
  producing: { word: "Making electricity", color: "--producing" },
  idle: { word: "Waiting for wind", color: "--idle" },
  curtailed: { word: "Held back on purpose", color: "--curtailed" },
  stopped: { word: "Switched off", color: "--stopped" },
  fault: { word: "Broken down", color: "--fault" },
  "no data": { word: "No signal", color: "--nodata" },
};
const SIGNALS = {
  wind_speed: "wind sensor",
  power: "power meter",
  rotor_speed: "rotor speed sensor",
  pitch_angle: "blade angle sensor",
  nacelle_direction: "direction sensor",
  gear_oil_temp: "gearbox thermometer",
  gen_bearing_temp: "bearing thermometer",
  ambient_temp: "outside thermometer",
};
const LEVELS = { alarm: "Too hot", watch: "Getting warm", healthy: "Normal", none: "Not checked" };
const EVENT_KINDS = { Stop: "Switch-off", Warning: "Warning", Curtailment: "Held back", Informational: "Info", Communication: "Connection" };
const DIRECTIONS = ["north", "north-north-east", "north-east", "east-north-east", "east", "east-south-east", "south-east",
  "south-south-east", "south", "south-south-west", "south-west", "west-south-west", "west", "west-north-west",
  "north-west", "north-north-west"];
const BEAUFORT = [[0.5, "calm"], [1.6, "light air"], [3.4, "light breeze"], [5.5, "gentle breeze"], [8, "moderate breeze"],
  [10.8, "fresh breeze"], [13.9, "strong breeze"], [17.2, "near gale"], [20.8, "gale"], [Infinity, "strong gale"]];

const view = { turbine: 1, component: "gearbox", hours: 24, open: false };
let meta = null;
let lastLive = null;
let lastDetail = null;
let lastNews = Date.now();
let arrowAngle = null;
const markers = {};
let map, wakeLayer, windEl;
const charts = {};

const $ = (sel) => document.querySelector(sel);
const css = (name) => getComputedStyle(document.documentElement).getPropertyValue(name).trim();
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
const num = (v, digits = 0) => Number(v).toLocaleString("en-GB", { maximumFractionDigits: digits, minimumFractionDigits: digits });
const mw = (kw) => `${num(Math.max(kw, 0) / 1000, 2)} MW`;
const pad = (n) => String(n).padStart(2, "0");
const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
function fmtTime(ms, style = "full") {
  const d = new Date(ms);
  const time = `${pad(d.getUTCHours())}:${pad(d.getUTCMinutes())}`;
  if (style === "axis") return `${pad(d.getUTCDate())} ${MONTHS[d.getUTCMonth()]} ${time}`;
  return `${d.getUTCDate()} ${MONTHS[d.getUTCMonth()]} ${d.getUTCFullYear()}, ${time}`;
}
const direction = (deg) => DIRECTIONS[Math.round(deg / 22.5) % 16];
const beaufort = (speed) => BEAUFORT.find(([limit]) => speed < limit)[1];
const stateInfo = (s) => STATES[s] || STATES["no data"];
const statePill = (s) => `<span class="state-pill" style="--state:var(${stateInfo(s).color})"><span class="dot"></span>${stateInfo(s).word}</span>`;
const turbineNumbers = (text) => (text || "").split(",").map((s) => parseInt(s.replace(/\D/g, ""), 10)).filter(Boolean);
const capital = (s) => s ? s[0].toUpperCase() + s.slice(1) : s;
const ratedKw = (n) => meta.turbines.find((t) => t.turbine === n).rated_power_kw;
const nameList = (ns) => ns.length === meta.turbines.length ? "All turbines"
  : ns.length === 1 ? `Turbine ${ns[0]}` : `Turbines ${ns.slice(0, -1).join(", ")} and ${ns[ns.length - 1]}`;

function plainReason(reason) {
  if (!reason) return "";
  if (reason === "power missing for 30 min") return "No readings for 30 minutes";
  const idle = reason.match(/^wind ([\d.]+) m\/s, too low to produce$/);
  if (idle) return `Wind too light to make electricity (${idle[1]} m/s)`;
  const silent = reason.match(/^no power at ([\d.]+) m\/s; no event logged$/);
  if (silent) return `Not making electricity in ${silent[1]} m/s wind, and the operator logged no reason`;
  return capital(reason.replace(/^\w+ event(?: \([^)]*\))?: /, ""));
}

function health(t, component) {
  const status = t[`${component}_status`];
  const score = t[`${component}_health`];
  const gap = t[`${component}_gap`];
  if (!status || status === "no model") return { level: "none", word: "No model", current: false, why: "no model" };
  const current = status.startsWith("ok") || status.startsWith("anomaly");
  let level;
  if (status.includes("anomaly")) level = "alarm";
  else if (score == null) return { level: "none", word: LEVELS.none, current: false, why: status };
  else level = status.includes("degrading") || score < WATCH_BELOW ? "watch" : "healthy";
  return { level, word: LEVELS[level], current, why: current ? "" : status, score, gap };
}
const warmer = (g) => g == null ? "" : g >= 0 ? `${num(g, 1)} °C warmer than the model expects` : `${num(-g, 1)} °C cooler than the model expects`;
const signed = (g) => `${g >= 0 ? "+" : "−"}${num(Math.abs(g), 1)} °C`;
const worst = (levels) => ["alarm", "watch", "healthy", "none"].find((l) => levels.includes(l));
const whyNotChecked = (why, lower) => ({
  "not producing": "it has not been making electricity steadily for the last hour",
  "below normal temperature": `the ${lower} is still cool, below its normal working temperature`,
  "no data": "a reading is missing",
  "suspect data": "a reading looks wrong",
}[why] || why);

function attention(live) {
  const found = [];
  const add = (level, n, text) => found.push({ level, n, text });
  for (const t of live.turbines) {
    const n = t.turbine;
    if (t.state === "fault") add("alarm", n, `broken down: ${plainReason(t.state_reason)}`);
    else if (t.state === "stopped") add("watch", n, `switched off: ${plainReason(t.state_reason)}`);
    else if (t.state === "no data" && !live.finished) add("info", n, "no signal from the turbine");
    for (const [c, def] of Object.entries(COMPONENTS)) {
      const h = health(t, c);
      if (h.level === "alarm") add("alarm", n, `${def.lower} too hot${h.gap == null ? "" : `: ${warmer(h.gap)}`}`);
      else if (h.level === "watch") add("watch", n, `${def.lower} getting warmer than usual, keep an eye on it`);
    }
    for (const s of (t.suspect_signals || "").split(", ").filter(Boolean)) add("watch", n, `${SIGNALS[s] || s} gives odd readings`);
  }
  const groups = new Map();
  for (const f of found) {
    const key = `${f.level}|${f.text}`;
    if (!groups.has(key)) groups.set(key, { level: f.level, text: f.text, turbines: [] });
    groups.get(key).turbines.push(f.n);
  }
  const order = { alarm: 0, watch: 1, info: 2 };
  return [...groups.values()].sort((a, b) => order[a.level] - order[b.level]);
}

function renderAttention(live) {
  const box = $("#attention");
  if (!live) {
    box.innerHTML = `<div class="item ok"><span class="tag">Waiting</span><span>Waiting for the replay to start…</span></div>`;
    return;
  }
  const items = attention(live);
  const tags = { alarm: "Urgent", watch: "Check", info: "Info" };
  box.innerHTML = items.length
    ? items.map((i) => `<div class="item ${i.level}"><span class="tag">${tags[i.level]}</span><span><b>${nameList(i.turbines)}</b>: ${esc(i.text)}</span></div>`).join("")
    : `<div class="item ok"><span class="tag">All good</span><span>Every turbine is running normally. Nothing needs attention.</span></div>`;
}

function renderHeader(live) {
  if (!live) {
    $("#data-time").textContent = "Waiting for the replay";
    $("#summary").innerHTML = "&nbsp;";
    return;
  }
  $("#data-time").textContent = `${fmtTime(live.step)} UTC${live.finished ? " · end of the replay" : ""}`;
  const producing = live.turbines.filter((t) => t.state === "producing").length;
  const power = live.farm.power;
  let homes = "";
  if (power > 0) {
    const count = power / HOME_KW;
    homes = ` · enough for about <b>${num(Math.round(count / (count >= 10000 ? 1000 : 100)) * (count >= 10000 ? 1000 : 100))}</b> homes`;
  }
  $("#summary").innerHTML = `<b>${producing} of ${live.turbines.length}</b> turbines making electricity`
    + (power == null ? " · no power readings" : ` · <b>${mw(power)}</b> in total${homes}`);
  $("#summary").title = "Homes: an average UK home uses about 2,700 kWh of electricity a year.";
  if (live.finished) setConnection("finished", "Replay finished: showing the last moment");
}

const TURBINE_SVG = `<svg class="tb-svg" width="44" height="60" viewBox="0 0 44 60" aria-hidden="true">
    <path class="tb-tower" d="M21 21 20 58h4l-1-37z"/>
    <g class="tb-rotor">
      <path d="M22 20 20.6 3.5Q22 1.5 23.4 3.5z"/>
      <path d="M22 20 20.6 3.5Q22 1.5 23.4 3.5z" transform="rotate(120 22 20)"/>
      <path d="M22 20 20.6 3.5Q22 1.5 23.4 3.5z" transform="rotate(240 22 20)"/>
    </g>
    <circle class="tb-hub" cx="22" cy="20" r="2.6"/>
  </svg>`;

function compassSvg() {
  const ticks = Array.from({ length: 16 }, (_, i) => {
    const a = (i * 22.5 * Math.PI) / 180, r1 = i % 4 ? 31 : 28;
    return `<line class="tick" x1="${50 + r1 * Math.sin(a)}" y1="${50 - r1 * Math.cos(a)}" x2="${50 + 34 * Math.sin(a)}" y2="${50 - 34 * Math.cos(a)}"/>`;
  }).join("");
  return `<svg class="compass" viewBox="0 0 100 100" aria-hidden="true">
      <circle class="ring" cx="50" cy="50" r="34"/>${ticks}
      <text class="letter north" x="50" y="7">N</text><text class="letter" x="93" y="50">E</text>
      <text class="letter" x="50" y="93">S</text><text class="letter" x="7" y="50">W</text>
      <g class="arrow" id="wind-arrow">
        <line x1="50" y1="80" x2="50" y2="30"/>
        <polygon points="50,18 41,34 59,34"/>
      </g>
    </svg>`;
}

function fitFarm(animate = false) {
  const box = $("#map").getBoundingClientRect();
  const hidden = view.open ? Math.max(0, box.right - (window.innerWidth - $("#drawer").offsetWidth)) : 0;
  if (hidden > box.width * 0.6) return;
  const narrow = box.width < 500;
  map.fitBounds(L.latLngBounds(meta.turbines.map((t) => [t.latitude, t.longitude])), {
    paddingTopLeft: narrow ? [150, 40] : [200, 60],
    paddingBottomRight: [(narrow ? 25 : 80) + hidden, narrow ? 70 : 90],
    animate,
  });
}

function initMap() {
  map = L.map("map", { zoomSnap: 0.25, scrollWheelZoom: false, zoomControl: false });
  fitFarm();
  L.control.zoom({ position: "bottomright" }).addTo(map);
  L.control.scale({ imperial: false }).addTo(map);
  window.addEventListener("resize", () => fitFarm());

  const tiles = L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png", {
    maxZoom: 19,
    attribution: "&copy; OpenStreetMap contributors",
  });
  let loaded = false;
  const offline = () => {
    if (loaded) return;
    if (map.hasLayer(tiles)) map.removeLayer(tiles);
    $("#map").classList.add("offline");
    $("#map-note").hidden = false;
  };
  tiles.on("tileload", () => { loaded = true; });
  tiles.on("tileerror", offline);
  if (navigator.onLine === false) offline();
  else {
    tiles.addTo(map);
    setTimeout(offline, 6000);
  }

  const pane = map.createPane("wind");
  pane.style.zIndex = 250;
  windEl = L.DomUtil.create("div", "wind", pane);
  windEl.innerHTML = `<div class="wind-field"></div>`;
  const place = () => {
    const size = map.getSize();
    L.DomUtil.setPosition(windEl, map.containerPointToLayerPoint([0, 0]));
    windEl.style.width = `${size.x}px`;
    windEl.style.height = `${size.y}px`;
  };
  map.on("move zoom resize viewreset", place);
  place();

  const card = L.DomUtil.create("div", "compass-card", map.getContainer());
  card.innerHTML = `<div class="title">Wind blows this way</div>${compassSvg()}
    <div class="from" id="wind-from">no data</div><div class="speed" id="wind-speed">&nbsp;</div>`;

  wakeLayer = L.layerGroup().addTo(map);
  for (const t of meta.turbines) {
    markers[t.turbine] = L.marker([t.latitude, t.longitude], {
      icon: L.divIcon({
        className: "tb-icon",
        html: `<div class="tb">${TURBINE_SVG}<span class="badge" hidden>!</span>
               <div class="tb-label"><span class="dot"></span><span>${t.turbine}</span><span class="tb-state"></span></div></div>`,
        iconSize: [44, 60],
        iconAnchor: [22, 58],
      }),
      keyboard: true,
      title: `Turbine ${t.turbine}`,
    }).on("click", () => select(t.turbine)).addTo(map);
  }

  $("#legend-states").innerHTML = Object.entries(STATES)
    .map(([key, s]) => `<span style="--state:var(${s.color})"><span class="dot"></span><b>${s.word}</b> (${key})</span>`).join("");
}

function wakeCone(a, b) {
  const kx = 111320 * Math.cos((a.latitude * Math.PI) / 180), ky = 110540;
  const dx = (b.longitude - a.longitude) * kx, dy = (b.latitude - a.latitude) * ky;
  const d = Math.hypot(dx, dy);
  const px = -dy / d, py = dx / d;
  const r0 = a.rotor_diameter_m / 2, r1 = r0 + 0.04 * d, reach = 1.08;
  const at = (x, y) => [a.latitude + y / ky, a.longitude + x / kx];
  return [at(px * r0, py * r0), at(dx * reach + px * r1, dy * reach + py * r1),
    at(dx * reach - px * r1, dy * reach - py * r1), at(-px * r0, -py * r0)];
}

function renderMap(live) {
  const byNumber = Object.fromEntries((live ? live.turbines : []).map((t) => [t.turbine, t]));
  for (const info of meta.turbines) {
    const n = info.turbine;
    const t = byNumber[n];
    const el = markers[n].getElement()?.querySelector(".tb");
    if (!el) continue;
    const state = t ? t.state : "no data";
    el.style.setProperty("--state", `var(${stateInfo(state).color})`);
    const share = t && t.power > 0 ? t.power / info.rated_power_kw : 0;
    el.classList.toggle("spinning", share > 0.01);
    el.style.setProperty("--spin", share > 0.5 ? "1.3s" : share > 0.15 ? "2.2s" : "3.6s");
    el.classList.toggle("selected", view.open && n === view.turbine);
    const level = t ? worst(Object.keys(COMPONENTS).map((c) => health(t, c).level)) : "none";
    const badge = el.querySelector(".badge");
    badge.hidden = !(level === "alarm" || level === "watch");
    badge.className = `badge ${level}`;
    el.querySelector(".tb-state").textContent = ` · ${stateInfo(state).word}`;
    markers[n].getElement().setAttribute("title",
      `Turbine ${n}: ${stateInfo(state).word}${t && t.state !== "producing" && t.state_reason ? ` (${plainReason(t.state_reason)})` : ""}`);
  }

  wakeLayer.clearLayers();
  const where = Object.fromEntries(meta.turbines.map((t) => [t.turbine, t]));
  for (const t of live ? live.turbines : []) {
    for (const up of turbineNumbers(t.waked_by)) {
      if (!where[up]) continue;
      L.polygon(wakeCone(where[up], where[t.turbine]), { stroke: false, fillColor: css("--wake"), fillOpacity: 1 })
        .bindTooltip(`Turbine ${t.turbine} stands behind turbine ${up}, so it gets less wind`, { sticky: true })
        .addTo(wakeLayer);
    }
  }

  const dir = live && live.farm.wind_direction;
  const winds = (live ? live.turbines : []).map((t) => t.wind_speed).filter((w) => w != null);
  const speed = winds.length ? winds.reduce((a, b) => a + b, 0) / winds.length : null;
  windEl.hidden = dir == null;
  $("#wind-arrow").style.visibility = dir == null ? "hidden" : "visible";
  if (dir == null) {
    $("#wind-from").textContent = "Direction unknown";
    $("#wind-speed").innerHTML = speed == null ? "&nbsp;" : `${num(speed, 1)} m/s · ${beaufort(speed)}`;
    return;
  }
  const towards = (dir + 180) % 360;
  windEl.firstChild.style.transform = `rotate(${towards - 90}deg)`;
  windEl.style.setProperty("--wind-duration", `${Math.min(12, Math.max(1.5, 40 / Math.max(speed || 1, 1))).toFixed(1)}s`);
  arrowAngle = arrowAngle == null ? towards : arrowAngle + ((((towards - arrowAngle) % 360) + 540) % 360) - 180;
  $("#wind-arrow").style.transform = `rotate(${arrowAngle}deg)`;
  $("#wind-from").innerHTML = `From the ${direction(dir)}`;
  $("#wind-speed").innerHTML = speed == null ? "&nbsp;" : `${num(speed, 1)} m/s · ${beaufort(speed)}`;
}

function card(t) {
  const n = t.turbine;
  const rated = ratedKw(n);
  const wind = t.wind_speed == null ? "" : `${num(t.wind_speed, 1)} m/s`;

  let about = t.state === "producing" ? (wind ? `Turning in ${wind} wind` : "Turning") : plainReason(t.state_reason) || stateInfo(t.state).word;

  let bar = `<div class="bar" aria-hidden="true"></div>`;
  let power = `<div class="line">No power reading</div>`;
  let verdict = `<div class="line">&nbsp;</div>`;
  if (t.power != null) {
    const fill = Math.min(100, Math.max(0, (t.power / rated) * 100));
    const expected = t.expected_power > 0 ? Math.min(100, (t.expected_power / rated) * 100) : null;
    bar = `<div class="bar" aria-hidden="true"><div class="fill" style="width:${fill}%"></div>${expected == null ? "" : `<div class="expected" style="left:${expected}%"></div>`}</div>`;
    power = `<div class="line"><b>${mw(t.power)}</b> · ${num(fill)} % of its maximum</div>`;
    if (t.expected_power > 100) {
      const ratio = t.power / t.expected_power;
      const text = t.state !== "producing" ? `Could make ${mw(t.expected_power)} in this wind`
        : ratio >= 0.9 ? "As much as expected for this wind"
        : ratio >= 0.75 ? "A bit less than expected for this wind" : "Much less than expected for this wind";
      verdict = `<div class="line">${text}</div>`;
    } else if (t.expected_power != null) {
      verdict = `<div class="line">Little wind, so little electricity expected</div>`;
    }
  }

  const healthRows = Object.entries(COMPONENTS).map(([c, def]) => {
    const h = health(t, c);
    const title = h.current ? warmer(h.gap) : `Not checked now: ${whyNotChecked(h.why, def.lower)}`;
    const extra = h.current ? (h.gap == null ? "" : ` <span class="when">${signed(h.gap)}</span>`)
      : h.level === "none" ? "" : ` <span class="when">(last check)</span>`;
    return `<span>${def.name}</span><span class="level ${h.level}" title="${esc(title)}">${h.word}${extra}</span>`;
  }).join("");

  const waked = turbineNumbers(t.waked_by);
  const suspect = (t.suspect_signals || "").split(", ").filter(Boolean);
  let note = `<div class="line">&nbsp;</div>`;
  if (suspect.length) note = `<div class="line warn">${capital(SIGNALS[suspect[0]] || suspect[0])} gives odd readings</div>`;
  else if (waked.length) note = `<div class="line">Behind turbine ${waked.join(" and ")}, so it gets less wind</div>`;

  return `<button class="card${view.open && n === view.turbine ? " selected" : ""}" data-turbine="${n}" style="--state:var(${stateInfo(t.state).color})">
    <div class="card-head"><b>Turbine ${n}</b>${statePill(t.state)}</div>
    <div class="line" title="${esc(about)}">${esc(about)}</div>
    ${bar}${power}${verdict}
    <div class="health">${healthRows}</div>
    ${note}
    <span class="more" aria-hidden="true">Details →</span>
  </button>`;
}

function renderCards(live) {
  $("#cards").innerHTML = live
    ? live.turbines.map(card).join("")
    : `<p class="empty">Waiting for the replay to start…</p>`;
}

const xy = (points) => points.map(([x, y]) => ({ x, y }));

function timeChart(canvas, datasets, yTitle) {
  return new Chart(canvas, {
    type: "line",
    data: { datasets },
    options: {
      animation: false, responsive: true, maintainAspectRatio: false, parsing: false, normalized: true,
      interaction: { mode: "nearest", axis: "x", intersect: false },
      elements: { point: { radius: 0 }, line: { borderWidth: 2 } },
      scales: {
        x: { type: "linear", ticks: { maxTicksLimit: 5, callback: (v) => fmtTime(v, "axis") }, grid: { color: css("--grid") } },
        y: { title: { display: true, text: yTitle }, grid: { color: css("--grid") } },
      },
      plugins: {
        legend: { position: "bottom", labels: { boxWidth: 14, boxHeight: 2 } },
        tooltip: { callbacks: { title: (items) => items.length ? `${fmtTime(items[0].parsed.x)} UTC` : "" } },
      },
    },
  });
}

function initCharts() {
  Chart.defaults.color = css("--muted");
  Chart.defaults.font.family = getComputedStyle(document.body).fontFamily;
  const accent = css("--accent"), muted = css("--muted"), alarm = css("--alarm");

  charts.curve = new Chart($("#curve-chart"), {
    type: "scatter",
    data: {
      datasets: [
        { label: "Healthy turbine", type: "line", data: [], borderColor: muted, borderDash: [6, 4], borderWidth: 2, pointRadius: 0 },
        { label: "Readings", data: [], backgroundColor: accent, pointRadius: 2.5 },
        { label: "Now", data: [], backgroundColor: "transparent", borderColor: accent, borderWidth: 2, pointRadius: 7 },
      ],
    },
    options: {
      animation: false, responsive: true, maintainAspectRatio: false, parsing: false,
      scales: {
        x: { type: "linear", min: 0, max: 25, title: { display: true, text: "Wind speed (m/s)" }, grid: { color: css("--grid") } },
        y: { min: -100, max: 2200, title: { display: true, text: "Electricity (kW)" }, grid: { color: css("--grid") } },
      },
      plugins: {
        legend: { position: "bottom", labels: { boxWidth: 10, boxHeight: 10 } },
        tooltip: { callbacks: { label: (c) => `${num(c.parsed.x, 1)} m/s wind → ${num(c.parsed.y)} kW` } },
      },
    },
  });
  charts.temp = timeChart($("#temp-chart"), [
    { label: "", data: [], borderWidth: 0, pointRadius: 0 },
    { label: "Normal range (model)", data: [], borderWidth: 0, pointRadius: 0, fill: "-1", backgroundColor: css("--band") },
    { label: "Hotter than the normal range", data: [], borderWidth: 0, pointRadius: 0, fill: "-1", backgroundColor: css("--hot") },
    { label: "Model prediction", data: [], borderColor: accent, borderDash: [7, 4], borderWidth: 2.5 },
    { label: "Measured", data: [], borderColor: css("--text"), borderWidth: 1.6 },
    { label: "Alarm", data: [], type: "scatter", backgroundColor: alarm, pointRadius: 4, showLine: false },
  ], "°C");
  charts.temp.options.plugins.legend.labels.filter = (item) => item.text !== "";
  charts.power = timeChart($("#power-chart"), [
    { label: "Made", data: [], borderColor: accent },
    { label: "Normal for the wind", data: [], borderColor: muted, borderDash: [6, 4] },
  ], "Electricity (kW)");
}

function friendlyEvent(e) {
  if (e.kind === "event") {
    const [edge, ...rest] = e.detail.split(": ");
    return { kind: EVENT_KINDS[e.type] || e.type, text: `${edge === "start" ? "began" : "ended"}: ${rest.join(": ")}` };
  }
  if (e.kind === "state") {
    const m = e.detail.match(/^(.+?) → (.+?)(?:: (.*))?$/);
    if (m) return { kind: "Change", text: `${stateInfo(m[1]).word} → ${stateInfo(m[2]).word}${m[3] ? ` (${plainReason(m[3])})` : ""}` };
  }
  return { kind: "Twin warning", text: e.detail };
}

function renderDetail(live, detail) {
  const t = live && live.turbines.find((x) => x.turbine === view.turbine);
  $("#detail-title").innerHTML = `<span>Turbine ${view.turbine}</span>${t ? statePill(t.state) : ""}`;
  const def = COMPONENTS[view.component];
  $("#component-caption").textContent = `${def.about} The model learned from 2016–2020 how warm it normally gets for this weather and workload (dashed line). The blue band is the normal range around it; red shows where the measured temperature rises above it. Only a lasting rise raises an alarm.`;
  if (!t) {
    for (const id of ["#detail-summary", "#curve-sentence", "#temp-sentence", "#power-sentence"]) $(id).innerHTML = "&nbsp;";
    return;
  }
  const waked = turbineNumbers(t.waked_by);
  $("#detail-summary").innerHTML = [
    t.state === "producing"
      ? `Making electricity${t.wind_speed == null ? "" : ` in ${num(t.wind_speed, 1)} m/s wind`}.`
      : `${esc(plainReason(t.state_reason) || stateInfo(t.state).word)}.`,
    waked.length ? `It stands behind turbine ${waked.join(" and ")}, so it gets less wind.` : "",
  ].filter(Boolean).join(" ") || "&nbsp;";

  if (t.power != null && t.wind_speed != null) {
    let verdict = "";
    if (t.expected_power > 100) {
      const ratio = t.power / t.expected_power;
      verdict = ratio >= 0.9 ? " As expected." : ratio >= 0.75 ? " A bit less than expected." : " Much less than expected.";
    }
    $("#curve-sentence").innerHTML = `In <b>${num(t.wind_speed, 1)} m/s</b> wind it makes <b>${mw(t.power)}</b>.`
      + (t.expected_power > 0 ? ` A healthy turbine makes <b>${mw(t.expected_power)}</b> here.${verdict}` : "");
  } else $("#curve-sentence").textContent = "No wind or power reading right now.";

  const h = health(t, view.component);
  const actual = t[`${view.component}_actual`], predicted = t[`${view.component}_predicted`];
  $(".ml-check").className = `ml-check ${h.current ? h.level : ""}`;
  if (h.current && h.gap != null) {
    $("#ml-gap").className = `gap ${h.level}`;
    $("#ml-gap").textContent = signed(h.gap);
    $("#ml-gap-label").textContent = `${h.gap >= 0 ? "warmer" : "cooler"} than predicted (last hour)`;
  } else {
    $("#ml-gap").className = "gap";
    $("#ml-gap").textContent = "–";
    $("#ml-gap-label").textContent = "not compared right now";
  }
  if (h.current && actual != null && predicted != null) {
    const phrase = { healthy: "Normal.", watch: "Getting warmer than usual: keep an eye on it.", alarm: "Too hot." }[h.level];
    $("#temp-sentence").innerHTML = `Measured <b>${num(actual, 1)} °C</b>; the model expects <b>${num(predicted, 1)} °C</b> for this weather and workload. <b class="level ${h.level}">${phrase}</b>`;
  } else if (h.word === "No model") {
    $("#temp-sentence").textContent = `There is no model for this ${def.lower}.`;
  } else {
    $("#temp-sentence").innerHTML = `Not compared right now: ${esc(whyNotChecked(h.why, def.lower))}.`
      + (h.level !== "none" ? ` Last check: <b class="level ${h.level}">${h.word}</b>.` : "");
  }

  const events = live.log.filter((e) => e.turbine === view.turbine).slice(0, 6);
  $("#turbine-events").innerHTML = events.length
    ? events.map((e) => {
      const f = friendlyEvent(e);
      return `<li><time>${fmtTime(e.time)}</time><span class="kind ${e.level}">${esc(f.kind)}</span><span>${esc(f.text)}</span></li>`;
    }).join("")
    : `<li class="muted">Nothing happened to this turbine in the last 30 days.</li>`;

  if (!detail || detail.turbine !== view.turbine) return;
  const curve = meta.turbines.find((x) => x.turbine === view.turbine).power_curve;
  const own = xy(detail.curve);
  charts.curve.data.datasets[0].data = curve ? curve.wind.map((w, i) => ({ x: w, y: curve.power[i] })) : [];
  charts.curve.data.datasets[1].data = own;
  charts.curve.data.datasets[2].data = own.slice(-1);
  charts.curve.update("none");

  const comp = detail[view.component];
  const byTime = new Map(comp.actual.map(([x, y]) => [x, y]));
  const temp = charts.temp.data.datasets;
  temp[0].data = comp.band.map(([x, low]) => ({ x, y: low }));
  temp[1].data = comp.band.map(([x, , high]) => ({ x, y: high }));
  temp[2].data = comp.band.map(([x, , high]) => ({ x, y: high == null ? null : Math.max(byTime.get(x) ?? high, high) }));
  temp[3].data = xy(comp.predicted);
  temp[4].data = xy(comp.actual);
  temp[5].data = comp.anomaly.filter((x) => byTime.get(x) != null).map((x) => ({ x, y: byTime.get(x) }));
  renderReadings(t, detail, live.step);

  charts.power.data.datasets[0].data = xy(detail.power);
  charts.power.data.datasets[1].data = xy(detail.expected_power);

  const end = live.step + STEP_MS;
  const start = end - view.hours * 3600 * 1000;
  for (const ch of [charts.temp, charts.power]) {
    ch.options.scales.x.min = start;
    ch.options.scales.x.max = end;
    ch.update("none");
  }
  renderStrip(detail.state, start, end);

  const counts = {};
  for (const [, s] of detail.state) counts[s] = (counts[s] || 0) + 1;
  const total = detail.state.length;
  const span = $("#hours").selectedOptions[0].text;
  $("#power-sentence").innerHTML = total
    ? `Last ${span}: ` + Object.entries(counts).sort((a, b) => b[1] - a[1])
      .map(([s, c]) => `${stateInfo(s).word.toLowerCase()} <b>${num((100 * c) / total)} %</b>`).join(", ") + " of the time."
    : "No history yet.";
}

const READINGS = [
  { key: "wind_speed", name: "Wind speed", value: (v) => `${num(v, 1)} m/s`, sub: (v) => capital(beaufort(v)) },
  { key: "power", name: "Electricity", value: (v) => (v >= 1000 ? `${num(v / 1000, 2)} MW` : `${num(v)} kW`),
    sub: (v, ctx) => `${num(Math.max(0, v) / ctx.rated * 100)} % of its maximum` },
  { key: "rotor_speed", name: "Rotor speed", value: (v) => `${num(v, 1)} rpm`,
    sub: (v) => (v < 0.5 ? "Blades standing still" : `Blades turn ${num(v)} times a minute`) },
  { key: "pitch_angle", name: "Blade angle", value: (v) => `${num(v, 1)}°`,
    sub: (v) => (v >= 60 ? "Turned out of the wind (parked)" : v >= 3 ? "Partly turned out of the wind" : "Facing the wind fully") },
  { key: "nacelle_direction", name: "Facing", value: (v) => `${num(v)}°`, sub: (v) => `Faces the ${direction(v)}` },
  { key: "gear_oil_temp", name: "Gearbox temperature", value: (v) => `${num(v, 1)} °C`, component: "gearbox" },
  { key: "gen_bearing_temp", name: "Bearing temperature", value: (v) => `${num(v, 1)} °C`, component: "generator_bearing" },
  { key: "ambient_temp", name: "Outside temperature", value: (v) => `${num(v, 1)} °C`, sub: () => "Air around the turbine" },
];

function sparkline(points) {
  const values = points.filter(([, v]) => v != null);
  if (values.length < 2) return "<svg></svg>";
  const xs = values.map(([x]) => x), ys = values.map(([, y]) => y);
  const x0 = Math.min(...xs), x1 = Math.max(...xs), y0 = Math.min(...ys), y1 = Math.max(...ys);
  const sx = (x) => ((x - x0) / (x1 - x0 || 1)) * 100, sy = (y) => 22 - ((y - y0) / (y1 - y0 || 1)) * 20;
  let d = "", pen = false;
  for (const [x, y] of points) {
    if (y == null) { pen = false; continue; }
    d += `${pen ? "L" : "M"}${sx(x).toFixed(1)} ${sy(y).toFixed(1)}`;
    pen = true;
  }
  return `<svg viewBox="0 0 100 24" preserveAspectRatio="none" aria-hidden="true"><path d="${d}"/></svg>`;
}

function renderReadings(t, detail, step) {
  const ctx = { rated: ratedKw(view.turbine) };
  const tiles = READINGS.map((r) => {
    const last = detail.latest[r.key];
    const fresh = last && last[0] >= step - 2 * STEP_MS;
    let sub = "&nbsp;", subClass = "";
    if (!fresh) sub = last ? `Last reading ${fmtTime(last[0], "axis")}` : "No reading in this window";
    else if (r.component) {
      const h = health(t, r.component);
      const predicted = t[`${r.component}_predicted`];
      sub = predicted == null ? "Model: not compared now" : `Model expects ${num(predicted, 1)} °C`;
      subClass = h.current ? { alarm: "hot", watch: "warm" }[h.level] || "" : "";
    } else sub = r.sub(last[1], ctx);
    return `<div class="tile"><div class="name">${r.name}</div>
      <div class="value${fresh ? "" : " missing"}">${fresh ? r.value(last[1]) : "no data"}</div>
      <div class="sub ${subClass}">${sub}</div>${sparkline(detail.signals[r.key])}</div>`;
  });
  const e = detail.energy;
  const mwh = (kwh) => `${num(Math.max(0, kwh) / 1000, 1)} MWh`;
  const today = e.today.kwh, week = e.week.kwh;
  tiles.push(`<div class="tile energy"><div class="name">Energy made</div>
    <div class="value">${today == null ? "–" : mwh(today)} <span class="muted" style="font-size:12px;font-weight:400">today</span></div>
    <div class="sub">${week == null ? "&nbsp;" : `Last 7 days: ${mwh(week)}`}</div>
    <div class="sub two" title="An average UK home uses about 2,700 kWh a year, 7.4 kWh a day.">${today > 0 ? `Today ≈ what ${num(Math.round(today / HOME_KWH_PER_DAY))} homes use in a day` : "&nbsp;"}</div></div>`);
  $("#readings").innerHTML = tiles.join("");
}

function renderStrip(states, start, end) {
  const segments = [];
  for (let i = 0; i < states.length; i++) {
    const [t, s] = states[i];
    const next = i + 1 < states.length ? Math.min(states[i + 1][0], t + STEP_MS) : t + STEP_MS;
    const last = segments[segments.length - 1];
    if (last && last.state === s && last.end === t) last.end = next;
    else segments.push({ state: s, start: Math.max(t, start), end: next });
  }
  let cursor = start;
  const parts = [];
  for (const seg of segments) {
    if (seg.start > cursor) parts.push(`<div style="flex:${seg.start - cursor}"></div>`);
    parts.push(`<div style="flex:${seg.end - seg.start};background:var(${stateInfo(seg.state).color})"
      title="${stateInfo(seg.state).word}: ${fmtTime(seg.start)} – ${fmtTime(seg.end)} UTC"></div>`);
    cursor = seg.end;
  }
  if (end > cursor) parts.push(`<div style="flex:${end - cursor}"></div>`);
  $("#state-strip").innerHTML = parts.join("");
}

function renderLog(live) {
  const turbine = $("#log-turbine").value;
  const kinds = new Set([...document.querySelectorAll(".log-kind:checked")].map((c) => c.value));
  const rows = (live ? live.log : []).filter((e) => kinds.has(e.kind) && (!turbine || String(e.turbine) === turbine));
  $("#log tbody").innerHTML = rows.length
    ? rows.map((e) => `<tr class="level-${e.level}">
        <td>${fmtTime(e.time)}</td><td>${e.turbine}</td><td>${esc(e.type)}</td><td>${esc(e.detail)}</td></tr>`).join("")
    : `<tr><td colspan="4" class="empty">No entries</td></tr>`;
}

async function getJSON(url) {
  const response = await fetch(url);
  if (response.status === 404) return null;
  if (!response.ok) throw new Error(`${url}: ${response.status}`);
  return response.json();
}

let busy = false, again = false;
async function refresh() {
  if (busy) { again = true; return; }
  busy = true;
  try {
    const quiet = $("#log-quiet").checked ? "true" : "false";
    const turbine = view.turbine;
    const [live, detail] = await Promise.all([
      getJSON(`api/live?quiet=${quiet}`),
      view.open ? getJSON(`api/turbine/${turbine}?hours=${view.hours}`) : null,
    ]);
    lastLive = live;
    lastDetail = detail && { ...detail, turbine };
    render();
  } catch (error) {
    console.error(error);
    setConnection("waiting", "Dashboard server not reachable");
  } finally {
    busy = false;
    if (again) { again = false; refresh(); }
  }
}

function render() {
  const scroll = window.scrollY;
  renderHeader(lastLive);
  renderAttention(lastLive);
  renderMap(lastLive);
  renderCards(lastLive);
  renderDetail(lastLive, lastDetail);
  renderLog(lastLive);
  if (window.scrollY !== scroll) window.scrollTo(0, scroll);
}

function setConnection(cls, text) {
  const el = $("#connection");
  el.className = `connection ${cls}`;
  el.textContent = text;
  el.title = text;
}

function connect() {
  const source = new EventSource("api/stream");
  source.onmessage = (e) => {
    const news = JSON.parse(e.data);
    lastNews = Date.now();
    if (news.error) setConnection("waiting", "Database not reachable");
    else if (!news.step) setConnection("waiting", "Waiting for the replay");
    else setConnection("live", "Live replay");
    refresh();
  };
  source.onerror = () => setConnection("", "Reconnecting…");
  setInterval(() => {
    const quiet = Date.now() - lastNews;
    if (lastLive && !lastLive.finished && quiet > QUIET_AFTER_MS && source.readyState === EventSource.OPEN) {
      setConnection("waiting", `No new data for ${Math.round(quiet / 1000)} s (gap in the data or paused)`);
    }
  }, 1000);
}

function select(number) {
  if (view.open && view.turbine === number) {
    closeDrawer();
    return;
  }
  view.turbine = number;
  view.open = true;
  lastDetail = null;
  const drawer = $("#drawer");
  drawer.inert = false;
  drawer.classList.add("open");
  drawer.scrollTop = 0;
  $("#drawer-close").focus({ preventScroll: true });
  fitFarm(true);
  render();
  refresh();
}

function closeDrawer() {
  view.open = false;
  const drawer = $("#drawer");
  drawer.classList.remove("open");
  drawer.inert = true;
  fitFarm(true);
  render();
}

function initControls() {
  $("#cards").addEventListener("click", (e) => {
    const cardEl = e.target.closest("[data-turbine]");
    if (cardEl) select(Number(cardEl.dataset.turbine));
  });
  $("#component-picker").addEventListener("click", (e) => {
    const c = e.target.dataset.component;
    if (!c) return;
    view.component = c;
    document.querySelectorAll("#component-picker button").forEach((b) => b.setAttribute("aria-pressed", String(b.dataset.component === c)));
    render();
  });
  $("#hours").addEventListener("change", (e) => { view.hours = Number(e.target.value); refresh(); });
  $("#drawer-close").addEventListener("click", closeDrawer);
  document.addEventListener("keydown", (e) => { if (e.key === "Escape" && view.open) closeDrawer(); });
  $("#log-turbine").innerHTML += meta.turbines.map((t) => `<option value="${t.turbine}">Turbine ${t.turbine}</option>`).join("");
  $("#log-turbine").addEventListener("change", () => renderLog(lastLive));
  document.querySelectorAll(".log-kind").forEach((c) => c.addEventListener("change", () => renderLog(lastLive)));
  $("#log-quiet").addEventListener("change", refresh);
}

async function main() {
  meta = await getJSON("api/meta");
  $("#readings").innerHTML = '<div class="tile"></div>'.repeat(READINGS.length + 1);
  initControls();
  initMap();
  initCharts();
  render();
  await refresh();
  connect();
}

main();
