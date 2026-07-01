/* mem2skills demo — vanilla SPA, no build step */
'use strict';

const API = (p, opts) => fetch(`/api${p}`, opts).then(r => {
  if (!r.ok) throw new Error(`${p} → ${r.status}`);
  return r.json();
});
const el = document.getElementById('app');

// ---- tiny helpers ----------------------------------------------------------
const esc = (s) => String(s ?? '').replace(/[&<>"']/g, c => (
  { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
const num = (n) => (n ?? 0).toLocaleString();
const pct = (n) => `${Math.round((n ?? 0) * 100)}%`;
const f3 = (n) => (n == null ? '—' : Number(n).toFixed(3));

function scoreBar(score) {
  const v = Math.max(0, Math.min(1, score ?? 0));
  return `<span class="score"><span class="bar"><i style="width:${v * 100}%"></i></span>
          <span class="n">${f3(score)}</span></span>`;
}
function stateBadge(state) { return `<span class="badge ${esc(state)}">${esc(state)}</span>`; }
function tierBadge(tier) { return tier ? `<span class="badge ${esc(tier)}">${esc(tier)}</span>` : ''; }

let META = null;
const STAGE_CLR = { mine: 'mine', abstract: 'abstract', rlvr: 'rlvr', game: 'game', curate: 'curate' };

// ---- routing ---------------------------------------------------------------
const ROUTES = [
  ['overview', 'Overview', renderOverview],
  ['pipeline', 'Pipeline', renderPipeline],
  ['sessions', 'Sessions', renderSessions],
  ['episodes', 'Episodes', renderEpisodes],
  ['patterns', 'Patterns', renderPatterns],
  ['skills', 'Skills', renderSkills],
  ['lifecycle', 'Lifecycle', renderLifecycle],
  ['verify', 'Live Verify', renderVerify],
  ['honesty', 'Honesty Map', renderHonesty],
];

function buildNav() {
  const nav = document.getElementById('nav');
  nav.innerHTML = ROUTES.map(([id, label]) =>
    `<button class="nav-btn" data-route="${id}">${label}</button>`).join('');
  nav.querySelectorAll('.nav-btn').forEach(b =>
    b.onclick = () => { location.hash = b.dataset.route; });
}

function currentRoute() {
  const id = (location.hash || '#overview').slice(1).split('/')[0];
  return ROUTES.find(r => r[0] === id) || ROUTES[0];
}

async function route() {
  const [id, , fn] = currentRoute();
  document.querySelectorAll('.nav-btn').forEach(b =>
    b.classList.toggle('active', b.dataset.route === id));
  el.innerHTML = '<div class="loading">Loading…</div>';
  try {
    await fn();
  } catch (e) {
    el.innerHTML = `<div class="empty">Failed to load: ${esc(e.message)}</div>`;
  }
  window.scrollTo(0, 0);
}

// ---- views -----------------------------------------------------------------

async function renderOverview() {
  const [ov, vp] = [await API('/overview'), META.value_prop];
  const c = ov.counts;
  const stat = (cls, v, l) => `<div class="stat ${cls}"><div class="v">${v}</div><div class="l">${l}</div></div>`;

  const maxPt = Math.max(1, ...ov.pattern_types.map(p => p.c));
  const ptRows = ov.pattern_types.map(p => `
    <div class="row">
      <div class="k">${esc(p.pattern_type)}</div>
      <div class="track"><i style="width:${p.c / maxPt * 100}%; background:var(--accent)"></i></div>
      <div class="vv">${num(p.c)}</div>
    </div>`).join('');

  const maxTool = Math.max(1, ...ov.top_tools.map(t => t.c));
  const toolRows = ov.top_tools.slice(0, 10).map(t => {
    const okrate = t.c ? (t.ok / t.c) : 1;
    return `<div class="row">
      <div class="k">${esc(t.tool_name)}</div>
      <div class="track"><i style="width:${t.c / maxTool * 100}%; background:${okrate > .9 ? 'var(--rlvr)' : 'var(--game)'}"></i></div>
      <div class="vv">${num(t.c)}</div>
    </div>`;
  }).join('');

  el.innerHTML = `
  <div class="view">
    <section class="hero">
      <h1>Turn agent <span class="grad">memory</span> into verified, reusable <span class="grad">skills</span></h1>
      <div class="tagline">${esc(vp.tagline)}</div>
      <div class="prob-sol">
        <div class="card prob"><h3>✕ The problem</h3><p>${esc(vp.problem)}</p></div>
        <div class="card sol"><h3>✓ What mem2skills does</h3><p>${esc(vp.solution)}</p></div>
      </div>
      <div class="principles">
        ${vp.principles.map(p => `<div class="principle"><span class="ic">◆</span><span>${esc(p)}</span></div>`).join('')}
      </div>
    </section>

    <section>
      <h2 class="section-title">Live from your data</h2>
      <div class="stats">
        ${stat('s-sessions', num(c.sessions), 'Sessions mined')}
        ${stat('s-episodes', num(c.episodes), 'Episodes')}
        ${stat('s-patterns', num(c.patterns), 'Patterns')}
        ${stat('s-skills', num(c.skills_total), 'Skills synthesised')}
        ${stat('s-active', num(c.skills_active), 'Active skills')}
        ${stat('s-projects', num(c.projects), 'Projects')}
      </div>
    </section>

    <section class="col2">
      <div class="card">
        <h2 class="section-title">Pattern types discovered</h2>
        <div class="dist">${ptRows || '<div class="empty">No patterns</div>'}</div>
      </div>
      <div class="card">
        <h2 class="section-title">Top tools observed <span class="faint">(green = high success)</span></h2>
        <div class="dist">${toolRows || '<div class="empty">No tool uses</div>'}</div>
      </div>
    </section>

    <section>
      <div class="callout"><span class="ic">→</span><div>
        Explore the <a href="#pipeline" class="link">5-stage pipeline</a> that produced these skills,
        open the <a href="#skills" class="link">Skill Explorer</a> to inspect provenance and the generated
        <span class="mono">SKILL.md</span>, or run the <a href="#verify" class="link">real RLVR verifier</a> yourself.
      </div></div>
    </section>
  </div>`;
  wireLinks();
}

async function renderPipeline() {
  const stages = META.stages;
  const flow = stages.map(s => `
    <div class="stage" data-k="${s.key}">
      ${s.key === 'game' ? '<span class="opt">opt-in</span>' : ''}
      <div class="num">${s.n}</div>
      <div class="nm">${esc(s.name)}</div>
      <div class="cmd">${esc(s.cmd)}</div>
      <div class="io"><span class="arrow">in ◂</span> ${esc(s.input)}</div>
      <div class="io"><span class="arrow">out ▸</span> ${esc(s.output)}</div>
      <div class="bl">${esc(s.blurb)}</div>
    </div>`).join('');

  el.innerHTML = `
  <div class="view">
    <section>
      <h2 class="section-title">The memory → skills pipeline</h2>
      <p class="muted" style="max-width:760px;margin-top:-6px">
        Each stage consumes the previous stage's output and advances a typed <span class="mono">Skill IR</span>
        through a lifecycle: <span class="mono">candidate → rlvr_passed → admitted</span>. The whole chain runs
        offline on your machine.
      </p>
      <div class="flow">${flow}</div>
    </section>

    <section class="card hl">
      <h2 class="section-title">What flows through</h2>
      <div class="arrow-flow" style="flex-wrap:wrap;gap:14px;line-height:2.4">
        <span class="st" style="color:var(--mine)">session .jsonl</span> →
        <span class="st" style="color:var(--abstract)">EpisodeBundle</span> →
        <span class="st" style="color:var(--accent)">Skill IR (candidate)</span> →
        <span class="st" style="color:var(--rlvr)">rlvr_passed</span> →
        <span class="st" style="color:var(--curate)">admitted</span> →
        <span class="st">SKILL.md / 5 frameworks</span>
      </div>
      <p class="muted" style="margin-bottom:0">
        Click a stage above for its command. The <a href="#verify" class="link">Live Verify</a> tab runs Stage 3
        (RLVR) for real; the <a href="#honesty" class="link">Honesty Map</a> shows which parts of each stage are
        fully implemented vs. placeholder.
      </p>
    </section>
  </div>`;
  el.querySelectorAll('.stage').forEach(s => {
    const k = s.dataset.k;
    if (k === 'rlvr') s.onclick = () => { location.hash = 'verify'; };
    else s.onclick = () => { location.hash = 'honesty'; };
  });
  wireLinks();
}

async function renderSessions() {
  const rows = await API('/sessions?limit=40');
  el.innerHTML = `
  <div class="view">
    <section>
      <h2 class="section-title">Raw material · ${rows.length} sessions</h2>
      <p class="muted" style="max-width:740px;margin-top:-6px">
        Claude Code session logs from <span class="mono">~/.claude/projects/</span>. Message and tool-use counts
        are computed live. These are the episodes' source.
      </p>
      <div class="t-wrap"><table>
        <thead><tr><th>Project</th><th>Branch</th><th>Messages</th><th>Tool uses</th></tr></thead>
        <tbody>${rows.map(s => `
          <tr><td class="name">${esc(s.project_name)}</td>
              <td class="mono faint">${esc(s.git_branch || '—')}</td>
              <td class="mono">${num(s.messages)}</td>
              <td class="mono">${num(s.tool_uses)}</td></tr>`).join('')}
        </tbody>
      </table></div>
    </section>
  </div>`;
}

async function renderEpisodes() {
  const rows = await API('/episodes?limit=30');
  const sig = (s) => {
    const good = ['user_thanks', 'tests_passed', 'exit_zero'].includes(s);
    return `<span class="badge ${good ? 'active' : 'retired'}">${esc(s)}</span>`;
  };
  el.innerHTML = `
  <div class="view">
    <section>
      <h2 class="section-title">Episodes · goal-bounded slices (Stage 1 output)</h2>
      <p class="muted" style="max-width:740px;margin-top:-6px">
        Each session is segmented into episodes with a recovered <em>intent</em> and a classified
        <em>success signal</em>. Click one to see its redacted tool-call trace.
      </p>
      <div class="t-wrap"><table>
        <thead><tr><th>Intent</th><th>Project</th><th>Signal</th><th>Calls</th></tr></thead>
        <tbody>${rows.map(e => `
          <tr class="clickable" data-id="${esc(e.episode_id)}">
            <td>${esc(e.task_intent || '(no intent recovered)')}</td>
            <td class="mono faint">${esc(e.project_name)}</td>
            <td>${sig(e.success_signal)}</td>
            <td class="mono">${num(e.tool_call_count)}</td></tr>`).join('')}
        </tbody>
      </table></div>
    </section>
  </div>`;
  el.querySelectorAll('tr.clickable').forEach(tr =>
    tr.onclick = () => openEpisode(tr.dataset.id));
}

async function openEpisode(id) {
  const d = await API(`/episodes/${encodeURIComponent(id)}`);
  const calls = (d.tool_calls || []).map(tc => {
    const ok = tc.exit_code === 0 || tc.exit_code == null;
    const cmd = tc.command ? `<pre class="code">${esc(tc.command)}</pre>` : '';
    const exc = tc.excerpt ? `<div class="faint mono" style="font-size:11px;margin-top:4px">${esc(tc.excerpt)}</div>` : '';
    const err = tc.error ? `<div style="color:var(--bad);font-size:12px">${esc(tc.error)}</div>` : '';
    return `<div style="margin-bottom:12px">
      <span class="badge ${ok ? 'active' : 'stale'}" style="font-size:10px">${esc(tc.tool)}${tc.exit_code != null ? ' · exit ' + tc.exit_code : ''}</span>
      ${tc.description ? `<span class="faint" style="font-size:12px;margin-left:6px">${esc(tc.description)}</span>` : ''}
      ${cmd}${err}${exc}
    </div>`;
  }).join('');
  openDrawer(`
    <h3>episode</h3>
    <div class="faint mono" style="font-size:12px">${esc(d.episode_id)}</div>
    <dl class="kv">
      <dt>project</dt><dd>${esc(d.project_name)}</dd>
      <dt>signal</dt><dd>${esc(d.success_signal)}</dd>
      <dt>intent</dt><dd style="white-space:pre-wrap">${esc((d.task_intent || '').slice(0, 400))}</dd>
      <dt>outcome</dt><dd style="white-space:pre-wrap">${esc((d.observable_outcome || '').slice(0, 300))}</dd>
    </dl>
    <div class="sub">Tool-call trace · ${d.tool_calls.length} calls (redacted)</div>
    ${calls || '<div class="empty">No tool calls</div>'}
  `);
}

async function renderPatterns() {
  const rows = await API('/patterns?limit=80');
  const types = [...new Set(rows.map(r => r.pattern_type))];
  const counts = {};
  rows.forEach(r => counts[r.pattern_type] = (counts[r.pattern_type] || 0) + 1);
  el.innerHTML = `
  <div class="view">
    <section>
      <h2 class="section-title">Patterns mined from sessions (Stage 2 input)</h2>
      <p class="muted" style="max-width:740px;margin-top:-6px">
        Recurring behaviour, scored and typed. A shared triviality gate filters at the source:
        routine commands (<span class="mono">ls</span>, <span class="mono">cat</span>,
        <span class="mono">git status</span>…) never become patterns, failures of trivial commands
        don't seed error-recovery, and low-signal file co-edits are gated out by default.
        What survives — classified error-recoveries, build/test procedures, distinctive tool
        workflows — is what feeds skill abstraction.
      </p>
      <div class="chips">
        <button class="chip active" data-t="">All<span class="c">${rows.length}</span></button>
        ${types.map(t => `<button class="chip" data-t="${esc(t)}">${esc(t)}<span class="c">${counts[t]}</span></button>`).join('')}
      </div>
      <div class="t-wrap"><table>
        <thead><tr><th>Description</th><th>Type</th><th>Freq</th><th>Score</th><th>Gate</th></tr></thead>
        <tbody id="ptbody"></tbody>
      </table></div>
    </section>
  </div>`;
  const body = document.getElementById('ptbody');
  // gated === true ⇒ the real pipeline's triviality gate blocks this pattern
  // from ever minting a skill (legacy rows are kept for provenance only).
  const gateBadge = (g) => g === true
    ? '<span class="badge retired" title="Triviality gate: synthesis skips this pattern">✕ gated</span>'
    : g === false
      ? '<span class="badge active" title="Passes the triviality gate — eligible for synthesis">✓ eligible</span>'
      : '<span class="faint">—</span>';
  const draw = (filter) => {
    const f = rows.filter(r => !filter || r.pattern_type === filter);
    body.innerHTML = f.map(p => `
      <tr ${p.gated === true ? 'style="opacity:.55"' : ''}><td>${esc(p.description)}</td>
          <td><span class="badge pt">${esc(p.pattern_type)}</span></td>
          <td class="mono">${num(p.frequency)}</td>
          <td>${scoreBar(p.score)}</td>
          <td>${gateBadge(p.gated)}</td></tr>`).join('')
      || '<tr><td colspan="5" class="empty">No patterns of this type</td></tr>';
  };
  draw('');
  el.querySelectorAll('.chip').forEach(ch => ch.onclick = () => {
    el.querySelectorAll('.chip').forEach(c => c.classList.remove('active'));
    ch.classList.add('active'); draw(ch.dataset.t);
  });
}

async function renderSkills() {
  const rows = await API('/skills?limit=300');
  const byState = { active: [], staged: [], retired: [] };
  rows.forEach(r => (byState[r.state] || (byState[r.state] = [])).push(r));
  el.innerHTML = `
  <div class="view">
    <section>
      <h2 class="section-title">Skill Explorer · ${rows.length} skills</h2>
      <p class="muted" style="max-width:760px;margin-top:-6px">
        Every synthesised skill with its lifecycle state, decay tier, and score. Click a skill to see its
        <strong>provenance</strong> (source pattern + sessions), <strong>lifecycle transitions</strong>, and the
        actual generated <span class="mono">SKILL.md</span>.
      </p>
      <div class="chips">
        <button class="chip active" data-s="">All<span class="c">${rows.length}</span></button>
        <button class="chip" data-s="active">Active<span class="c">${(byState.active || []).length}</span></button>
        <button class="chip" data-s="staged">Staged<span class="c">${(byState.staged || []).length}</span></button>
        <button class="chip" data-s="retired">Retired<span class="c">${(byState.retired || []).length}</span></button>
      </div>
      <div class="t-wrap"><table>
        <thead><tr><th>Skill</th><th>State</th><th>Tier</th><th>Freq</th><th>Score</th></tr></thead>
        <tbody id="skbody"></tbody>
      </table></div>
    </section>
  </div>`;
  const body = document.getElementById('skbody');
  const draw = (filter) => {
    const f = rows.filter(r => !filter || r.state === filter);
    body.innerHTML = f.map(s => `
      <tr class="clickable" data-id="${esc(s.skill_id)}">
        <td class="name">${s.pinned ? '<span class="pin">📌</span> ' : ''}${esc(s.skill_name)}</td>
        <td>${stateBadge(s.state)}</td>
        <td>${tierBadge(s.tier)}</td>
        <td class="mono">${num(s.frequency)}</td>
        <td>${scoreBar(s.score)}</td></tr>`).join('')
      || '<tr><td colspan="5" class="empty">No skills</td></tr>';
    body.querySelectorAll('tr.clickable').forEach(tr =>
      tr.onclick = () => openSkill(tr.dataset.id));
  };
  draw('');
  el.querySelectorAll('.chip').forEach(ch => ch.onclick = () => {
    el.querySelectorAll('.chip').forEach(c => c.classList.remove('active'));
    ch.classList.add('active'); draw(ch.dataset.s);
  });
}

async function openSkill(id) {
  const d = await API(`/skills/${encodeURIComponent(id)}`);
  const s = d.skill;
  const prov = d.pattern ? `
    <div class="sub">Provenance · source pattern</div>
    <div class="card" style="padding:14px">
      <div>${esc(d.pattern.description)}</div>
      <dl class="kv" style="margin-bottom:0">
        <dt>type</dt><dd>${esc(d.pattern.pattern_type)}</dd>
        <dt>pattern score</dt><dd>${f3(d.pattern.score)}</dd>
        <dt>frequency</dt><dd>${num(d.pattern.frequency)}</dd>
        <dt>source sessions</dt><dd>${num((d.pattern.session_ids || []).length)}</dd>
      </dl>
    </div>` : '';

  const trans = (d.transitions || []).length ? `
    <div class="sub">Lifecycle · ${d.transitions.length} transition(s)</div>
    <div class="timeline">
      ${d.transitions.map(t => `
        <div class="tl-item to-${esc(t.to_state)}">
          <div class="tl-head"><span class="arrow-flow">
            <span class="st">${esc(t.from_state)}</span> → <span class="st">${esc(t.to_state)}</span>
          </span></div>
          <div class="tl-meta">${esc(t.reason || '')} · ${esc(t.transitioned_at || '')}</div>
        </div>`).join('')}
    </div>` : '';

  const md = d.skill_md ? `
    <div class="sub">Generated SKILL.md</div>
    <pre class="code">${esc(d.skill_md)}</pre>` :
    `<div class="sub">Generated SKILL.md</div><div class="empty">Not found on disk (DB record only)</div>`;

  openDrawer(`
    <h3>${esc(s.skill_name)}</h3>
    <div style="margin:8px 0">${stateBadge(s.state)} ${tierBadge(s.tier)} ${s.pinned ? '<span class="badge fresh">📌 pinned</span>' : ''}</div>
    <dl class="kv">
      <dt>score</dt><dd>${scoreBar(s.score)}</dd>
      <dt>frequency</dt><dd>${num(s.frequency)}</dd>
      <dt>version</dt><dd>${esc(s.version)}</dd>
      <dt>source</dt><dd>${esc(s.source_type || '—')}</dd>
      <dt>tools</dt><dd>${esc((s.allowed_tools || []).join(', ') || '—')}</dd>
      <dt>projects</dt><dd>${esc((s.source_projects || []).join(', ') || '—')}</dd>
    </dl>
    ${s.description ? `<p class="muted">${esc(s.description)}</p>` : ''}
    ${prov}
    ${trans}
    ${md}
  `);
}

async function renderLifecycle() {
  const d = await API('/lifecycle');
  const edges = Object.entries(d.transition_edges || {});
  const maxE = Math.max(1, ...edges.map(([, c]) => c));
  const edgeRows = edges.map(([e, c]) => `
    <div class="row">
      <div class="k">${esc(e)}</div>
      <div class="track"><i style="width:${c / maxE * 100}%; background:${e.includes('active') ? 'var(--good)' : 'var(--text-faint)'}"></i></div>
      <div class="vv">${num(c)}</div>
    </div>`).join('');

  const tl = (d.transitions || []).slice(0, 30).map(t => `
    <div class="tl-item to-${esc(t.to_state)}">
      <div class="tl-head">${esc(t.skill_name || 'skill')}
        <span class="arrow-flow" style="margin-left:8px">
          <span class="st">${esc(t.from_state)}</span> → <span class="st">${esc(t.to_state)}</span></span>
      </div>
      <div class="tl-meta">${esc(t.reason || '')} · ${esc(t.transitioned_at || '')}</div>
    </div>`).join('');

  const merges = (d.merge_proposals || []).map(m => `
    <tr><td class="name">${esc(m.name_a || '?')}</td>
        <td class="name">${esc(m.name_b || '?')}</td>
        <td>${scoreBar(m.similarity)}</td>
        <td>${stateBadge(m.status === 'merged' ? 'active' : 'staged')}<span class="faint" style="margin-left:6px">${esc(m.status)}</span></td></tr>`).join('');

  el.innerHTML = `
  <div class="view">
    <section>
      <h2 class="section-title">Skill evolution · the lifecycle</h2>
      <p class="muted" style="max-width:760px;margin-top:-6px">
        Skills don't just get created — they're promoted, decay through tiers, get merged when redundant, and
        retire when they stop earning their place. The triviality gate also runs here: skills minted from
        low-value patterns before the gates existed (e.g. <span class="mono">ls-cmd</span>) are retired with
        an audit trail ("triviality gate" in the reason). This is how the library stays healthy instead of rotting.
      </p>
    </section>
    <section class="col2">
      <div class="card">
        <h2 class="section-title">State transitions (aggregate)</h2>
        <div class="dist">${edgeRows || '<div class="empty">No transitions recorded</div>'}</div>
      </div>
      <div class="card">
        <h2 class="section-title">Merge proposals · near-duplicate skills</h2>
        ${merges ? `<div style="max-height:260px;overflow:auto"><table>
          <thead><tr><th>Skill A</th><th>Skill B</th><th>Similarity</th><th>Status</th></tr></thead>
          <tbody>${merges}</tbody></table></div>` : '<div class="empty">No merge proposals</div>'}
      </div>
    </section>
    <section class="card">
      <h2 class="section-title">Recent transitions</h2>
      <div class="timeline">${tl || '<div class="empty">No transitions</div>'}</div>
    </section>
  </div>`;
}

let VERIFY_PRESETS = [];
async function renderVerify() {
  if (!VERIFY_PRESETS.length) VERIFY_PRESETS = await API('/verify/presets');
  el.innerHTML = `
  <div class="view">
    <section>
      <h2 class="section-title">Live verify · Stage 3 (RLVR), for real</h2>
      <p class="muted" style="max-width:780px;margin-top:-6px">
        This calls the actual <span class="mono">verify_rlvr</span> code path. Each command runs in an
        ephemeral sandbox (temp dir, hard timeout, no network); reward is <span class="mono">1.0</span> only if
        every command exits 0. Destructive commands are refused. Pick a preset and run it.
      </p>
      <div class="verify-grid">
        <div class="preset-list">
          ${VERIFY_PRESETS.map(p => `
            <button class="preset" data-id="${esc(p.id)}">
              <div class="pl">${esc(p.label)}</div>
              <div class="pc">$ ${esc(p.command)}</div>
            </button>`).join('')}
        </div>
        <div class="verify-stage" id="vstage">
          <div class="empty">← Select a preset, then press <strong>Run RLVR</strong>.</div>
        </div>
      </div>
    </section>
  </div>`;
  let selected = null;
  const stage = document.getElementById('vstage');
  el.querySelectorAll('.preset').forEach(b => b.onclick = () => {
    el.querySelectorAll('.preset').forEach(x => x.classList.remove('sel'));
    b.classList.add('sel'); selected = b.dataset.id;
    const p = VERIFY_PRESETS.find(x => x.id === selected);
    stage.innerHTML = `
      <div class="faint" style="font-size:12px;text-transform:uppercase;letter-spacing:1px">Selected</div>
      <pre class="code" style="margin:8px 0 4px">$ ${esc(p.command)}</pre>
      <p class="muted" style="font-size:13px">${esc(p.note || '')}</p>
      <button class="run-btn" id="runv">▶ Run RLVR</button>`;
    document.getElementById('runv').onclick = () => runVerify(selected, stage);
  });
}

async function runVerify(presetId, stage) {
  stage.innerHTML = `<div class="spinner"></div><div class="faint" style="text-align:center">Running sandbox rollout…</div>`;
  try {
    const r = await API('/verify', {
      method: 'POST', headers: { 'content-type': 'application/json' },
      body: JSON.stringify({ preset_id: presetId }),
    });
    if (!r.ok) { stage.innerHTML = `<div class="empty">Error: ${esc(r.error)}</div>`; return; }
    const passed = r.passes_gate;
    const executed = r.sandbox_executed;
    const rewardEl = r.raw_reward == null
      ? `<div class="result-reward na">refused</div>`
      : `<div class="result-reward ${r.raw_reward >= 1 ? 'pass' : 'fail'}">${r.raw_reward.toFixed(1)}</div>`;
    // Only a real sandbox execution earns a clean pass/fail verdict. A heuristic
    // fallback (e.g. a refused destructive command) is labelled as an estimate —
    // never a green "passed", so the demo stays as honest as the pipeline claims.
    const verdict = !executed
      ? `<div class="verdict" style="background:rgba(251,191,36,.13);color:var(--warn)">◷ heuristic estimate · not executed</div>`
      : `<div class="verdict ${passed ? 'pass' : 'fail'}">${passed ? '✓ passes RLVR gate' : '✕ does not pass'}</div>`;
    const rewardLabel = r.raw_reward == null ? 'Sandbox' : 'Sandbox reward';
    stage.innerHTML = `
      <pre class="code" style="margin-bottom:14px">$ ${esc(r.command)}</pre>
      <div style="display:flex;align-items:center;gap:20px;flex-wrap:wrap">
        <div><div class="faint" style="font-size:11px;text-transform:uppercase">${rewardLabel}</div>${rewardEl}</div>
        ${verdict}
      </div>
      <div class="metric-row" style="${executed ? '' : 'opacity:.55'}">
        <div class="metric"><div class="mv">${f3(r.rlvr_pass_rate)}</div><div class="ml">pass rate (≥0.70)${executed ? '' : ' · est.'}</div></div>
        <div class="metric"><div class="mv">${f3(r.generalization_gap)}</div><div class="ml">gen. gap (≤0.15)${executed ? '' : ' · est.'}</div></div>
        <div class="metric"><div class="mv" style="color:${executed ? 'var(--rlvr)' : 'var(--game)'}">${esc(r.method)}</div><div class="ml">scoring method</div></div>
      </div>
      <div class="callout"><span class="ic">${r.sandbox_executed ? '⚡' : 'ℹ'}</span><div>${esc(r.explanation)}</div></div>`;
  } catch (e) {
    stage.innerHTML = `<div class="empty">Request failed: ${esc(e.message)}</div>`;
  }
}

async function renderHonesty() {
  const d = await API('/status-map');
  const stageName = {};
  (META.stages || []).forEach(s => stageName[s.key] = s.name);
  const row = (c) => `
    <div class="status-row">
      <div class="stg">${esc(stageName[c.stage] || c.stage)}</div>
      <div class="cap">${esc(c.capability)}</div>
      ${c.detail ? `<div class="det">${esc(c.detail)}</div>` : ''}
      <span class="badge ${c.status}">${c.status === 'real' ? '✓ real' : '◷ placeholder'}</span>
    </div>`;
  const real = d.capabilities.filter(c => c.status === 'real');
  const ph = d.capabilities.filter(c => c.status === 'placeholder');
  el.innerHTML = `
  <div class="view">
    <section>
      <h2 class="section-title">Honesty map · what actually runs</h2>
      <div class="callout" style="margin-bottom:18px"><span class="ic">◆</span><div>
        A core principle of mem2skills is <strong>not overselling</strong>. The pipeline backbone is real and
        runnable end-to-end; several advanced learning/adversarial components are honest placeholders. This is the
        project's own capability table, verbatim.
      </div></div>
      <div class="legend">
        <span><span class="badge real">✓ real</span> implemented &amp; runs</span>
        <span><span class="badge placeholder">◷ placeholder</span> documented stub / roadmap</span>
      </div>
      <div class="sub" style="margin-top:6px">Real · ${real.length}</div>
      <div class="status-list">${real.map(row).join('')}</div>
      <div class="sub">Placeholder · ${ph.length}</div>
      <div class="status-list">${ph.map(row).join('')}</div>
    </section>
  </div>`;
}

// ---- drawer & links --------------------------------------------------------
function openDrawer(html) {
  const ov = document.createElement('div');
  ov.className = 'overlay';
  ov.innerHTML = `<div class="drawer"><button class="x">✕</button>${html}</div>`;
  ov.onclick = (e) => { if (e.target === ov) ov.remove(); };
  ov.querySelector('.x').onclick = () => ov.remove();
  document.addEventListener('keydown', function esc(e) {
    if (e.key === 'Escape') { ov.remove(); document.removeEventListener('keydown', esc); }
  });
  document.body.appendChild(ov);
}
function wireLinks() {
  el.querySelectorAll('a.link').forEach(a => {
    a.style.color = 'var(--accent)'; a.style.textDecoration = 'none';
  });
}

// ---- boot ------------------------------------------------------------------
async function boot() {
  buildNav();
  try {
    META = await API('/meta');
    const b = document.getElementById('backend');
    const live = META.backend === 'live';
    b.className = `backend ${live ? '' : 'snapshot'}`;
    b.innerHTML = `<span class="dot"></span>${live ? 'Live DB' : 'Sample snapshot'}`;
    b.title = META.origin;
    document.getElementById('footer-origin').textContent = `source: ${META.origin}`;
  } catch (e) {
    el.innerHTML = `<div class="empty">Backend unavailable: ${esc(e.message)}</div>`;
    return;
  }
  window.addEventListener('hashchange', route);
  route();
}
boot();
