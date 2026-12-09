"use strict";

// ---------- helpers ----------
const $ = (id) => document.getElementById(id);
const COLORS = { home: "#7c3aed", away: "#059669", puck: "#111827", scorer: "#f59e0b" };
const RED = "#c8102e", BLUE = "#0033a0";
const GAME_TYPES = { 1: "Preseason", 2: "Regular season", 3: "Playoffs" };

async function api(path) {
  const res = await fetch(path);
  const body = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(body.error || `${res.status} ${res.statusText}`);
  return body;
}

// Enter/Space on a focused row (not on a link or button inside it).
function onActivate(fn) {
  return (e) => {
    if (e.target !== e.currentTarget || (e.key !== "Enter" && e.key !== " ")) return;
    e.preventDefault();
    // Clicking a row focuses it, so Space on the already-selected row means play/pause.
    if (e.key === " " && e.currentTarget.classList.contains("selected")) togglePlay();
    else fn();
  };
}

function setStatus(msg) { $("status").textContent = msg || ""; }

function el(tag, attrs = {}, ...children) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (k === "class") node.className = v;
    else if (k === "style") node.style.cssText = v;
    else if (k.startsWith("on")) node.addEventListener(k.slice(2), v);
    else node.setAttribute(k, v);
  }
  for (const c of children) if (c != null) node.append(c);
  return node;
}

function periodLabel(g) {
  if (g.period_type === "SO") return "SO";
  if (g.period_type === "OT") return g.period > 4 ? `${g.period - 3}OT` : "OT";
  return `P${g.period}`;
}

function finalSuffix(game) {
  return game.last_period_type && game.last_period_type !== "REG" ? ` (${game.last_period_type})` : "";
}

// ---------- state ----------
const state = {
  games: [],
  game: null,          // detail from /api/games/<id>
  goalIdx: -1,         // index into game.goals
  replay: null,        // {fps, frames, players, home_team_id, away_team_id}
  tracks: null,        // per-object {key -> [{x,y}|null per frame]}
  t: 0,                // playback position in frames (float)
  playing: true,
  lastTs: null,
  loadToken: 0,
};

// ---------- filters & game list ----------
async function init() {
  try {
    const seasons = await api("/api/seasons");
    if (!seasons.length) {
      setStatus("No games in the database yet - run workflows/databases/load_nhl.py first.");
      return;
    }
    $("season").replaceChildren(...seasons.map((s) =>
      el("option", { value: s }, `${String(s).slice(0, 4)}-${String(s).slice(6)}`)));
    await loadTeams();
    readHash();
    await loadGames();
  } catch (err) {
    setStatus(err.message);
  }
}

async function loadTeams() {
  const teams = await api(`/api/teams?season=${$("season").value}`);
  for (const id of ["team", "opponent"]) {
    const sel = $(id), keep = sel.value;
    const first = sel.options[0];
    sel.replaceChildren(first, ...teams.map((t) => el("option", { value: t.tri_code }, `${t.tri_code} - ${t.full_name || ""}`)));
    sel.value = teams.some((t) => t.tri_code === keep) ? keep : "";
  }
}

async function loadGames() {
  const params = new URLSearchParams();
  for (const id of ["season", "team", "opponent", "game_type", "date_from", "date_to"]) {
    if ($(id).value) params.set(id, $(id).value);
  }
  if ($("only_replays").checked) params.set("replays_only", "1");
  try {
    setStatus("");
    state.games = await api(`/api/games?${params}`);
    renderGames();
  } catch (err) {
    setStatus(err.message);
  }
}

function renderGames() {
  const games = state.games;
  $("game-count").textContent = `${games.length} game${games.length === 1 ? "" : "s"}` +
    ($("only_replays").checked ? " with goal replays" : "") +
    (games.length >= 500 ? " - showing the latest 500, narrow the filters" : "");
  const team = $("team").value;
  $("games").replaceChildren(...games.map((g) => {
    const played = g.home_score != null && g.away_score != null;
    const homeWon = played && g.home_score > g.away_score;
    const cls = (side) => !played ? "" : (side === "home") === homeWon ? "winner" : "loser";
    const badge = g.plays === 0 ? "plays not loaded" : `${g.goals} goals · ${g.replays} replays`;
    const li = el("li", { "data-id": g.id, tabindex: "0", role: "button", onclick: () => selectGame(g.id),
                          onkeydown: onActivate(() => selectGame(g.id)) },
      el("span", { class: "matchup" },
        el("span", { class: cls("away") }, `${g.away} ${played ? g.away_score : ""}`),
        " @ ",
        el("span", { class: cls("home") }, `${g.home} ${played ? g.home_score : ""}`),
        played ? finalSuffix(g) : ""),
      el("span", { class: "badge" }, badge),
      el("span", { class: "muted" }, `${g.game_date}${team ? (g.home === team ? " · home" : " · away") : ""}`),
      el("span", { class: "badge" }, g.game_type === 2 ? "" : GAME_TYPES[g.game_type] || ""));
    if (state.game && state.game.id === g.id) li.classList.add("selected");
    return li;
  }));
}

// ---------- game detail ----------
async function selectGame(id, goalEvent) {
  const token = ++state.loadToken;
  try {
    setStatus("");
    const game = await api(`/api/games/${id}`);
    if (token !== state.loadToken) return;
    state.game = game;
    state.goalIdx = -1;
    $("goal-title").textContent = "";
    resetPlayer();
    history.replaceState(null, "", `#game=${id}`);
    for (const li of $("games").children) li.classList.toggle("selected", Number(li.dataset.id) === id);
    renderGame();
    const idx = goalEvent != null ? game.goals.findIndex((g) => g.event_id === goalEvent) : -1;
    const first = idx >= 0 ? idx : game.goals.findIndex((g) => g.has_replay);
    if (first >= 0) selectGoal(first);
    else showPlayerMsg(game.goals.length ? "None of this game's goals have a tracking replay." :
      game.plays === 0 ? "Play-by-play for this game isn't loaded yet (load_nhl.py plays ...)." : "No goals in this game.");
  } catch (err) {
    setStatus(err.message);
  }
}

function renderGame() {
  const g = state.game;
  $("empty").hidden = true;
  $("game").hidden = false;
  $("away-abbr").textContent = g.away; $("away-name").textContent = g.away_name || "";
  $("home-abbr").textContent = g.home; $("home-name").textContent = g.home_name || "";
  $("away-score").textContent = g.away_score ?? "-";
  $("home-score").textContent = g.home_score ?? "-";
  $("game-meta").textContent = [g.game_date, g.venue, GAME_TYPES[g.game_type], finalSuffix(g).trim()]
    .filter(Boolean).join(" · ");
  $("legend").replaceChildren(
    el("span", { style: `--c:${COLORS.away}` }, g.away),
    el("span", { style: `--c:${COLORS.home}` }, g.home),
    el("span", { style: `--c:${COLORS.puck}` }, "Puck"),
    el("span", { style: `--c:transparent;--b:2px solid ${COLORS.scorer}` }, "Scorer"));
  $("goals").replaceChildren(...g.goals.map((goal, i) => {
    const color = goal.team === g.home ? COLORS.home : COLORS.away;
    const li = el("li", { style: `--c:${color}`, class: goal.has_replay ? "" : "no-replay",
                          title: goal.has_replay ? "Play replay" : "No tracking replay for this goal",
                          tabindex: goal.has_replay ? "0" : "-1", role: "button",
                          onclick: () => goal.has_replay && selectGoal(i),
                          onkeydown: onActivate(() => goal.has_replay && selectGoal(i)) },
      el("span", { class: "when" }, `${periodLabel(goal)} ${goal.period_type === "SO" ? "" : goal.time_in_period}`),
      el("span", { class: "who" },
        `${goal.team} · ${goal.scorer || (goal.scorer_id ? `#${goal.scorer_id}` : "Unknown")}`,
        goal.shot_type ? el("span", { class: "assists" }, ` (${goal.shot_type})`) : null,
        el("br"),
        el("span", { class: "assists" }, goal.assists.length ? `Assists: ${goal.assists.join(", ")}` : "Unassisted")),
      el("span", { class: "after" },
        el("b", {}, `${g.away} ${goal.away_score ?? "?"} - ${goal.home_score ?? "?"} ${g.home}`),
        el("br"),
        goal.highlight_url ? el("a", { href: goal.highlight_url, target: "_blank", rel: "noopener",
                                       onclick: (e) => e.stopPropagation() }, "Video ↗") : ""));
    return li;
  }));
}

async function selectGoal(i) {
  const g = state.game, goal = g.goals[i];
  state.goalIdx = i;
  [...$("goals").children].forEach((li, j) => li.classList.toggle("selected", j === i));
  $("goal-title").textContent = `${periodLabel(goal)} ${goal.time_in_period} · ${goal.team} goal by ` +
    `${goal.scorer || "unknown"}${goal.goalie ? ` on ${goal.goalie}` : ""}`;
  history.replaceState(null, "", `#game=${g.id}&goal=${goal.event_id}`);
  resetPlayer();
  showPlayerMsg("Loading replay...");
  const token = ++state.loadToken;
  try {
    const replay = await api(`/api/games/${g.id}/goals/${goal.event_id}/replay`);
    if (token !== state.loadToken) return;
    if (!replay.frames.length) throw new Error("The replay has no frames.");
    state.replay = replay;
    state.tracks = buildTracks(replay.frames);
    state.t = 0;
    state.playing = true;
    $("play").textContent = "Pause";
    $("scrub").max = replay.frames.length - 1;
    for (const id of ["play", "scrub"]) $(id).disabled = false;
    showPlayerMsg(null);
  } catch (err) {
    if (token === state.loadToken) showPlayerMsg(err.message);
  }
}

function resetPlayer() {
  state.replay = state.tracks = null;
  state.t = 0;
  $("clock").textContent = "";
  $("scrub").max = 0;
  $("scrub").value = 0;
  for (const id of ["play", "scrub"]) $(id).disabled = true;
}

function step(delta) {
  const goals = state.game?.goals || [];
  for (let k = 1; k <= goals.length; k++) {
    const i = (state.goalIdx + delta * k + goals.length * k) % goals.length;
    if (goals[i].has_replay) return selectGoal(i);
  }
}

function showPlayerMsg(msg) {
  $("player-msg").hidden = !msg;
  $("player-msg").textContent = msg || "";
  if (msg) drawFrame();
}

// ---------- replay data ----------
function objKey(o) { return o.team_id == null ? "puck" : String(o.player_id ?? `${o.team_id}-${o.number}`); }

function buildTracks(frames) {
  const tracks = {};
  frames.forEach((objs, i) => {
    for (const o of objs) {
      const k = objKey(o);
      if (!tracks[k]) tracks[k] = { team_id: o.team_id, number: o.number, player_id: o.player_id, pts: new Array(frames.length).fill(null) };
      tracks[k].pts[i] = { x: o.x, y: o.y };
    }
  });
  return tracks;
}

function posAt(track, t) {
  const i = Math.floor(t), f = t - i;
  const a = track.pts[i], b = track.pts[i + 1];
  if (!a) return null;
  if (!b || f === 0) return a;
  return { x: a.x + (b.x - a.x) * f, y: a.y + (b.y - a.y) * f };
}

// ---------- rink drawing (feet, origin at center ice; mirrors nhl_analytics/rink.py) ----------
const HALF_L = 100, HALF_W = 42.5, CORNER = 28, PAD = 2;
const canvas = $("rink"), ctx = canvas.getContext("2d");
let rinkLayer = null, scale = 1;

function toPx(x, y) { return [(x + HALF_L + PAD) * scale, (HALF_W + PAD - y) * scale]; }

function sizeCanvas() {
  const dpr = window.devicePixelRatio || 1;
  const cssW = canvas.clientWidth || 800;
  const cssH = cssW * (2 * HALF_W + 2 * PAD) / (2 * HALF_L + 2 * PAD);
  canvas.style.height = `${cssH}px`;
  canvas.width = Math.round(cssW * dpr);
  canvas.height = Math.round(cssH * dpr);
  scale = canvas.width / (2 * HALF_L + 2 * PAD);
  rinkLayer = drawRink();
  drawFrame();
}

function drawRink() {
  const off = document.createElement("canvas");
  off.width = canvas.width; off.height = canvas.height;
  const c = off.getContext("2d");
  const lw = (ft) => Math.max(1, ft * scale);
  const line = (x1, y1, x2, y2, color, w) => {
    c.beginPath(); c.moveTo(...toPx(x1, y1)); c.lineTo(...toPx(x2, y2));
    c.strokeStyle = color; c.lineWidth = w; c.stroke();
  };
  const circle = (x, y, r, opts) => {
    c.beginPath(); c.arc(...toPx(x, y), r * scale, 0, 2 * Math.PI);
    if (opts.fill) { c.fillStyle = opts.fill; c.fill(); }
    if (opts.stroke) { c.strokeStyle = opts.stroke; c.lineWidth = opts.w || lw(0.3); c.stroke(); }
  };
  // ice + boards
  const [x0, y0] = toPx(-HALF_L, HALF_W);
  c.beginPath(); c.roundRect(x0, y0, 2 * HALF_L * scale, 2 * HALF_W * scale, CORNER * scale);
  c.fillStyle = "#ffffff"; c.fill();
  c.save(); c.clip();
  line(0, -HALF_W, 0, HALF_W, RED, lw(1));
  for (const s of [-1, 1]) line(s * 25, -HALF_W, s * 25, HALF_W, BLUE, lw(1));
  const dx = 89 - (HALF_L - CORNER), yEdge = (HALF_W - CORNER) + Math.sqrt(CORNER ** 2 - dx ** 2);
  for (const s of [-1, 1]) line(s * 89, -yEdge, s * 89, yEdge, RED, lw(0.17));
  circle(0, 0, 15, { stroke: BLUE });
  const ends = [];
  for (const sx of [-1, 1]) for (const sy of [-1, 1]) ends.push([sx * 69, sy * 22]);
  for (const [cx, cy] of ends) {
    circle(cx, cy, 15, { stroke: RED });
    for (const hx of [-2.875, 2.875]) for (const sy of [-1, 1]) {
      const yy = cy + sy * Math.sqrt(15 ** 2 - hx ** 2);
      line(cx + hx, yy, cx + hx, yy + sy * 2, RED, lw(0.3));
    }
  }
  for (const [cx, cy] of ends) circle(cx, cy, 1, { fill: RED });
  for (const sx of [-1, 1]) for (const sy of [-1, 1]) circle(sx * 20, sy * 22, 1, { fill: RED });
  circle(0, 0, 0.5, { fill: BLUE });
  for (const s of [-1, 1]) {   // creases face center ice
    c.beginPath(); c.moveTo(...toPx(s * 89, 0));
    c.arc(...toPx(s * 89, 0), 6 * scale, s > 0 ? Math.PI / 2 : -Math.PI / 2, s > 0 ? 3 * Math.PI / 2 : Math.PI / 2);
    c.closePath(); c.fillStyle = "rgba(142,202,230,.6)"; c.fill();
    line(s * 89, -3, s * 89 + s * 3.3, -3, RED, lw(0.2));  // goal frame (6 ft wide, behind the line)
    line(s * 89, 3, s * 89 + s * 3.3, 3, RED, lw(0.2));
    line(s * 89 + s * 3.3, -3, s * 89 + s * 3.3, 3, RED, lw(0.2));
  }
  c.restore();
  c.beginPath(); c.roundRect(x0, y0, 2 * HALF_L * scale, 2 * HALF_W * scale, CORNER * scale);
  c.strokeStyle = "#111"; c.lineWidth = lw(0.6); c.stroke();
  return off;
}

function drawFrame() {
  if (!rinkLayer) return;
  ctx.clearRect(0, 0, canvas.width, canvas.height);
  ctx.drawImage(rinkLayer, 0, 0);
  const r = state.replay;
  if (!r || !state.tracks) return;
  const t = Math.min(state.t, r.frames.length - 1);
  const goal = state.game.goals[state.goalIdx];
  const colorOf = (tr) => tr.team_id == null ? COLORS.puck : tr.team_id === r.home_team_id ? COLORS.home : COLORS.away;
  const tracks = Object.values(state.tracks).sort((a, b) => (a.team_id == null) - (b.team_id == null)); // puck last

  if ($("trails").checked) {
    const trail = 25;  // frames (2.5 s)
    for (const tr of tracks) {
      ctx.beginPath();
      let started = false;
      for (let i = Math.max(0, Math.floor(t) - trail); i <= Math.floor(t); i++) {
        const p = tr.pts[i];
        if (!p) { started = false; continue; }
        const [px, py] = toPx(p.x, p.y);
        started ? ctx.lineTo(px, py) : ctx.moveTo(px, py);
        started = true;
      }
      const p = posAt(tr, t);
      if (p && started) ctx.lineTo(...toPx(p.x, p.y));
      ctx.strokeStyle = colorOf(tr);
      ctx.globalAlpha = tr.team_id == null ? 0.6 : 0.3;
      ctx.lineWidth = Math.max(1, (tr.team_id == null ? 0.5 : 0.7) * scale);
      ctx.stroke();
      ctx.globalAlpha = 1;
    }
  }

  const showNumbers = $("numbers").checked;
  for (const tr of tracks) {
    const p = posAt(tr, t);
    if (!p) continue;
    const [px, py] = toPx(p.x, p.y);
    ctx.beginPath();
    if (tr.team_id == null) {
      ctx.arc(px, py, Math.max(3, 0.9 * scale), 0, 2 * Math.PI);
      ctx.fillStyle = COLORS.puck; ctx.fill();
      ctx.strokeStyle = "#fff"; ctx.lineWidth = Math.max(1, 0.25 * scale); ctx.stroke();
      continue;
    }
    const rad = Math.max(6, 2.2 * scale);
    ctx.arc(px, py, rad, 0, 2 * Math.PI);
    ctx.fillStyle = colorOf(tr); ctx.fill();
    const isScorer = goal && tr.player_id != null && Number(tr.player_id) === goal.scorer_id;
    ctx.strokeStyle = isScorer ? COLORS.scorer : "#fff";
    ctx.lineWidth = isScorer ? Math.max(2, 0.8 * scale) : Math.max(1, 0.25 * scale);
    ctx.stroke();
    if (showNumbers && tr.number != null) {
      ctx.fillStyle = "#fff";
      ctx.font = `600 ${Math.round(rad * 1.05)}px system-ui, sans-serif`;
      ctx.textAlign = "center"; ctx.textBaseline = "middle";
      ctx.fillText(String(tr.number), px, py + 0.5);
    }
  }

  const total = (r.frames.length - 1) / r.fps;
  $("clock").textContent = `${(t / r.fps).toFixed(1)} / ${total.toFixed(1)} s`;
  $("scrub").value = Math.floor(t);
}

// ---------- playback loop ----------
function tick(ts) {
  const r = state.replay;
  if (r && state.playing && state.lastTs != null) {
    state.t += ((ts - state.lastTs) / 1000) * r.fps * Number($("speed").value);
    const end = r.frames.length - 1;
    if (state.t > end + r.fps) state.t = 0;  // hold the last frame for 1 s, then loop
  }
  state.lastTs = ts;
  if (r) drawFrame();
  requestAnimationFrame(tick);
}

function togglePlay() {
  state.playing = !state.playing;
  $("play").textContent = state.playing ? "Pause" : "Play";
}

// ---------- deep links ----------
function readHash() {
  const h = new URLSearchParams(location.hash.slice(1));
  if (h.get("game")) selectGame(Number(h.get("game")), h.get("goal") ? Number(h.get("goal")) : null);
}

// ---------- wiring ----------
$("season").addEventListener("change", async () => { await loadTeams(); loadGames(); });
for (const id of ["team", "opponent", "game_type", "date_from", "date_to"]) $(id).addEventListener("change", loadGames);
$("only_replays").addEventListener("change", loadGames);
$("filters").addEventListener("submit", (e) => e.preventDefault());
$("play").addEventListener("click", togglePlay);
$("prev").addEventListener("click", () => step(-1));
$("next").addEventListener("click", () => step(1));
$("scrub").addEventListener("input", (e) => { state.t = Number(e.target.value); state.playing = false; $("play").textContent = "Play"; drawFrame(); });
for (const id of ["trails", "numbers"]) $(id).addEventListener("change", drawFrame);
document.addEventListener("keydown", (e) => {
  if (e.defaultPrevented) return;
  const focus = document.activeElement;
  if (e.key === " " && (["BUTTON", "A"].includes(focus.tagName) || focus.getAttribute("role") === "button")) return;
  if (["INPUT", "SELECT"].includes(focus.tagName) && e.key !== " ") return;
  if (e.key === " ") { e.preventDefault(); togglePlay(); }
  else if (e.key === "ArrowRight") step(1);
  else if (e.key === "ArrowLeft") step(-1);
});
new ResizeObserver(sizeCanvas).observe(canvas);
requestAnimationFrame(tick);
init();
