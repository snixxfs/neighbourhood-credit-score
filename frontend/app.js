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

