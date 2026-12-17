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
  ['graph', 'Knowledge Graph', renderGraph],
  ['verify', 'Live Verify', renderVerify],
  ['recall', 'Recall', renderRecall],
  ['learning', 'Continual Learning', renderLearning],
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
        Explore the <a href="#pipeline" class="link">7-stage pipeline</a> that produced these skills,
        open the <a href="#skills" class="link">Skill Explorer</a> to inspect provenance and the generated
        <span class="mono">SKILL.md</span>, browse the whole corpus as an
        <a href="#graph" class="link">Obsidian knowledge graph</a>, or run the
        <a href="#verify" class="link">real RLVR verifier</a> yourself.
      </div></div>
    </section>
  </div>`;
  wireLinks();
}

async function renderPipeline() {
  const stages = META.stages;
  const flow = stages.map(s => `
    <div class="stage" data-k="${s.key}">
      ${s.key === 'game' ? '<span class="opt">opt-in</span>' : (s.key === 'recall' || s.key === 'learn') ? '<span class="opt">default-off</span>' : ''}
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
        <span class="st">SKILL.md / 5 frameworks / <a href="#graph" class="link">Obsidian vault</a></span> →
        <span class="st"><a href="#recall" class="link">recalled at prompt time</a> (off by default)</span> →
        <span class="st" style="color:var(--learn)"><a href="#learning" class="link">evidence from what happened next</a> ↻ (off by default)</span>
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
    else if (k === 'recall') s.onclick = () => { location.hash = 'recall'; };
    else if (k === 'learn') s.onclick = () => { location.hash = 'learning'; };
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

// ---- knowledge graph (Obsidian export) --------------------------------------

const KIND_CLR = {
  memory: 'var(--mine)', pattern: 'var(--abstract)',
  skill: 'var(--rlvr)', 'skill-ir': 'var(--curate)', project: 'var(--game)',
};

async function renderGraph() {
  const g = await API('/obsidian');
  const c = g.counts || {};

  const why = `
    <section class="hero" style="padding-bottom:0">
      <h1>Your agent's experience, as a <span class="grad">knowledge graph</span></h1>
      <div class="tagline">m2s obsidian sync — the whole corpus as wikilinked Markdown in an Obsidian vault</div>
      <div class="prob-sol">
        <div class="card prob"><h3>✕ Without it</h3><p>
          The derivation chain <span class="mono">memory → pattern → skill → project</span> exists only as
          foreign keys in SQLite. Auditing <em>why</em> a skill exists means writing SQL joins; memories are
          invisible rows no human ever rereads.
        </p></div>
        <div class="card sol"><h3>✓ With the Obsidian export</h3><p>
          One command renders every memory, pattern, and skill as a plain-Markdown note whose
          <span class="mono">[[wikilinks]]</span> <em>are</em> the provenance edges. Obsidian's graph view and
          backlinks make evidence browsable: open a skill, walk backlinks to the patterns and memories that
          produced it. No lock-in — it's just Markdown on disk.
        </p></div>
      </div>
      <div class="principles">
        <div class="principle"><span class="ic">◆</span><span>Browsable provenance — backlinks answer "why does this skill exist?" without SQL.</span></div>
        <div class="principle"><span class="ic">◆</span><span>Native curation UX — review staged skills as notes; tag, annotate, and search with Obsidian tools (<span class="mono">tag:#mem2skills/skill</span>).</span></div>
        <div class="principle"><span class="ic">◆</span><span>Redacted at the boundary — every note passes the same secret/username scrubbing as the DB, so a synced vault can't leak PII.</span></div>
        <div class="principle"><span class="ic">◆</span><span>Idempotent & portable — content-hashed writes (re-sync = 0 churn); plain files work with git, grep, and any Markdown tool.</span></div>
      </div>
    </section>`;

  const how = `
    <section class="card hl">
      <h2 class="section-title">How to get it</h2>
      <pre class="code">m2s obsidian sync --vault ~/Documents/MyVault   # export the graph (files mode)
m2s obsidian open                               # open mem2skills/Home in Obsidian
m2s obsidian sync --via rest                    # live mode: Local REST API plugin</pre>
      <div class="arrow-flow" style="flex-wrap:wrap;gap:14px;line-height:2.4;margin-top:10px">
        <span class="st" style="color:${KIND_CLR.memory}">Memories/</span> →
        <span class="st" style="color:${KIND_CLR.pattern}">Patterns/</span> →
        <span class="st" style="color:${KIND_CLR.skill}">Skills/</span> →
        <span class="st" style="color:${KIND_CLR.project}">Projects/</span> →
        <span class="st">Home.md index</span>
      </div>
      <p class="muted" style="margin-bottom:0">
        Everything lives under one <span class="mono">mem2skills/</span> subfolder — your own notes are never
        touched. See <span class="mono">docs/obsidian_user_guide.md</span>.
      </p>
    </section>`;

  if (!g.available) {
    el.innerHTML = `<div class="view">${why}${how}
      <section><div class="empty">Live preview unavailable: ${esc(g.reason || 'no data')}</div></section>
    </div>`;
    return;
  }

  const stat = (v, l, clr) => `<div class="stat"><div class="v" ${clr ? `style="color:${clr}"` : ''}>${v}</div><div class="l">${l}</div></div>`;
  const legend = Object.entries(KIND_CLR)
    .filter(([k]) => c[k])
    .map(([k, clr]) => `<span style="display:inline-flex;align-items:center;gap:6px;margin-right:16px">
      <span style="width:9px;height:9px;border-radius:50%;background:${clr};display:inline-block"></span>
      <span class="faint" style="font-size:12px">${esc(k)} · ${num(c[k])}</span></span>`).join('');

  const sample = g.sample_note ? `
    <div class="card">
      <h2 class="section-title">A real exported note <span class="faint">(redacted, as written to the vault)</span></h2>
      <div class="faint mono" style="font-size:12px;margin-bottom:8px">${esc(g.sample_note.path)}.md</div>
      <pre class="code" style="max-height:340px;overflow:auto">${esc(g.sample_note.markdown)}</pre>
      <p class="muted" style="margin-bottom:0;font-size:13px">
        Frontmatter = typed properties; <span class="mono">[[wikilinks]]</span> = graph edges; the
        <span class="mono">managed by mem2skills</span> marker tells you the note is regenerated on sync.
      </p>
    </div>` : '';

  // The graph as a validator (KG1-KG5). Older bundled snapshots have no audit
  // block, so the card only renders when the data is actually there.
  const a = g.audit;
  const auditRows = !a ? '' : Object.entries(a.checks).map(([id, r]) => `
    <tr><td class="mono">${esc(id)}</td><td>${esc(r.title)}</td>
      <td>${r.blocking ? '<span class="badge stale">blocking</span>' : '<span class="badge retired">advisory</span>'}</td>
      <td class="mono">${r.pass ? num(r.pass) : '—'}</td>
      <td class="mono" ${r.fail ? 'style="color:var(--bad)"' : ''}>${r.fail ? num(r.fail) : '—'}</td>
      <td class="mono">${r.advisory ? num(r.advisory) : '—'}</td></tr>`).join('');
  const validator = !a ? '' : `
    <section>
      <h2 class="section-title">The graph as a validator
        <span class="faint">· ${num(a.skills_audited)} staged/active skills audited</span></h2>
      <p class="muted" style="max-width:820px;margin-top:-6px">
        The same note set, read back as a gate. <span class="mono">m2s graph audit</span> runs five structural
        checks over it; KG1–KG3 can veto an autonomous promotion that the statistics alone would have allowed.
        Nothing statistical can see these facts — they are properties of the graph, not of a success rate.
      </p>
      <div class="t-wrap"><table>
        <thead><tr><th>Check</th><th>What it asserts</th><th>Mode</th><th>Pass</th><th>Fail</th><th>Advisory</th></tr></thead>
        <tbody>${auditRows}</tbody></table></div>
      ${a.blocked_total ? `
        <div class="card" style="margin-top:14px">
          <h3 style="margin:0 0 8px;font-size:14px">Refused promotion <span class="faint">· ${num(a.blocked_total)} skill(s)</span></h3>
          <ul style="margin:0;padding-left:18px;font-size:13px;line-height:1.7">
            ${a.blocked.map((b) => `<li><span class="mono">${esc(b.skill)}</span> — ${esc(b.reason)}</li>`).join('')}
          </ul>
          ${a.blocked_total > a.blocked.length ? `<p class="faint" style="font-size:12px;margin:8px 0 0">
            …and ${num(a.blocked_total - a.blocked.length)} more.</p>` : ''}
        </div>` : `<p class="muted" style="font-size:13px">No skill is blocked on structural grounds.</p>`}
      ${(a.corpus || []).map((cr) => `<p class="faint" style="font-size:12.5px;margin:8px 0 0">
        <span class="mono">${esc(cr.check)}</span> · ${esc(cr.verdict)} — ${esc(cr.detail)}</p>`).join('')}
    </section>`;

  el.innerHTML = `
  <div class="view">
    ${why}
    <section>
      <h2 class="section-title">Built live from your data <span class="faint">(in memory — nothing written)</span></h2>
      <p class="muted" style="max-width:760px;margin-top:-6px">
        This is the exact note set <span class="mono">m2s obsidian sync</span> would write, produced by the real
        exporter — including its redaction pass.
      </p>
      <div class="stats">
        ${stat(num(c.total), 'Notes', '')}
        ${stat(num(c.memory || 0), 'Memories', KIND_CLR.memory)}
        ${stat(num(c.pattern || 0), 'Patterns', KIND_CLR.pattern)}
        ${stat(num((c.skill || 0) + (c['skill-ir'] || 0)), 'Skills', KIND_CLR.skill)}
        ${stat(num(g.edges_total), 'Graph edges (wikilinks)', 'var(--accent)')}
        ${stat(num(c.project || 0), 'Project hubs', KIND_CLR.project)}
      </div>
    </section>
    <section class="col2">
      <div class="card">
        <h2 class="section-title">Graph preview <span class="faint">· ${num(g.graph.shown)} best-connected of ${num(g.graph.of)} notes</span></h2>
        <canvas id="kgraph" style="width:100%;height:380px;border-radius:10px;background:var(--bg-elev)"></canvas>
        <div style="margin-top:10px">${legend}</div>
        <p class="muted" style="margin-bottom:0;font-size:13px">
          A miniature of Obsidian's graph view: each dot is a note, each line a wikilink. The full graph —
          hover, filter, cluster — lives in Obsidian itself.
        </p>
      </div>
      ${sample}
    </section>
    ${validator}
    ${how}
  </div>`;
  drawGraph(g.graph);
}

function drawGraph(graph) {
  const cv = document.getElementById('kgraph');
  if (!cv || !graph.nodes.length) return;
  const dpr = window.devicePixelRatio || 1;
  const W = cv.clientWidth, H = cv.clientHeight || 380;
  cv.width = W * dpr; cv.height = H * dpr;
  const ctx = cv.getContext('2d');
  ctx.scale(dpr, dpr);

  // Deterministic starting ring, then a few hundred force iterations.
  const N = graph.nodes.length;
  const pos = graph.nodes.map((n, i) => {
    const a = (i / N) * Math.PI * 2;
    return { x: W / 2 + Math.cos(a) * H * 0.36, y: H / 2 + Math.sin(a) * H * 0.36, vx: 0, vy: 0 };
  });
  const K = 22;                              // spring rest length
  for (let it = 0; it < 260; it++) {
    for (let i = 0; i < N; i++) for (let j = i + 1; j < N; j++) {
      const a = pos[i], b = pos[j];
      let dx = a.x - b.x, dy = a.y - b.y;
      let d2 = dx * dx + dy * dy || 1;
      const f = Math.min(1400 / d2, 4);      // repulsion
      dx *= f / Math.sqrt(d2); dy *= f / Math.sqrt(d2);
      a.vx += dx; a.vy += dy; b.vx -= dx; b.vy -= dy;
    }
    for (const [s, t] of graph.edges) {
      const a = pos[s], b = pos[t];
      const dx = b.x - a.x, dy = b.y - a.y;
      const d = Math.sqrt(dx * dx + dy * dy) || 1;
      const f = (d - K) * 0.012;             // attraction along edges
      a.vx += dx / d * f; a.vy += dy / d * f;
      b.vx -= dx / d * f; b.vy -= dy / d * f;
    }
    for (const p of pos) {
      p.vx += (W / 2 - p.x) * 0.004; p.vy += (H / 2 - p.y) * 0.004;  // gravity
      p.x += Math.max(-6, Math.min(6, p.vx)); p.y += Math.max(-6, Math.min(6, p.vy));
      p.vx *= 0.6; p.vy *= 0.6;
      p.x = Math.max(8, Math.min(W - 8, p.x)); p.y = Math.max(8, Math.min(H - 8, p.y));
    }
  }

  const clr = (k) => ({ memory: '#38bdf8', pattern: '#818cf8', skill: '#34d399', 'skill-ir': '#f472b6', project: '#fbbf24' }[k] || '#9aa7bd');
  ctx.strokeStyle = 'rgba(102,115,140,.28)'; ctx.lineWidth = 1;
  for (const [s, t] of graph.edges) {
    ctx.beginPath(); ctx.moveTo(pos[s].x, pos[s].y); ctx.lineTo(pos[t].x, pos[t].y); ctx.stroke();
  }
  graph.nodes.forEach((n, i) => {
    const r = Math.min(3 + Math.sqrt(n.degree || 0), 9);
    ctx.beginPath(); ctx.arc(pos[i].x, pos[i].y, r, 0, Math.PI * 2);
    ctx.fillStyle = clr(n.kind); ctx.fill();
  });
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

// ---- recall (prompt-time retrieval) -----------------------------------------

async function renderRecall() {
  const info = await API('/recall/info');
  const snapshotNote = info.mode === 'snapshot' && info.note
    ? `<div class="callout"><span class="ic">ℹ</span><div>${esc(info.note)}</div></div>` : '';
  const fewNote = info.available && info.active_skills < 3
    ? `<div class="callout"><span class="ic">ℹ</span><div>
        This corpus currently has <strong>${num(info.active_skills)} active skill${info.active_skills === 1 ? '' : 's'}</strong>.
        Recall searches only the <em>active</em> set, so most queries will return little or nothing
        until the human-reviewed promotion pass (W1) moves staged skills to active. That's honest,
        not broken.
      </div></div>` : '';

  const panel = info.available ? `
      <div class="card" style="margin-top:14px">
        <div style="display:flex;gap:10px;flex-wrap:wrap">
          <input id="rq" class="query-input" type="text" maxlength="400"
                 placeholder="Type a prompt, e.g. “fix failing pytest in CI”"
                 style="flex:1;min-width:240px" />
          <button class="run-btn" id="runr">▶ Recall</button>
        </div>
        <p class="muted" style="font-size:12.5px;margin:10px 0 0">
          Runs the real <span class="mono">recall_skills</span> (FTS5 BM25 over
          ${info.mode === 'live' ? 'your read-only DB' : 'the snapshot-rebuilt index'}) and the real
          <span class="mono">render_context</span> (≤800-token, redacted). Nothing is written; nothing
          is injected into any agent — this panel only shows what the hook <em>would</em> inject if you
          enabled it.
        </p>
        <div id="rstage" style="margin-top:14px"></div>
      </div>` :
    `<div class="empty" style="margin-top:14px">Recall unavailable: ${esc(info.reason || 'unknown')}</div>`;

  el.innerHTML = `
  <div class="view">
    <section>
      <h2 class="section-title">Recall · prompt-time skill retrieval (Stage 6), for real</h2>
      <p class="muted" style="max-width:780px;margin-top:-6px">
        v0.4 adds a <em>read</em> path: every user prompt can be BM25-ranked against the active skill
        library via a SQLite <span class="mono">FTS5</span> index (<span class="mono">skills_fts</span>,
        kept in sync by triggers), and the top matches rendered into a token-budgeted, redacted context
        block. It ships as an <span class="mono">m2s recall</span> CLI, a Claude Code
        <span class="mono">UserPromptSubmit</span> hook, and an <span class="mono">m2s_recall</span> MCP tool.
      </p>
      <div class="callout" style="margin-top:6px"><span class="ic">◆</span><div>
        <strong>Off by default</strong> (<span class="mono">recall.enabled: false</span>). The
        pre-registered retrieval-quality evaluation (ablation arms A0–A7, gates G1–G7) has not been run
        yet — it needs the human-reviewed skill promotion first. What <em>is</em> demonstrated: the
        latency gate G8 (measured p95 ≈ 13–35 ms at 20k skills, budget 50 ms) and the default-off gate G9.
        See the <a href="#honesty" class="link">Honesty Map</a>.
      </div></div>
      ${snapshotNote}
      ${fewNote}
      ${panel}
    </section>
  </div>`;
  wireLinks();
  if (!info.available) return;
  const stage = document.getElementById('rstage');
  const input = document.getElementById('rq');
  const go = () => runRecall(input.value.trim(), stage);
  document.getElementById('runr').onclick = go;
  input.onkeydown = (e) => { if (e.key === 'Enter') go(); };
}

async function runRecall(query, stage) {
  if (!query) { stage.innerHTML = '<div class="empty">Type a query first.</div>'; return; }
  stage.innerHTML = '<div class="spinner"></div><div class="faint" style="text-align:center">Ranking skills…</div>';
  try {
    const r = await API('/recall', {
      method: 'POST', headers: { 'content-type': 'application/json' },
      body: JSON.stringify({ query, k: 5 }),
    });
    if (!r.available) { stage.innerHTML = `<div class="empty">Recall unavailable: ${esc(r.reason || 'unknown')}</div>`; return; }
    const rows = (r.results || []).map(s => `
      <tr><td class="name">${esc(s.display_name || s.skill_name)}</td>
          <td>${stateBadge(s.state)}${s.trial ? ' <span class="badge placeholder" title="Explore slot: an unverified staged candidate, disclosed as such in the injected context">◷ trial</span>' : ''}</td>
          <td>${scoreBar(s.score)}</td>
          <td class="faint" style="font-size:12.5px">${esc((s.description || '').slice(0, 160))}</td></tr>`).join('');
    const learnNote = r.learning_enabled ? `
        The last ${num(r.trial_slots)} slot(s) are reserved for staged <em>trial</em> candidates so
        unpromoted skills can earn evidence, and ${pct(r.holdout_rate)} of real recalls are logged but
        <strong>not</strong> injected (the holdout control arm). See
        <a href="#learning" class="link">Continual Learning</a>.` : `
        <span class="mono">learning.enabled: false</span>, so no trial slot is reserved and no impression
        is logged. See <a href="#learning" class="link">Continual Learning</a>.`;
    const results = rows ? `
      <div class="t-wrap"><table>
        <thead><tr><th>Skill</th><th>State</th><th>Skill score</th><th>Description</th></tr></thead>
        <tbody>${rows}</tbody>
      </table></div>
      <p class="muted" style="font-size:12px;margin:6px 0 0">
        Ordered by BM25 rank only (arm A1 — the shipped default; scoring extras are gated config
        placeholders). “Skill score” is the skill's own lifecycle score, shown for context.
        ${learnNote}
      </p>` :
      `<div class="empty">No active skill matched — honest empty result, exactly what the hook would
        inject: nothing (exit 0, empty stdout).</div>`;
    const ctx = (r.context || '').trim() ? `
      <div class="sub">What would be injected · <span class="mono">render_context</span> (≤800 tokens, redacted)</div>
      <pre class="code" style="max-height:260px;overflow:auto">${esc(r.context)}</pre>` : '';
    stage.innerHTML = `
      <div class="faint mono" style="font-size:12px;margin-bottom:8px">
        recall_skills(“${esc(query.slice(0, 80))}”, k=5) · ${r.elapsed_ms != null ? r.elapsed_ms + ' ms' : '—'}
        <span class="faint">(G8 budget: p95 &lt; 50 ms @ 20k skills)</span>
      </div>
      ${results}${ctx}`;
    wireLinks();
  } catch (e) {
    stage.innerHTML = `<div class="empty">Request failed: ${esc(e.message)}</div>`;
  }
}

// ---- continual learning (recall → evidence → promotion) ----------------------

async function renderLearning() {
  const d = await API('/learning');
  const cfg = d.config || {};
  const im = d.impressions || {};
  const oc = d.outcomes || {};
  const on = d.enabled === true;

  const why = `
    <section class="hero" style="padding-bottom:0">
      <h1>Skills that <span class="grad">earn</span> their place</h1>
      <div class="tagline">m2s learn — recall impressions become measured evidence, and evidence gates the library</div>
      <div class="prob-sol">
        <div class="card prob"><h3>✕ The open loop (v0.4)</h3><p>
          A skill's score was copied once from the pattern that minted it and never revised. Nothing
          recorded whether a recalled skill was <em>used</em>, let alone whether it <em>worked</em>.
          Retirement ran on age alone, so a genuinely useful skill and a dead one aged out identically.
        </p></div>
        <div class="card sol"><h3>✓ The closed loop (v0.5)</h3><p>
          Every recall spools one impression per surfaced skill. After the session ends, attribution asks
          a falsifiable question: did that skill's tool sequence actually recur, and did it exit clean?
          The answers accumulate into per-skill evidence that promotes staged skills and protects proven
          ones from age-based retirement.
        </p></div>
      </div>
      <div class="principles">
        <div class="principle"><span class="ic">◆</span><span>Off by default (<span class="mono">learning.enabled: false</span>) — with the switch off, behaviour is byte-identical to v0.4.</span></div>
        <div class="principle"><span class="ic">◆</span><span>No writes on the prompt path: impressions go to an append-only JSONL spool, drained later by <span class="mono">m2s learn</span>.</span></div>
        <div class="principle"><span class="ic">◆</span><span>Never the raw prompt — only <span class="mono">sha256(sorted terms)</span> and a term count are spooled.</span></div>
        <div class="principle"><span class="ic">◆</span><span>Absence of evidence is recorded, not guessed: unmeasurable skills are <span class="mono">unattributable</span>, never punished.</span></div>
        <div class="principle"><span class="ic">◆</span><span>Evidence can only <em>spare</em> a skill from retirement — it never invents a new reason to delete one.</span></div>
      </div>
    </section>`;

  const node = (nm, sub, cnt, dim) => `
    <div class="node ${dim ? 'off' : ''}">
      <div class="nm">${nm}</div><div class="sub2">${sub}</div>
      ${cnt != null ? `<div class="cnt">${cnt}</div>` : ''}
    </div>`;
  const arr = '<div class="arr">▸</div>';
  const loop = `
    <section class="card">
      <h2 class="section-title">The loop <span class="faint">· counts are rows the pipeline wrote, not estimates</span></h2>
      <div class="loop">
        ${node('1 · Recall', 'skills_fts BM25', num(im.total), !im.total)}
        ${arr}
        ${node('2 · Impression', 'impressions.jsonl', num(im.rendered) + ' shown', !im.total)}
        ${arr}
        ${node('3 · Attribution', 'bounded-gap match', num(im.applied) + ' applied', !im.applied)}
        ${arr}
        ${node('4 · Evidence', 'Wilson lower bound', num((d.evidence || []).length), !(d.evidence || []).length)}
        ${arr}
        ${node('5 · Promote / protect', 'evidence gate', num((d.promoted || []).length), !(d.promoted || []).length)}
      </div>
      <div class="loop-back">↻ back to step 1 — a promoted skill enters the active set the next recall searches</div>
    </section>`;

  const outcomeRows = Object.entries(oc).sort((a, b) => b[1] - a[1]);
  const maxOc = Math.max(1, ...outcomeRows.map(([, c]) => c));
  const OC_CLR = {
    applied_success: 'var(--good)', applied_failure: 'var(--bad)',
    not_applied: 'var(--text-faint)', unattributable: 'var(--warn)',
    expired: 'var(--text-faint)', unattributed: 'var(--accent-2)',
  };
  const outcomes = outcomeRows.map(([k, c]) => `
    <div class="row">
      <div class="k">${esc(k)}</div>
      <div class="track"><i style="width:${c / maxOc * 100}%; background:${OC_CLR[k] || 'var(--accent)'}"></i></div>
      <div class="vv">${num(c)}</div>
    </div>`).join('');

  const st = d.skills_by_state || {};
  const stateOrder = ['active', 'staged', 'retired'];
  const stateKeys = [...stateOrder.filter(k => st[k]), ...Object.keys(st).filter(k => !stateOrder.includes(k))];
  const maxSt = Math.max(1, ...stateKeys.map(k => st[k]));
  const states = stateKeys.map(k => `
    <div class="row">
      <div class="k">${esc(k)}</div>
      <div class="track"><i style="width:${st[k] / maxSt * 100}%; background:${k === 'active' ? 'var(--good)' : k === 'staged' ? 'var(--accent)' : 'var(--text-faint)'}"></i></div>
      <div class="vv">${num(st[k])}</div>
    </div>`).join('');

  const evRows = (d.evidence || []).map(e => `
    <tr><td class="name">${esc(e.skill_name)}</td>
        <td>${stateBadge(e.state)}</td>
        <td class="mono">${num(e.impressions)}</td>
        <td class="mono">${num(e.use_count)}</td>
        <td class="mono" style="color:var(--good)">${num(e.success_count)}</td>
        <td class="mono" style="color:var(--bad)">${num(e.fail_count)}</td>
        <td class="mono">${num(e.success_sessions)}</td>
        <td>${scoreBar(e.wilson_lb)}</td></tr>`).join('');

  const promRows = (d.promoted || []).map(p => `
    <tr><td class="name">${esc(p.skill_name)}</td>
        <td class="mono" style="color:var(--good)">${num(p.success_count)}</td>
        <td class="mono">${num(p.success_sessions)}</td>
        <td class="mono faint">${esc(p.promoted_at || '—')}</td></tr>`).join('');

  const trialRows = (d.trials?.skills || []).map(t => `
    <tr><td class="name">${esc(t.skill_name)}</td>
        <td class="mono">${num(t.impressions)}</td>
        <td class="mono" style="color:var(--good)">${num(t.successes)}</td></tr>`).join('');

  const gate = `
    <section class="card hl">
      <h2 class="section-title">Gates · what this promotes on</h2>
      <div class="metric-row">
        <div class="metric"><div class="mv">${num(cfg.min_sessions)}</div><div class="ml">distinct successful sessions</div></div>
        <div class="metric"><div class="mv">${f3(cfg.min_success_rate)}</div><div class="ml">min Wilson lower bound</div></div>
        <div class="metric"><div class="mv">${pct(cfg.holdout_rate)}</div><div class="ml">holdout (logged, not injected)</div></div>
        <div class="metric"><div class="mv">${num(cfg.trial_slots)}</div><div class="ml">explore slots per recall</div></div>
        <div class="metric"><div class="mv">${num(cfg.attribution_window_min)}m</div><div class="ml">attribution window</div></div>
        <div class="metric"><div class="mv">${num(cfg.attribution_ttl_days)}d</div><div class="ml">attribution TTL → expired</div></div>
      </div>
      <p class="muted" style="margin-bottom:0">
        Two independent conditions must both hold to promote: successes in at least
        <strong>${num(cfg.min_sessions)} distinct sessions</strong> (one lucky session is not a track
        record) and a Wilson lower bound ≥ <strong>${f3(cfg.min_success_rate)}</strong>. Success is
        normalised by <em>impressions</em> (opportunity), not by applications — otherwise a self-sealing
        top-k could inflate its own numbers.
      </p>
    </section>`;

  const holdout = `
    <section class="card">
      <h2 class="section-title">Control arm · treatment vs holdout</h2>
      <div class="metric-row">
        <div class="metric"><div class="mv">${num(im.rendered)}</div><div class="ml">treatment (injected)</div></div>
        <div class="metric"><div class="mv">${num(im.holdout)}</div><div class="ml">holdout (not injected)</div></div>
        <div class="metric"><div class="mv">${num(im.sessions)}</div><div class="ml">distinct sessions</div></div>
        <div class="metric"><div class="mv">${num(im.pending)}</div><div class="ml">awaiting attribution</div></div>
        <div class="metric"><div class="mv">${d.spool_pending_bytes == null ? '—' : num(d.spool_pending_bytes)}</div><div class="ml">spool bytes un-drained</div></div>
      </div>
      <div class="callout"><span class="ic">◷</span><div>
        <strong>Gate G10 is not measured yet.</strong> Comparing the application rate in the treatment arm
        against the holdout arm is what would show the loop is <em>useful</em> rather than merely
        <em>suggestible</em> (we injected the skill, then saw its tools appear). That comparison needs ≥30
        sessions with the switch on; it is pre-registered in
        <span class="mono">docs/architecture.md</span> (gate G10), not claimed here. See the
        <a href="#honesty" class="link">Honesty Map</a>.
      </div></div>
    </section>`;

  const switchBadge = `<span class="switch ${on ? 'on' : 'off'}">learning.enabled: ${on ? 'true' : d.enabled === false ? 'false' : 'unknown'}</span>`;
  const notReady = d.available === false
    ? `<div class="empty">Learning telemetry unavailable: ${esc(d.reason || 'unknown')}</div>` : '';
  const emptyState = (d.available !== false && !im.total) ? `
    <div class="callout"><span class="ic">ℹ</span><div>
      <strong>Wired and off by default — 0 impressions, so nothing has been learned yet.</strong>
      That is the honest state: the schema, spool, attribution, and promotion gate all exist and are
      tested, but no evidence has accumulated on this machine. Turn it on with
      <span class="mono">learning.enabled: true</span> in
      <span class="mono">~/.claude/mem2skills/config.yaml</span>, then let
      <span class="mono">m2s recall</span> and <span class="mono">m2s learn</span> run for a while.
    </div></div>` : '';

  el.innerHTML = `
  <div class="view">
    ${why}
    <section>
      <h2 class="section-title">State on this machine ${switchBadge}
        <span class="faint">· ${esc(d.mode || '')} · schema v${esc(d.schema_version ?? '?')}${d.evidence_ready === false ? ' (no evidence columns)' : ''}</span>
      </h2>
      ${notReady}${emptyState}
    </section>
    ${d.available === false ? '' : `
    ${loop}
    <section class="col2">
      <div class="card">
        <h2 class="section-title">Attributed outcomes</h2>
        <div class="dist">${outcomes || '<div class="empty">No impressions attributed yet</div>'}</div>
        <p class="muted" style="font-size:12.5px;margin-bottom:0">
          <span class="mono">not_applied</span> means the skill was surfaced and measurably <em>not</em>
          used — a real negative. <span class="mono">unattributable</span> means the skill has no tool
          sequence to look for (memory patterns, file associations); those are excluded from the rate,
          never counted as failures.
        </p>
      </div>
      <div class="card">
        <h2 class="section-title">Why the loop matters <span class="faint">· skill states</span></h2>
        <div class="dist">${states || '<div class="empty">No skills</div>'}</div>
        <p class="muted" style="font-size:12.5px;margin-bottom:0">
          Recall searches only the <strong>active</strong> set. With almost everything staged, retrieval
          has nothing to retrieve — and a static score threshold would never move them. Evidence is the
          mechanism that lets a staged skill prove itself and cross over.
        </p>
      </div>
    </section>
    ${gate}
    ${holdout}
    <section class="col2">
      <div class="card">
        <h2 class="section-title">Trials in flight <span class="faint">· ${num(d.trials?.in_flight)} staged skills exploring</span></h2>
        ${trialRows ? `<div class="t-wrap" style="max-height:280px;overflow:auto"><table>
          <thead><tr><th>Skill</th><th>Impressions</th><th>Successes</th></tr></thead>
          <tbody>${trialRows}</tbody></table></div>`
      : '<div class="empty">No trials — the explore slot only fills when learning is on</div>'}
        <p class="muted" style="font-size:12.5px;margin-bottom:0">
          A staged candidate occupies the <em>last</em> slot of <span class="mono">k</span>, so it can
          never displace an exploit result, and it is disclosed in the injected context as
          <span class="mono">(unverified trial candidate)</span>. Trials stay in state
          <span class="mono">staged</span> — no new lifecycle state was added.
        </p>
      </div>
      <div class="card">
        <h2 class="section-title">Promoted on evidence</h2>
        ${promRows ? `<div class="t-wrap" style="max-height:280px;overflow:auto"><table>
          <thead><tr><th>Skill</th><th>Successes</th><th>Sessions</th><th>Promoted at</th></tr></thead>
          <tbody>${promRows}</tbody></table></div>`
      : '<div class="empty">Nothing has been promoted on evidence yet</div>'}
        <p class="muted" style="font-size:12.5px;margin-bottom:0">
          Promotion goes through the same single writer as manual promotion, so every transition is
          logged in <a href="#lifecycle" class="link">Lifecycle</a> and the active-skill cap still applies.
        </p>
      </div>
    </section>
    <section>
      <h2 class="section-title">Per-skill evidence</h2>
      ${evRows ? `<div class="t-wrap"><table>
        <thead><tr><th>Skill</th><th>State</th><th>Impressions</th><th>Applied</th>
          <th>Success</th><th>Fail</th><th>Success sessions</th><th>Wilson LB</th></tr></thead>
        <tbody>${evRows}</tbody></table></div>`
      : '<div class="empty">No skill carries evidence yet</div>'}
    </section>
    <section class="card hl">
      <h2 class="section-title">How to turn it on</h2>
      <pre class="code">m2s doctor                     # migrate to schema v6 + show learning readiness
# ~/.claude/mem2skills/config.yaml
learning:
  enabled: true

m2s recall "fix failing pytest"   # spools one impression per surfaced skill
m2s learn                          # attribute outcomes, recompute evidence, promote
m2s learn --dry-run                # what is pending, without writing</pre>
      <p class="muted" style="margin-bottom:0">
        The <span class="mono">Stop</span> hook already chains <span class="mono">extract && learn</span>
        in one locked subshell, so attribution runs after the session rows it reads exist.
        <span class="mono">m2s learn</span> no-ops with exit 0 while the switch is off.
      </p>
    </section>`}
  </div>`;
  wireLinks();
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
