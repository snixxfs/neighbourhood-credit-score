const $ = (s) => document.querySelector(s);
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const tone = (s) => (s == null ? "off" : s >= 70 ? "good" : s >= 45 ? "fair" : "poor");
const col = (s) => `var(--${tone(s)})`;
const reduceMotion = matchMedia("(prefers-reduced-motion: reduce)").matches;
const MAX_STOPS = 6;

const ICON = {
  flood: '<path d="M3 15c2 0 2-2 4.5-2S10 15 12 15s2.5-2 4.5-2S19 15 21 15M3 19c2 0 2-2 4.5-2S10 19 12 19s2.5-2 4.5-2S19 19 21 19M12 3s-4 4.5-4 7a4 4 0 0 0 8 0c0-2.5-4-7-4-7z"/>',
  air: '<path d="M3 8h11a3 3 0 1 0-3-3M3 12h15a3 3 0 1 1-3 3M3 16h8"/>',
  water: '<path d="M7 21h10M9 21V9h6v12M8 9V5h8v4M15 13h3a2 2 0 0 1 2 2v1"/>',
  power: '<path d="M13 2 4 14h7l-1 8 9-12h-7z"/>',
  commute: '<path d="M5 17h14l-1.5-6.5A2 2 0 0 0 15.6 9H8.4a2 2 0 0 0-1.9 1.5zM7 17v2M17 17v2M7.5 14h.01M16.5 14h.01"/>',
};
const FACTORS = { flood: "Flood risk", air: "Air quality", water: "Water security", power: "Power reliability", commute: "Commute & access" };
const POI = { substations: ["Substation", "#fbbf24"], water_infra: ["Water infrastructure", "#38bdf8"], tanker_businesses: ["Water-tanker business", "#f87171"],
  hospitals: ["Hospital", "#f472b6"], stations: ["Rail / metro", "#a78bfa"] };
const VERDICT = { Excellent: "Low risk on almost every measure we can see from orbit.", Good: "Solid overall, with one or two things worth checking on a visit.",
  Fair: "Real trade-offs. Read the weak factors below before you commit.", Poor: "Serious risks show up in the data. Inspect carefully, or keep looking." };

// ---------- Priorities (user weights, kept in this browser) ----------
const DEFAULT_W = { flood: 25, air: 25, water: 20, power: 15, commute: 15 };
let W = (() => { try { return { ...DEFAULT_W, ...JSON.parse(localStorage.getItem("ncs.weights") || "{}") }; } catch { return { ...DEFAULT_W }; } })();
const custom = () => Object.keys(DEFAULT_W).some((k) => W[k] !== DEFAULT_W[k]);
const bandOf = (s) => (s >= 750 ? "Excellent" : s >= 650 ? "Good" : s >= 550 ? "Fair" : "Poor");
// same rule as the server: needs 60% of the weight to have data, else fall back to the server score
function myScore(d) {
  if (!custom()) return d.score; // standard weights: show the server's number exactly
  const parts = Object.entries(d.factors).map(([k, f]) => [f.score, W[k] ?? 0]);
  const tot = parts.reduce((a, [, w]) => a + w, 0), live = parts.filter(([sc]) => sc != null);
  const lw = live.reduce((a, [, w]) => a + w, 0);
  if (!tot || !lw || lw < 0.6 * tot) return d.score;
  return Math.round(300 + 6 * live.reduce((a, [sc, w]) => a + sc * w, 0) / lw);
}
let GMAPS_KEY = null;
fetch("/api/config").then((r) => r.json()).then((c) => (GMAPS_KEY = c.gmapsEmbedKey)).catch(() => {});

// ---------- State ----------
let stops = [], active = null, view = "detail";
const load = () => { try { return JSON.parse(localStorage.getItem("ncs.stops") || "[]"); } catch { return []; } };
const save = () => { try { localStorage.setItem("ncs.stops", JSON.stringify(stops.filter((s) => s.status === "ready"))); } catch {} };
const idOf = (lat, lon) => `${lat.toFixed(3)},${lon.toFixed(3)}`;
const cur = () => stops.find((s) => s.id === active);
const ready = () => stops.filter((s) => s.status === "ready");

// ---------- Map (imagery first) ----------
const map = L.map("map", { zoomControl: false, attributionControl: true }).setView([21, 79], 5);
L.control.zoom({ position: "topright" }).addTo(map);
L.tileLayer("https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}", {
  maxZoom: 19, attribution: "Imagery &copy; Esri, Maxar · &copy; OpenStreetMap" }).addTo(map);
L.tileLayer("https://server.arcgisonline.com/ArcGIS/rest/services/Reference/World_Boundaries_and_Places/MapServer/tile/{z}/{y}/{x}", { maxZoom: 19, opacity: .85 }).addTo(map);
const flood = L.tileLayer("https://storage.googleapis.com/global-surface-water/tiles2021/transitions/{z}/{x}/{y}.png", {
  minZoom: 10, maxNativeZoom: 13, maxZoom: 19, opacity: .75, attribution: "EC JRC / Google Global Surface Water" }).addTo(map); // city zoom only: at country scale it just paints the oceans
const pinLayer = L.layerGroup().addTo(map), poiLayer = L.layerGroup().addTo(map);
let aoi = null;
map.on("click", (e) => addStop(e.latlng.lat, e.latlng.lng));
map.on("move zoom", placeScan);
$("#layerBtn").addEventListener("click", (e) => {
  const on = map.hasLayer(flood); on ? map.removeLayer(flood) : flood.addTo(map);
  e.currentTarget.setAttribute("aria-pressed", String(!on));
});

// radar sweep over the area of interest while it is being scored
function placeScan() {
  const s = cur(), el = $("#scan");
  if (!s || s.status !== "loading" || !aoi) return (el.hidden = true);
  const b = aoi.getBounds(), a = map.latLngToContainerPoint(b.getNorthWest()), c = map.latLngToContainerPoint(b.getSouthEast());
  const d = Math.hypot(c.x - a.x, c.y - a.y), cx = (a.x + c.x) / 2, cy = (a.y + c.y) / 2;
  Object.assign(el.style, { width: `${d}px`, height: `${d}px`, left: `${cx - d / 2}px`, top: `${cy - d / 2}px` });
  el.hidden = false;
}

// ---------- Search ----------
let picks = [], timer, sel = -1;
const sug = $("#suggest"), q = $("#q");
function showSuggest(list) {
  picks = list; sel = -1;
  sug.innerHTML = list.map((p, i) => { const [h, ...r] = p.name.split(", "); return `<li role="option" id="opt${i}" data-i="${i}"><b>${esc(h)}</b>${esc(r.slice(0, 3).join(", "))}</li>`; }).join("");
  sug.hidden = !list.length; q.setAttribute("aria-expanded", String(!!list.length));
}
async function geocode(text) {
  const r = await fetch(`/api/geocode?q=${encodeURIComponent(text)}`);
  if (!r.ok) throw new Error((await r.json().catch(() => null))?.detail?.message || "Place search is busy. Try again shortly.");
  return r.json();
}
q.addEventListener("input", () => {
  clearTimeout(timer);
  const t = q.value.trim();
  if (t.length < 3) return showSuggest([]);
  timer = setTimeout(() => geocode(t).then(showSuggest).catch(() => showSuggest([])), 450); // Nominatim: ~1 req/s
});
q.addEventListener("keydown", (e) => {
  if (e.key === "Escape") return showSuggest([]);
  if (sug.hidden || !picks.length || !["ArrowDown", "ArrowUp"].includes(e.key)) return;
  e.preventDefault();
  sel = (sel + (e.key === "ArrowDown" ? 1 : -1) + picks.length) % picks.length;
  [...sug.children].forEach((li, i) => li.setAttribute("aria-selected", String(i === sel)));
  q.setAttribute("aria-activedescendant", `opt${sel}`);
});
document.addEventListener("keydown", (e) => { if (e.key === "/" && document.activeElement !== q) { e.preventDefault(); q.focus(); } });
const choose = (p) => { q.value = ""; showSuggest([]); q.blur(); addStop(p.lat, p.lon, p.name.split(", ")[0]); };
sug.addEventListener("click", (e) => { const p = picks[e.target.closest("li")?.dataset.i]; if (p) choose(p); });
$("#search").addEventListener("submit", async (e) => {
  e.preventDefault();
  if (sel >= 0 && picks[sel]) return choose(picks[sel]);
  const t = q.value.trim();
  if (!t) return;
  try {
    const res = picks.length ? picks : await geocode(t);
    res[0] ? choose(res[0]) : message("No place found", `Nothing matched “${t}”. Add the city, e.g. “Kothrud, Pune”.`);
  } catch (err) { message("Search unavailable", err.message); }
});
document.addEventListener("click", (e) => { if (!e.target.closest(".search")) showSuggest([]); });

// ---------- Shortlist ----------
function addStop(lat, lon, name) {
  const id = idOf(lat, lon), have = stops.find((s) => s.id === id);
  if (have) return select(have.id);
  if (stops.length >= MAX_STOPS) return message("Shortlist is full", `You can compare up to ${MAX_STOPS} localities. Remove one in Compare first.`);
  const s = { id, lat: +lat.toFixed(3), lon: +lon.toFixed(3), name: name || "Dropped pin", status: "loading" };
  stops.push(s); select(id); fetchScore(s);
}
function removeStop(id) {
  stops = stops.filter((s) => s.id !== id);
  if (active === id) active = stops.at(-1)?.id ?? null;
  if (ready().length < 2) view = "detail";
  save(); render();
}
function select(id) { active = id; view = "detail"; render(); const s = cur(); if (s) map.flyTo([s.lat, s.lon], 14, { duration: reduceMotion ? 0 : 1.2 }); }

// live: factors arrive one by one over server-sent events
function fetchScore(s) {
  s.live = { sources: {}, factors: {} };
  const es = new EventSource(`/api/score/stream?lat=${s.lat}&lon=${s.lon}`);
  const done = (patch) => { es.close(); Object.assign(s, patch); delete s.live; save(); if (stops.includes(s)) render(s.id === active); };
  es.onmessage = (m) => {
    const ev = JSON.parse(m.data);
    if (ev.type === "source") s.live.sources[ev.name] = ev.ok;
    else if (ev.type === "factor") s.live.factors[ev.name] = ev.data;
    else if (ev.type === "result") return done({ status: "ready", data: ev.data, name: shortName(ev.data.place, s.name) });
    else if (ev.type === "error") return done({ status: "error", error: ev.message });
    if (stops.includes(s) && s.id === active && view === "detail") renderPanel(false);
  };
  es.onerror = () => { if (s.status === "loading") done({ status: "error", error: "Lost connection to the scoring service, or too many lookups in a minute. Try again shortly." }); };
}
function shortName(place, fallback) {
  if (fallback && fallback !== "Dropped pin") return fallback;
  return (place || "").split(", ").find((p) => !/^\d|road|street|main|cross|lane|ward|zone|block|layout/i.test(p)) || fallback;
}

// ---------- Render ----------
function render(animate = false) {
  const n = ready().length;
  if (n < 2) view = "detail"; // compare needs two scored localities
  $("#compareCount").textContent = n;
  $("#compareBtn").disabled = n < 2;
  $("#compareBtn").setAttribute("aria-pressed", String(view === "compare"));
  $("#compare").hidden = view !== "compare";
  renderDock(); renderMap();
  if (view === "compare") renderCompare(); else renderPanel(animate);
}

function renderDock() {
  $("#dockHint").hidden = stops.length > 0;
  $("#stops").innerHTML = stops.map((s, i) => `<li><button class="stn ${s.status === "loading" ? "loading" : s.status === "error" ? "err" : ""}" type="button"
    data-id="${esc(s.id)}" ${s.id === active && view === "detail" ? 'aria-current="true"' : ""}>
    <span class="idx">${i + 1}</span><span class="nm">${esc(s.name)}</span>
    <span class="sc" style="color:${s.status === "ready" ? col((myScore(s.data) - 300) / 6) : ""}">${s.status === "ready" ? myScore(s.data) : s.status === "loading" ? "scanning" : "retry"}</span></button></li>`).join("");
}
$("#stops").addEventListener("click", (e) => {
  const b = e.target.closest(".stn"); if (!b) return;
  const s = stops.find((x) => x.id === b.dataset.id);
  if (s?.status === "error") { s.status = "loading"; fetchScore(s); }
  select(b.dataset.id);
});
$("#compareBtn").addEventListener("click", () => { view = view === "compare" ? "detail" : "compare"; render(); });

function renderMap() {
  pinLayer.clearLayers(); poiLayer.clearLayers(); aoi = null;
  stops.forEach((s, i) => L.marker([s.lat, s.lon], { keyboard: false,
    icon: L.divIcon({ className: "", html: `<div class="pin ${s.id === active ? "on" : ""}">${i + 1}</div>`, iconSize: [30, 30], iconAnchor: [15, 15] }) })
    .bindTooltip(esc(s.name)).on("click", (e) => { L.DomEvent.stop(e); select(s.id); }).addTo(pinLayer));
  const s = cur();
  if (s) {
    const d = 1.5 / 111, dl = d / Math.cos((s.lat * Math.PI) / 180);
    aoi = L.rectangle([[s.lat - d, s.lon - dl], [s.lat + d, s.lon + dl]], { color: "#fbbf24", weight: 1.5, dashArray: "6 6", fill: true, fillOpacity: .04, interactive: false }).addTo(poiLayer);
    if (s.status === "ready") for (const [k, list] of Object.entries(s.data.evidence.pois || {})) for (const p of list)
      L.circleMarker([p.lat, p.lon], { radius: 5, color: "#111318", weight: 1.5, fillColor: POI[k][1], fillOpacity: 1 })
        .bindTooltip(`${POI[k][0]}${p.name ? ": " + esc(p.name) : ""} · ${p.km} km`).addTo(poiLayer);
  }
  placeScan();
}

function gauge(score, band) {
  const R = 70, C = 2 * Math.PI * R, arc = C * 0.75, f = score == null ? 0 : (score - 300) / 600;
  const ticks = [300, 450, 600, 750, 900].map((v) => {
    const a = (135 + ((v - 300) / 600) * 270) * Math.PI / 180;
    return `<line x1="${84 + 80 * Math.cos(a)}" y1="${84 + 80 * Math.sin(a)}" x2="${84 + 84 * Math.cos(a)}" y2="${84 + 84 * Math.sin(a)}" stroke="var(--fg-dim)" stroke-width="1.5"/>`;
  }).join("");
  return `<svg class="gauge" viewBox="0 0 168 168" role="img" aria-label="Score ${score} of 900, ${esc(band)}">
    <circle class="track" cx="84" cy="84" r="${R}" fill="none" stroke-width="12" stroke-linecap="round" stroke-dasharray="${arc} ${C}" transform="rotate(135 84 84)"/>
    <circle class="val" cx="84" cy="84" r="${R}" fill="none" stroke="${col(f * 100)}" stroke-width="12" stroke-linecap="round"
      stroke-dasharray="${arc} ${C}" stroke-dashoffset="${arc * (1 - f)}" data-off="${arc * (1 - f)}" data-arc="${arc}" transform="rotate(135 84 84)"/>
    ${ticks}<text class="score" x="84" y="92" text-anchor="middle" data-count="${score}">${score}</text>
    <text class="of" x="84" y="114" text-anchor="middle">/ 900</text></svg>`;
}

function header(s) {
  const d = s.data, elev = d?.evidence?.elevation;
  return `<div class="loc"><h1>${esc(s.name)}</h1><p>${esc(d ? d.place.split(", ").slice(1, 5).join(", ") : "Locating…")}</p>
    <div class="coords"><span><b>LAT</b> ${s.lat.toFixed(3)}</span><span><b>LON</b> ${s.lon.toFixed(3)}</span>${elev == null ? "" : `<span><b>ELEV</b> ${elev.toFixed(0)} m</span>`}<span><b>AOI</b> 3×3 km</span></div>
    <div class="hdr-actions"><button class="btn sm" data-street="${esc(s.id)}"><svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="12" cy="5" r="2.5"/><path d="M9 21v-6l-2-1 1.5-5h7L17 14l-2 1v6M9 21h6"/></svg>Street View</button>
    ${d ? `<button class="btn sm" data-share="${esc(s.id)}"><svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="18" cy="5" r="2.5"/><circle cx="6" cy="12" r="2.5"/><circle cx="18" cy="19" r="2.5"/><path d="m8.2 10.8 7.6-4.4M8.2 13.2l7.6 4.4"/></svg>Share</button>` : ""}</div></div>`;
}

const SCAN = [["jrc_gsw", "Landsat surface-water history 1984–2021"], ["sentinel1", "Sentinel-1 radar, wet vs dry"], ["sentinel2", "Sentinel-2 optical, wet vs dry"],
  ["air", "CAMS air quality, 92 days"], ["climate", "ERA5 rainfall & evaporation"], ["elevation", "Copernicus terrain model"],
  ["night_lights", "NOAA-20 VIIRS night lights"], ["osm", "OpenStreetMap infrastructure"], ["routing", "OSRM drive times"]];
let scanTimer;

function renderPanel(animate) {
  clearInterval(scanTimer);
  const s = cur(), el = $("#panel");
  if (!s) return renderEmpty();
  if (s.status === "loading") {
    const L = s.live || { sources: {}, factors: {} }, got = Object.keys(L.factors).length;
    el.innerHTML = header(s) + `<div class="gauge-wrap"><div class="skel"></div><div class="verdict"><div class="band">Scanning… ${got}/5</div>
      <p>Factors appear as soon as their satellite and open data arrive.</p></div></div>
      <div class="sec-title">Factors <small>live</small></div>
      <ul class="factors">${Object.keys(FACTORS).map((k) => L.factors[k] ? factor(k, L.factors[k]) : `<li><div class="pending"><span class="fi"><svg viewBox="0 0 24 24" aria-hidden="true">${ICON[k]}</svg></span><span>${FACTORS[k]}</span><span class="dots" aria-label="loading"><i></i><i></i><i></i></span></div></li>`).join("")}</ul>
      <ol class="log" aria-label="Data sources">${SCAN.map(([key, t]) => `<li class="${key in L.sources ? (L.sources[key] ? "done" : "fail") : "on"}">${t}</li>`).join("")}</ol>
      <p class="note">You can keep adding localities while this runs.</p>`;
    return;
  }
  if (s.status === "error") {
    el.innerHTML = header(s) + `<div class="err"><h2>Couldn't score this spot</h2><p>${esc(s.error)}</p></div>
      <div class="actions"><button class="btn primary" data-retry="${esc(s.id)}">Try again</button><button class="btn" data-remove="${esc(s.id)}">Remove</button></div>`;
    return;
  }
  const d = s.data, ev = d.evidence, missing = Object.keys(d.errors || {}), sc = myScore(d), band = bandOf(sc);
  el.innerHTML = header(s) +
    `<div class="gauge-wrap">${gauge(sc, band)}<div class="verdict"><div class="band" style="color:${col((sc - 300) / 6)}">${esc(band)}</div>
      <p>${VERDICT[band] || ""}${custom() ? ` <span class="mono" style="color:var(--fg-dim)">Weighted by your priorities (standard: ${d.score}).</span>` : ""}</p>
      ${missing.length ? `<span class="chip warn"><i></i>Partial · ${missing.map((m) => esc(m.replace(/_/g, " "))).join(", ")} offline</span>` : `<span class="chip"><i style="color:var(--good)"></i>All sources answered</span>`}</div></div>
    <div class="sec-title">Factors <small>weight</small></div>
    <ul class="factors">${Object.entries(d.factors).map(([k, f]) => factor(k, f)).join("")}</ul>
    <details class="prio"${custom() ? " open" : ""}><summary><span>Your priorities</span><small class="mono">${custom() ? "custom" : "standard"} weights</small></summary>
      <div class="sliders">${Object.keys(DEFAULT_W).map((k) => `<label><span>${FACTORS[k]}</span><input type="range" min="0" max="50" step="5" value="${W[k]}" data-w="${k}"><b class="mono">${W[k]}</b></label>`).join("")}
      <button class="btn sm" data-resetw>Reset to standard</button></div></details>
    ${ev.radar ? `<div class="sec-title">Radar through the clouds <small>Sentinel-1 · ${ev.radar.scenes} scenes</small></div>
      <div class="ba-stats"><div class="stat"><span>Water, dry ${esc(ev.radar.dry.date)}</span><b>${(ev.radar.dry.water_frac * 100).toFixed(1)}%</b></div>
        <div class="stat"><span>Water, wet ${esc(ev.radar.wet.date)}</span><b style="color:${ev.radar.expansion > .01 ? "var(--poor)" : "var(--fg)"}">${(ev.radar.wet.water_frac * 100).toFixed(1)}%</b></div></div>` : ""}
    ${ev.sentinel ? `<div class="sec-title">From orbit: dry vs after heaviest rain <small>Sentinel-2</small></div>
      <div class="ba" style="--split:50%">
        <img src="${esc(ev.sentinel.dry.image)}" alt="Dry season satellite image, ${esc(ev.sentinel.dry.date)}" width="512" height="512">
        <img class="after" src="${esc(ev.sentinel.wet.image)}" alt="After heaviest rain satellite image, ${esc(ev.sentinel.wet.date)}" width="512" height="512">
        <span class="handle"></span><span class="tag l">DRY ${esc(ev.sentinel.dry.date)}</span><span class="tag r">WET ${esc(ev.sentinel.wet.date)}</span>
        <input type="range" min="0" max="100" value="50" aria-label="Drag to compare dry and wet season images"></div>
      <div class="ba-stats"><div class="stat"><span>Water, dry season</span><b>${(ev.sentinel.dry.water_frac * 100).toFixed(1)}%</b></div>
        <div class="stat"><span>Water, after rain</span><b style="color:${ev.sentinel.expansion > .01 ? "var(--poor)" : "var(--fg)"}">${(ev.sentinel.wet.water_frac * 100).toFixed(1)}%</b></div></div>`
      : `<div class="sec-title">From orbit <small>Sentinel-2</small></div><p class="note" style="margin-top:0">No cloud-free scene after this year's heaviest rain (common in monsoon). Flood risk leans on the 40-year Landsat record instead.</p>`}
    <div class="sec-title">Air quality, 92 days <small>US AQI · CAMS</small></div><div class="chart-card">${aqiChart(ev.aqi_daily)}
      <div class="legend"><span><i style="background:var(--good)"></i>≤100</span><span><i style="background:var(--fair)"></i>101–150</span><span><i style="background:var(--poor)"></i>&gt;150 unhealthy</span></div></div>
    <div class="sec-title">Rainfall, 12 months <small>mm · ERA5</small></div><div class="chart-card">${rainChart(ev.monthly_rain)}</div>
    <div class="actions">${ready().length >= 2 ? `<button class="btn primary" data-compare>Compare shortlist</button>` : ""}<button class="btn" data-remove="${esc(s.id)}">Remove</button></div>
    <p class="note">Estimate from public satellite and open data, not a credit score or legal disclosure. Water-tanker dependence and power cuts have no open dataset, so they use the proxies listed in each factor.</p>`;
  const ba = el.querySelector(".ba input");
  if (ba) ba.addEventListener("input", () => ba.parentElement.style.setProperty("--split", `${ba.value}%`));
  el.querySelectorAll("[data-w]").forEach((r) => r.addEventListener("input", () => {
    W[r.dataset.w] = +r.value; r.nextElementSibling.textContent = r.value;
    try { localStorage.setItem("ncs.weights", JSON.stringify(W)); } catch {}
    clearTimeout(r._t); r._t = setTimeout(() => { const y = el.scrollTop; render(); $("#panel").scrollTop = y; }, 150);
  }));
  if (animate && !reduceMotion) reveal(el);
}

function factor(k, f) {
  const worst = f.metrics.filter((m) => m.score != null && m.value != null).sort((a, b) => a.score - b.score)[0];
  const lit = Math.round((f.score ?? 0) / 5);
  return `<li><details><summary>
    <span class="fi"><svg viewBox="0 0 24 24" aria-hidden="true">${ICON[k]}</svg></span>
    <span class="fname">${FACTORS[k]} <small class="mono" style="color:var(--fg-dim);font-size:11.5px">${Math.round(f.weight * 100)}%</small></span>
    <span class="fval" style="color:${col(f.score)}">${f.score == null ? "—" : Math.round(f.score)}<small>/100</small></span>
    <span class="segs" aria-hidden="true">${Array.from({ length: 20 }, (_, i) => `<i data-on="${i < lit ? 1 : 0}" style="${i < lit ? `background:${col(f.score)}` : ""}"></i>`).join("")}</span>
    <span class="fwhy">${esc(f.score == null ? "Not enough data to judge" : worst ? `${worst.label}: ${worst.value}` : "")}</span></summary>
    <div class="fbody"><table class="metrics"><tbody>${f.metrics.map((m) => `<tr><th scope="row">${esc(m.label)}</th>${m.value == null ? '<td class="na">no data</td>' : `<td style="color:${col(m.score)}">${esc(m.value)}</td>`}</tr>`).join("")}</tbody></table>
    <p class="src">${f.sources.map(esc).join(" · ")}</p></div></details></li>`;
}

// the authored moment: gauge sweeps up, score counts, factor bars fill in sequence
function reveal(el) {
  const v = el.querySelector(".gauge .val");
  if (v) { v.style.transition = "none"; v.style.strokeDashoffset = v.dataset.arc; v.getBoundingClientRect(); v.style.transition = ""; v.style.strokeDashoffset = v.dataset.off; }
  const t = el.querySelector(".gauge .score"), end = +t.dataset.count, t0 = performance.now();
  const step = (now) => { const p = Math.min(1, (now - t0) / 1000); t.textContent = Math.round(300 + (end - 300) * (1 - Math.pow(1 - p, 4))); if (p < 1) requestAnimationFrame(step); };
  requestAnimationFrame(step);
  el.querySelectorAll(".factors li").forEach((li, r) => li.querySelectorAll(".segs i[data-on='1']").forEach((i, c) => {
    const bg = i.style.background; i.style.background = "var(--off)"; setTimeout(() => (i.style.background = bg), 250 + r * 110 + c * 18);
  }));
}

function aqiChart(rows) {
  if (!rows.length) return '<p class="note">No data.</p>';
  const W = 380, H = 110, top = Math.max(200, ...rows.map((r) => r.aqi)), y = (v) => H - 16 - (v / top) * (H - 24), bw = (W - 26) / rows.length;
  return `<svg class="chart" viewBox="0 0 ${W} ${H}" role="img" aria-label="Daily AQI over 92 days">
    ${[50, 100, 150].map((v) => `<line x1="26" x2="${W}" y1="${y(v)}" y2="${y(v)}" stroke="var(--border)" stroke-dasharray="2 3"/><text x="0" y="${y(v) + 3}">${v}</text>`).join("")}
    ${rows.map((r, i) => `<rect x="${26 + i * bw}" y="${y(r.aqi)}" width="${Math.max(1, bw - 1)}" height="${H - 16 - y(r.aqi)}" rx="1" fill="${r.aqi > 150 ? "var(--poor)" : r.aqi > 100 ? "var(--fair)" : "var(--good)"}"><title>${r.d}: AQI ${r.aqi}</title></rect>`).join("")}
    <text x="26" y="${H - 2}">${rows[0].d.slice(5)}</text><text x="${W}" y="${H - 2}" text-anchor="end">${rows.at(-1).d.slice(5)}</text></svg>`;
}
function rainChart(rows) {
  if (!rows.length) return '<p class="note">No data.</p>';
  const W = 380, H = 110, max = Math.max(...rows.map((r) => r.mm), 1), bw = W / rows.length, M = "JFMAMJJASOND";
  return `<svg class="chart" viewBox="0 0 ${W} ${H}" role="img" aria-label="Monthly rainfall; wettest month ${max} mm">${rows.map((r, i) => {
    const h = (r.mm / max) * (H - 32);
    return `<rect x="${i * bw + 4}" y="${H - 16 - h}" width="${bw - 8}" height="${h}" rx="2" fill="var(--primary)" opacity="${r.mm === max ? 1 : .55}"><title>${r.m}: ${r.mm} mm</title></rect>
      <text x="${i * bw + bw / 2}" y="${H - 2}" text-anchor="middle">${M[+r.m.slice(5) - 1]}</text>${r.mm === max ? `<text x="${i * bw + bw / 2}" y="${H - 20 - h}" text-anchor="middle" style="fill:var(--fg)">${r.mm}</text>` : ""}`;
  }).join("")}</svg>`;
}

function renderEmpty() {
  const W = { "Flood risk": 25, "Air quality": 25, "Water security": 20, "Power reliability": 15, "Commute & access": 15 };
  $("#panel").innerHTML = `<div class="hero"><h1>See any neighbourhood <em>the way a satellite does</em></h1>
    <p>40 years of Landsat flood history, fresh Sentinel-2 imagery, air quality, water and power signals and drive times, condensed into one score from 300 to 900.</p></div>
    <div class="sec-title">Try a locality <small>or click the map</small></div>
    <ul class="tries">${[["Velachery, Chennai", 12.9773, 80.2209, "flood-prone"], ["Whitefield, Bengaluru", 12.9698, 77.75, "IT corridor"],
      ["Dwarka, Delhi", 28.5921, 77.046, "planned suburb"], ["Kothrud, Pune", 18.5074, 73.8077, "residential"]]
      .map(([n, la, lo, t]) => `<li><button data-add="${la},${lo}" data-name="${n.split(",")[0]}"><b>${n}</b><span>${t}</span></button></li>`).join("")}</ul>
    <div class="sec-title">How the score is weighted</div>
    <div class="weights">${Object.entries(W).map(([n, w]) => `<div><span>${n}</span><span class="w">${w}%</span><span class="bar"><i style="width:${w * 4}%"></i></span></div>`).join("")}</div>
    <p class="note">On the map, blue and green show land that floods seasonally; red and pink show lakes and wetlands lost since 1984.</p>`;
}

function message(title, msg) {
  view = "detail"; $("#compare").hidden = true;
  $("#panel").innerHTML = `<div class="err"><h2>${esc(title)}</h2><p>${esc(msg)}</p></div>
    <div class="actions">${cur() ? `<button class="btn" data-back>Back to ${esc(cur().name)}</button>` : ""}</div>`;
}

function renderCompare() {
  const rs = ready(), X = '<svg viewBox="0 0 16 16" aria-hidden="true"><path d="M4 4l8 8M12 4l-8 8"/></svg>';
  const rows = [["total", "Overall", custom() ? "your priorities" : "300–900", (s) => (myScore(s.data) - 300) / 6, (s) => myScore(s.data)],
    ...Object.entries(FACTORS).map(([k, n]) => [k, n, `${Math.round(rs[0].data.factors[k].weight * 100)}% weight`, (s) => s.data.factors[k].score, (s) => s.data.factors[k].score])];
  $("#compare").innerHTML = `<h2>Shortlist comparison</h2><p>Same 0–100 scale in every column. Gaps under 3 points are within the data's noise and count as a tie.</p>
    <div class="cgrid" style="--n:${rs.length}"><div class="h"></div>${rs.map((s) => `<div class="h"><div class="chead"><span class="idx">${stops.indexOf(s) + 1}</span><b>${esc(s.name)}</b>
      <button data-remove="${esc(s.id)}" aria-label="Remove ${esc(s.name)}">${X}</button><span>${s.data.evidence.elevation == null ? "" : `${Math.round(s.data.evidence.elevation)} m elev`}</span></div></div>`).join("")}
    ${rows.map(([k, n, sub, norm, shown]) => {
      const v = rs.map(norm), real = v.filter((x) => x != null), hi = Math.max(...real), tie = real.length > 1 && hi - Math.min(...real) < 3;
      return `<div class="rlabel"><b>${n}</b><small>${sub}</small></div>${rs.map((s, i) => `<div class="ccell ${k === "total" ? "total" : ""}">
        <span class="v" style="color:${col(v[i])}">${v[i] == null ? "—" : Math.round(shown(s))}${!tie && v[i] === hi && real.length > 1 ? '<span class="best">best</span>' : ""}</span>
        <span class="bar"><i style="width:${v[i] ?? 0}%;background:${col(v[i])}"></i></span></div>`).join("")}
        ${tie && k === "air" ? `<p class="tie">Air quality comes from a city-scale model, so localities in one city read almost the same.</p>` : ""}`;
    }).join("")}</div>`;
}

document.addEventListener("click", (e) => {
  const t = e.target.closest("[data-add],[data-remove],[data-retry],[data-compare],[data-back],[data-share],[data-street],[data-resetw],[data-closesv]");
  if (!t) return;
  if (t.dataset.share) return share(stops.find((x) => x.id === t.dataset.share));
  if (t.dataset.street) return streetView(stops.find((x) => x.id === t.dataset.street));
  if ("closesv" in t.dataset) return $("#sv")?.remove();
  if ("resetw" in t.dataset) { W = { ...DEFAULT_W }; try { localStorage.removeItem("ncs.weights"); } catch {} return render(); }
  if (t.dataset.add) { const [la, lo] = t.dataset.add.split(",").map(Number); addStop(la, lo, t.dataset.name); }
  else if (t.dataset.remove) removeStop(t.dataset.remove);
  else if (t.dataset.retry) { const s = stops.find((x) => x.id === t.dataset.retry); s.status = "loading"; fetchScore(s); render(); }
  else if ("compare" in t.dataset) { view = "compare"; render(); }
  else if ("back" in t.dataset) render();
});

// ---------- Boot ----------
stops = load().filter((s) => s?.data?.score).map((s) => ({ ...s, status: "ready" }));
active = stops.at(-1)?.id ?? null;
render();
if (cur()) map.setView([cur().lat, cur().lon], 14);
const m = location.hash.match(/^#(-?\d+\.?\d*),(-?\d+\.?\d*)$/);
if (m) addStop(+m[1], +m[2]);

// ---------- Street View: embedded with an optional Google Embed key, else open Google Maps ----------
function streetView(s) {
  if (!s) return;
  if (!GMAPS_KEY) {
    return window.open(`https://www.google.com/maps/@?api=1&map_action=pano&viewpoint=${s.lat},${s.lon}`, "_blank", "noopener");
  }
  $("#sv")?.remove();
  document.body.insertAdjacentHTML("beforeend", `<section class="sv" id="sv" aria-label="Street View of ${esc(s.name)}">
    <header><b>Street View · ${esc(s.name)}</b><button class="btn sm" data-closesv>Close</button></header>
    <iframe title="Google Street View" loading="lazy" allowfullscreen referrerpolicy="no-referrer-when-downgrade"
      src="https://www.google.com/maps/embed/v1/streetview?key=${encodeURIComponent(GMAPS_KEY)}&location=${s.lat},${s.lon}&radius=500"></iframe></section>`);
}

// ---------- Share: a score card image (WhatsApp-sized) + a deep link ----------
async function share(s) {
  if (!s?.data) return;
  const d = s.data, sc = myScore(d), band = bandOf(sc), url = `${location.origin}${location.pathname}#${s.lat},${s.lon}`;
  const text = `${s.name}: ${sc}/900 (${band}) on Neighbourhood Credit Score. ` +
    Object.entries(d.factors).map(([k, f]) => `${FACTORS[k]} ${f.score == null ? "n/a" : Math.round(f.score)}`).join(", ") + `. ${url}`;
  const blob = await card(s, sc, band);
  const file = new File([blob], `ncs-${s.name.replace(/\W+/g, "-").toLowerCase()}.png`, { type: "image/png" });
  try {
    if (navigator.canShare?.({ files: [file] })) return await navigator.share({ files: [file], text });
  } catch (e) { if (e.name === "AbortError") return; }
  const a = Object.assign(document.createElement("a"), { href: URL.createObjectURL(blob), download: file.name });
  a.click(); setTimeout(() => URL.revokeObjectURL(a.href), 5000);
  window.open(`https://wa.me/?text=${encodeURIComponent(text)}`, "_blank", "noopener");
}

async function card(s, sc, band) {
  await document.fonts.ready;
  const W_ = 1080, H = 1350, c = document.createElement("canvas"), x = c.getContext("2d");
  c.width = W_; c.height = H;
  const css = (v) => getComputedStyle(document.documentElement).getPropertyValue(v).trim();
  const tc = (v) => (v == null ? css("--off") : v >= 70 ? css("--good") : v >= 45 ? css("--fair") : css("--poor"));
  x.fillStyle = "#111318"; x.fillRect(0, 0, W_, H);
  x.strokeStyle = "#2e333d"; x.lineWidth = 1;
  for (let i = 60; i < W_; i += 60) { x.beginPath(); x.moveTo(i, 0); x.lineTo(i, H); x.stroke(); }
  for (let i = 60; i < H; i += 60) { x.beginPath(); x.moveTo(0, i); x.lineTo(W_, i); x.stroke(); }
  x.fillStyle = "#fbbf24"; x.font = "600 30px 'Fira Code'"; x.fillText("NEIGHBOURHOOD CREDIT SCORE", 80, 120);
  x.fillStyle = "#e5e7eb"; x.font = "600 76px 'Fira Sans'"; x.fillText(s.name.slice(0, 22), 80, 220);
  x.fillStyle = "#a1a1aa"; x.font = "400 30px 'Fira Sans'"; x.fillText(s.data.place.split(", ").slice(1, 3).join(", ").slice(0, 52), 80, 270);
  const cx = 300, cy = 560, R = 190, f = (sc - 300) / 600;
  x.lineCap = "round"; x.lineWidth = 34;
  x.strokeStyle = "#23272f"; x.beginPath(); x.arc(cx, cy, R, 0.75 * Math.PI, 2.25 * Math.PI); x.stroke();
  x.strokeStyle = tc(f * 100); x.beginPath(); x.arc(cx, cy, R, 0.75 * Math.PI, (0.75 + 1.5 * f) * Math.PI); x.stroke();
  x.textAlign = "center"; x.fillStyle = "#e5e7eb"; x.font = "600 120px 'Fira Code'"; x.fillText(sc, cx, cy + 40);
  x.fillStyle = "#8a8f99"; x.font = "400 32px 'Fira Code'"; x.fillText("/ 900", cx, cy + 95);
  x.textAlign = "left"; x.fillStyle = tc(f * 100); x.font = "600 64px 'Fira Sans'"; x.fillText(band, 560, 540);
  x.fillStyle = "#a1a1aa"; x.font = "400 30px 'Fira Sans'";
  wrap(x, VERDICT[band] || "", 560, 590, 440, 40);
  let y = 860;
  for (const [k, fct] of Object.entries(s.data.factors)) {
    x.fillStyle = "#e5e7eb"; x.font = "500 36px 'Fira Sans'"; x.fillText(FACTORS[k], 80, y);
    x.textAlign = "right"; x.fillStyle = tc(fct.score); x.font = "600 40px 'Fira Code'"; x.fillText(fct.score == null ? "—" : Math.round(fct.score), 1000, y); x.textAlign = "left";
    x.fillStyle = "#23272f"; x.fillRect(80, y + 18, 920, 12);
    x.fillStyle = tc(fct.score); x.fillRect(80, y + 18, 9.2 * (fct.score ?? 0), 12);
    y += 88;
  }
  x.fillStyle = "#8a8f99"; x.font = "400 24px 'Fira Code'";
  x.fillText(`${s.lat.toFixed(3)}, ${s.lon.toFixed(3)} · Landsat · Sentinel-1/2 · CAMS · VIIRS · OSM`, 80, 1300);
  return new Promise((r) => c.toBlob(r, "image/png"));
}
function wrap(x, text, X, Y, max, lh) {
  let line = "";
  for (const w of text.split(" ")) {
    if (x.measureText(line + w).width > max) { x.fillText(line, X, Y); line = ""; Y += lh; }
    line += w + " ";
  }
  x.fillText(line, X, Y);
}
