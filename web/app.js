'use strict';
const $ = (s, r = document) => r.querySelector(s);
const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
const fmt = n => (n == null ? '?' : Number(n).toLocaleString('zh-CN'));
const LOC_NAMES = { inventory: '物品栏', backpack: '背包', stash: '储藏处', neutral: '中立/纪念品', teleport: '传送' };

let catalog = null;      // /api/catalog
let last = null;         // 最近一次建议
let lastGsi = null;      // 最近一次「实时模式」下的建议（手动模式复制用）
let receivedAt = 0;
let pinned = false;
let manual = { enabled: false, hero: '', gold: null, items: [] };
let manualSynced = false;
const displayToName = new Map();

function toast(msg) {
  const t = $('#toast');
  t.textContent = msg; t.hidden = false;
  clearTimeout(toast.timer);
  toast.timer = setTimeout(() => { t.hidden = true; }, 2200);
}

// ---------- 折叠 ----------
document.querySelectorAll('.card h2').forEach(h => {
  const card = h.parentElement, key = 'collapse:' + card.id;
  if (localStorage.getItem(key) === '1') card.classList.add('collapsed');
  h.addEventListener('click', ev => {
    if (ev.target.closest && ev.target.closest('a')) return;  // 标题里的外链（高难通关路线）不折叠卡片
    card.classList.toggle('collapsed');
    localStorage.setItem(key, card.classList.contains('collapsed') ? '1' : '0');
  });
});

// ---------- 选取率参考（内置的大样本统计，见 midway/metastats.py）----------
const pctText = v => `${v >= 10 || v === 0 ? Math.round(v) : Number(v).toFixed(1)}%`;
// 选取率的显示文字、悬停说明和样式；pickBadge 和商店图标墙共用
function pickInfo(p) {
  if (!p) return null;
  const info = (last && last.meta_stats_info) || {};
  const st = info.steam || {}, cm = info.community || {};
  const hero = last && last.hero ? last.hero.cn : '本英雄';
  const low = p.low_sample ? '，样本较少，仅供参考' : '';
  let text, title, pct;
  if ('n5_pct' in p) {
    pct = p.n5_pct;
    text = `难5+ ${pctText(pct)}`;
    const src = `社区 ${fmt(cm.builds)} 局难度 ${cm.min_difficulty ?? 5}+ 胜利构筑（${cm.source || 'Midway of Madness'}）`;
    title = p.scope === 'hero'
      ? `${src}中${hero}的选取率 ${pct}%（${fmt(p.n)}/${fmt(p.hero_n)} 条构筑${low}）`
      : `${src}中全英雄的选取率 ${pct}%（${fmt(p.n)}/${fmt(p.sample)} 条；本英雄没有社区构筑）`;
  } else {
    pct = p.win_pct;
    text = `通关 ${pctText(pct)}`;
    const src = `${fmt(st.matches)} 局全服样本`;
    title = p.scope === 'hero'
      ? `${src}中${hero}通关局选取率 ${pct}%，全对局 ${p.all_pct}%（该英雄样本 ${fmt(p.hero_n)} 人次，带它的 ${fmt(p.n)} 人次${low}）`
      : `${src}中本英雄没有它的记录，这是全英雄${p.basis === 'pool' ? '（商店池里有它的英雄）' : ''}的通关局选取率 ${pct}%，全对局 ${p.all_pct}%（${fmt(p.n)}/${fmt(p.sample)} 人次）`;
  }
  const cls = ['badge pick', pct >= 30 && 'hot', (pct === 0 || p.low_sample) && 'low', p.scope !== 'hero' && 'global'].filter(Boolean).join(' ');
  return { text, title, pct, cls };
}
function pickBadge(p) {
  const i = pickInfo(p);
  return i ? `<span class="${i.cls}" title="${esc(i.title)}">${esc(i.text)}</span>` : '';
}
function heroMeta(adv) {
  const m = adv.hero && adv.hero.meta, st = ((adv.meta_stats_info || {}).steam) || {};
  if (!m) return '';
  const title = `${fmt(st.matches)} 局全服样本（${st.to || ''}）：${adv.hero.cn}出场 ${fmt(m.n)} 人次，占全部人次 ${m.share}%（${m.match_rate}% 的对局里有他），通关率 ${m.clear}%`
    + (m.n5 ? `；社区难度 5+ 胜利构筑 ${fmt(m.n5)} 条` : '') + (m.low_sample ? '。样本较少，仅供参考' : '');
  return `<span title="${esc(title)}">出场 ${pctText(m.share)} · 通关 ${pctText(m.clear)}</span>`;
}
// 英雄栏里「全英雄木偶王+」的小提示和一键记录按钮（GSI 不给难度，只能玩家自己确认）
function puppetTag(adv) {
  const pk = adv.hero && adv.hero.puppet;
  const hs = adv.progress && adv.progress.heroes;
  if (!pk || !pk.counted || !hs) return '';
  if (pk.done) return '<span class="pk-tag ok" title="已记录：这个英雄在木偶王或更高难度下击败过科里奥克奇">木偶王+ 已通关</span>';
  if (hs.complete) return '';
  return `<span class="pk-tag" title="「使用所有英雄在木偶王或更高难度下击败科里奥克奇」还差这个英雄（已通关 ${hs.count}/${hs.total}）">木偶王+ 未通关</span>`
    + `<button type="button" class="pk-btn${pk.post_game ? ' hot' : ''}" data-puppet="current" title="用这个英雄在木偶王或更高难度下击败了科里奥克奇时点一下。助手读不到难度，不会自动记">${pk.post_game ? '刚打通木偶王+？点此记录' : '标记本局英雄已通木偶王+'}</button>`;
}

// ---------- 小部件 ----------
const ACH_BADGE = '<span class="badge ach" title="还没打造过，做出来「打造古董」成就 +1">成就+1</span>';

function badges(e) {
  let s = '';
  if (e.kind === 'antique') s += '<span class="badge antique">古董</span>';
  if (e.ach_new) s += ACH_BADGE;
  s += pickBadge(e.pick);
  if (e.in_pool) s += '<span class="badge pool">本英雄池</span>';
  else if (e.leads_to && e.leads_to.length) s += `<span class="badge pool">可升级为 ${e.leads_to.map(t => esc(t.cn)).join('、')}</span>`;
  else if (last && last.hero && last.hero.known_pool && e.kind === 'antique') s += '<span class="badge other">不在本英雄池</span>';
  return s;
}
const chip = (text, cls = '', title = '') => `<span class="chip ${cls}"${title ? ` title="${esc(title)}"` : ''}>${esc(text)}</span>`;
function affordText(ok, cost) {
  if (ok == null) return '';
  if (ok) return '<span class="yes">金钱够</span>';
  return `<span class="no">还差 ${fmt(cost - (last && last.gold || 0))}</span>`;
}
// 进度条和百分比包在一起：窄窗换行时整组一起换，不会只剩一个百分比掉到下一行
const progressBar = p => `<span class="prog"><span class="progress"><i style="width:${Math.round(p * 100)}%"></i></span><span class="pct">${Math.round(p * 100)}%</span></span>`;

// ---------- 物品图标、数值、悬停卡片 ----------
const itemInfo = new Map();  // 物品名 → 目录里的信息（图标、数值、配方）
// 古董图标多一圈古铜金描边（style.css 的 .ico.antique）
const ICO = (name, cls = 'ico') => (itemInfo.get(name) || {}).icon
  ? `<img class="${cls}${itemInfo.get(name).kind === 'antique' ? ' antique' : ''}" src="/icons/${encodeURIComponent(name)}.png" alt="" loading="lazy" onerror="this.remove()">` : '';
const itemName = (name, cn) => `<span class="it" data-item="${esc(name)}">${ICO(name)}${esc(cn)}</span>`;
// note：悬停卡片底部额外显示的一行说明（比如这件物品可以用来合成什么）
const itemChip = (name, text, cls = '', note = '') =>
  `<span class="chip ${cls}" data-item="${esc(name)}"${note ? ` data-note="${esc(note)}"` : ''}>${ICO(name, 'ico-s')}${esc(text)}</span>`;
const nameOf = n => (itemInfo.get(n) || {}).cn || n;
const usedChips = e => e.used.map(u => itemChip(u.name, u.count > 1 ? `${u.cn} ×${u.count}` : u.cn, 'have')).join('');
// 同一个缺件合并成「×2」，价格写合计
const missChips = e => (e.missing_groups || e.missing.map(m => Object.assign({ count: 1 }, m))).map(g =>
  itemChip(g.name, `${g.cn}${g.count > 1 ? ' ×' + g.count : ''} ${fmt(g.cost * g.count)}`, 'buy')).join('');
// 商店刷新权重（来自游戏文件）：只用来解释为什么，组合方式由服务器决定
const weight = key => (last && last.shop_weights || {})[key];
const weightNote = key => weight(key) != null ? `（游戏规则：权重 ×${weight(key)}）` : '';
const unlikelyText = e => e.unlikely
  ? `<div class="warn-text">钱不够买它的任何一个缺件（最便宜的 ${fmt(e.min_missing)} 金），商店会很少刷出它${weightNote('not_affordable')}</div>` : '';
const offerNote = e => (e.offer_steps || []).length > 1
  ? `<span class="dim">（要先刷出 ${e.offer_steps.slice(0, -1).map(s => esc(s.cn)).join('、')}）</span>` : '';
// 关注按钮：只有知道英雄时才显示（关注按英雄分开存）
const starBtn = (name, on) => (last && last.hero)
  ? `<button type="button" class="star${on ? ' on' : ''}" data-watch="${esc(name)}" data-on="${on ? 1 : 0}" title="${on ? '取消关注' : '加关注：悬浮面板会优先列出它还缺什么'}">${on ? '★' : '☆'}</button>` : '';
const richText = s => esc(s).replace(/\u27e6/g, '<b class="val">').replace(/\u27e7/g, '</b>').replace(/\n/g, '<br>');

// 合成目标的数值一行显示：+20 力量 · +25% 减速抗性 …，主动/被动技能只列标题（悬停看详情）
function statLine(name) {
  const st = (itemInfo.get(name) || {}).stats;
  if (!st) return '';
  const parts = (st.lines || []).map(l => `<span class="stat"><b>${esc(l.sign + l.value)}</b> ${esc(l.label)}</span>`);
  const abs = (st.abilities || []).filter(a => a.title).map(a => `<span class="ab-tag">${esc(a.title)}</span>`);
  return parts.length || abs.length ? `<div class="stats" data-item="${esc(name)}">${parts.join('')}${abs.join('')}</div>` : '';
}

function itemCard(name) {
  const it = itemInfo.get(name);
  if (!it) return '';
  const st = it.stats || {};
  let h = `<div class="tip-head">${it.icon ? `<img class="tip-ico" src="/icons/${encodeURIComponent(name)}.png" alt="">` : ''}
    <div><div class="tip-name">${esc(it.cn)}</div><div class="tip-sub">${it.kind === 'antique' ? '古董 · ' : ''}${it.cost ? fmt(it.cost) + ' 金' : ''}</div></div></div>`;
  if (st.lines && st.lines.length) h += `<div class="tip-lines">${st.lines.map(l => `<div><b>${esc(l.sign + l.value)}</b> ${esc(l.label)}</div>`).join('')}</div>`;
  for (const a of st.abilities || []) {
    h += `<div class="tip-ab">${a.title ? `<div class="tip-ab-title">${esc(a.title)}</div>` : ''}<div>${richText(a.text)}</div></div>`;
  }
  const cd = [st.cooldown && `冷却 ${st.cooldown} 秒`, st.manacost && `魔法消耗 ${st.manacost}`].filter(Boolean);
  if (cd.length) h += `<div class="tip-cd">${esc(cd.join(' · '))}</div>`;
  if (st.notes && st.notes.length) h += `<div class="tip-notes">${st.notes.map(n => `<div>${richText(n)}</div>`).join('')}</div>`;
  if (it.recipes && it.recipes.length) {
    const route = r => r.parts.map(p => `${ICO(p, 'ico-s')}${esc(nameOf(p))}`).join(' + ') + (r.scroll ? ` + 卷轴 ${fmt(r.scroll)}` : '');
    h += '<div class="tip-recipe">' + (it.recipes.length === 1 ? '合成：' + route(it.recipes[0])
      : `合成（${it.recipes.length} 种配方任选一种）：` + it.recipes.map(r => '<br>· ' + route(r)).join('')) + '</div>';
    if (it.shop_only) h += '<div class="tip-ctx">不能从物品栏合成，配件齐了也要等商店刷出它</div>';
  }
  return h;
}

const tipEl = document.createElement('div');
tipEl.id = 'tip';
tipEl.hidden = true;
document.body.appendChild(tipEl);
let tipFor = null;

function placeTip(x, y) {
  const pad = 12, w = tipEl.offsetWidth, h = tipEl.offsetHeight;
  let left = x + pad, top = y + pad;
  if (left + w > window.innerWidth - 4) left = Math.max(4, x - w - pad);
  if (top + h > window.innerHeight - 4) top = Math.max(4, window.innerHeight - h - 4);
  tipEl.style.left = left + 'px';
  tipEl.style.top = top + 'px';
}
function showTip(el, x, y) {
  const name = el.dataset.item, note = el.dataset.note || '';
  if (!itemInfo.has(name)) return;
  const key = name + '|' + note;
  if (tipFor !== key) {
    tipEl.innerHTML = itemCard(name) + (note ? `<div class="tip-ctx">${esc(note)}</div>` : '');
    tipFor = key;
  }
  tipEl.hidden = false;
  placeTip(x, y);
}
function hideTip() { tipEl.hidden = true; tipFor = null; }
document.addEventListener('mouseover', ev => {
  const el = ev.target.closest && ev.target.closest('[data-item]');
  if (el) showTip(el, ev.clientX, ev.clientY); else hideTip();
});
document.addEventListener('mousemove', ev => { if (!tipEl.hidden) placeTip(ev.clientX, ev.clientY); });
document.addEventListener('scroll', hideTip, { passive: true });

function stepsList(e) {
  if (!e.steps || e.steps.length < 2) return '';
  return '<ol class="steps">' + e.steps.map(s =>
    `<li>合成 ${itemName(s.name, s.cn)}${s.scroll ? `（卷轴 ${fmt(s.scroll)}）` : ''}：${s.parts.map(p => itemName(p.name, p.cn) + (p.action === 'buy' ? '[买]' : '')).join(' + ')}</li>`
  ).join('') + '</ol>';
}

// ---------- 各区块 ----------
function renderWatch(adv) {
  if (!adv.hero) return '<div class="empty">进入游戏（或在手动模式里选英雄）后，可以给本英雄的装备加关注。</div>';
  const list = adv.watch || [];
  if (!list.length) {
    return '<div class="empty">点物品旁边的 ☆ 或「本英雄商店池」里的图标加关注，游戏里点悬浮面板「商店选装」里的图标、右键物品名也可以。'
      + '关注的物品不管进度多少都会单独列出缺件，购物清单也先考虑它们。</div>';
  }
  return list.map(e => {
    let body;
    if (e.owned) body = '<div class="sub"><span class="yes">已拥有</span></div>';
    else if (e.state === 'craftable') {
      body = `<div class="sub"><span class="yes">配件齐了，可以从物品栏合成</span>${e.scroll_total ? `，卷轴 <span class="price">${fmt(e.scroll_total)}</span> 金 ${affordText(e.affordable, e.remaining)}` : ''}</div>`;
    } else if (e.state === 'ready') {
      body = `<div class="sub"><span class="yes">配件齐了，等商店刷出它</span>${offerNote(e)}${e.scroll_total ? `，打造时付卷轴 <span class="price">${fmt(e.scroll_total)}</span> 金` : ''}</div>`;
    } else {
      body = (e.used && e.used.length ? `<div class="sub">已有 ${usedChips(e)}</div>` : '')
        + `<div class="sub">还缺 ${missChips(e)} 合计还需 <span class="price">${fmt(e.remaining)}</span> 金 ${affordText(e.affordable, e.remaining)}</div>${unlikelyText(e)}`;
    }
    return `<div class="entry"><div class="title">${starBtn(e.name, true)}<span class="name">${itemName(e.name, e.cn)}</span>${badges(e)}${e.owned ? '' : progressBar(e.progress || 0)}</div>
      ${statLine(e.name)}${body}${e.owned ? '' : stepsList(e)}</div>`;
  }).join('');
}

function splitRelevant(list, one, otherTitle) {
  const main = list.filter(e => e.relevant || e.in_pool);
  const other = list.filter(e => !(e.relevant || e.in_pool));
  let html = main.map(one).join('');
  if (other.length) html += `<details><summary>${otherTitle}（${other.length}）</summary>${other.map(one).join('')}</details>`;
  return html;
}

function renderCraft(list) {
  const one = e => `<div class="entry">
      <div class="title">${starBtn(e.name, e.watched)}<span class="name">${itemName(e.name, e.cn)}</span>${badges(e)}<span class="price">${fmt(e.price)}</span></div>
      ${statLine(e.name)}
      <div class="sub">用 ${usedChips(e)} ${e.scroll_total ? `＋ 卷轴 <span class="price">${fmt(e.scroll_total)}</span> 金 ${affordText(e.affordable, e.remaining)}` : '<span class="yes">无需卷轴，直接合成</span>'}</div>
      ${stepsList(e)}
    </div>`;
  return splitRelevant(list, one, '其他也能合成的物品') || '<div class="empty">暂时没有组件齐全、能从物品栏合成的配方。</div>';
}

function renderReady(list) {
  const one = e => `<div class="entry">
      <div class="title">${starBtn(e.name, e.watched)}<span class="name">${itemName(e.name, e.cn)}</span>${badges(e)}<span class="price">${fmt(e.price)}</span></div>
      ${statLine(e.name)}
      <div class="sub">用 ${usedChips(e)}${e.scroll_total ? ` ＋ 卷轴 <span class="price">${fmt(e.scroll_total)}</span> 金 ${affordText(e.affordable, e.remaining)}` : ''} ${offerNote(e)}</div>
      ${stepsList(e)}
    </div>`;
  const html = splitRelevant(list, one, '其他配件已齐的古董');
  if (!html) return '<div class="empty">还没有配件齐全的古董。</div>';
  const w = weight('antique_completable');
  return (w != null ? `<div class="sub dim">商店刷出来就能打造。游戏规则里，配件齐了的古董刷出权重 ×${w}。</div>` : '') + html;
}

function renderNear(list) {
  if (!list.length) return '<div class="empty">身上的物品还没有凑出明显的合成路线。</div>';
  return list.map(e => `<div class="entry">
      <div class="title">${starBtn(e.name, e.watched)}<span class="name">${itemName(e.name, e.cn)}</span>${badges(e)}${progressBar(e.progress)}</div>
      ${statLine(e.name)}
      <div class="sub">已有 ${usedChips(e)}</div>
      <div class="sub">还缺 ${missChips(e)} 合计还需 <span class="price">${fmt(e.remaining)}</span> 金 ${affordText(e.affordable, e.remaining)}</div>
      ${unlikelyText(e)}${stepsList(e)}
    </div>`).join('');
}

function renderShop(list) {
  if (!list.length) return '<div class="empty">先买到某条路线的第一个组件（或者给装备加关注）后，这里会列出下一步该找的东西。</div>';
  const up = weight('upgrade');
  const head = up != null ? `<div class="sub dim">游戏规则里，用得上你已有配件的装备刷出权重 ×${up}（古董按 ${Math.round((weight('antique_upgrade_effect') ?? 1) * 100)}% 生效），所以先集中买同一件古董的配件。</div>` : '';
  return head + list.map(s => {
    const done = new Set(s.completes.map(t => t.name));
    const others = s.targets.filter(t => !done.has(t.name));
    const fin = t => `<b>${itemName(t.name, t.cn)}</b>${!t.shop_only && t.scroll ? `（另需卷轴 ${fmt(t.scroll)} 金）` : ''}${t.ach_new ? ACH_BADGE : ''}`;
    const now = s.completes.filter(t => !t.shop_only), offer = s.completes.filter(t => t.shop_only);
    const parts = [];
    if (now.length) parts.push('买到就能合成 ' + now.map(fin).join('、'));
    if (offer.length) parts.push('买到后 ' + offer.map(fin).join('、') + ' 的配件就齐了，等商店刷出');
    if (others.length) parts.push('推进 ' + others.map(t => (t.watched ? '★' : '') + itemName(t.name, t.cn)).join('、'));
    const goal = parts.join('；');
    return `<div class="entry"><div class="title"><span class="name">${itemName(s.name, s.cn)}${s.count > 1 ? ` ×${s.count}` : ''}</span><span class="price">${fmt(s.cost)}</span>${affordText(s.affordable, s.cost)}</div>
      <div class="sub">${goal}</div></div>`;
  }).join('');
}

// 0 表示该稀有度没有这项加成，和图鉴一样显示为「—」
function tierText(t) { return t.map(x => (x === '' || x == null || /^0(%|\.0+%?)?$/.test(String(x)) ? '—' : x)).join(' / '); }

function renderAug(adv) {
  const a = adv.augments || {};
  let html = '';
  if (a.owned && a.owned.length) {
    html += `<div class="sub">身上未镶嵌的强化：</div><div class="chips">${a.owned.map(o => chip(o.cn, 'have')).join('')}</div>`;
  }
  if (!adv.hero) {
    html += '<div class="empty">进入游戏（或在手动模式选英雄）后显示本英雄的技能强化。</div>';
  } else if (!a.abilities || !a.abilities.length) {
    html += '<div class="empty">图鉴里没有这个英雄的技能强化数据。</div>';
  } else {
    html += a.focus && a.focus.length
      ? `<div class="aug-focus">你加点最多的是 <b>${a.focus.map(esc).join('、')}</b>，商店和奖励里优先拿这些技能的强化。</div>`
      : '<div class="aug-focus">学了技能后会按技能等级排序，等级越高的技能越值得强化。</div>';
    html += `<div class="tiers-legend">数值依次为 ${esc((a.tiers || []).join(' / '))}</div>`;
    html += a.abilities.map(g => `<div class="ab">
        <div class="ab-head">${esc(g.cn)}${g.level != null ? `<span class="lv">Lv${g.level}</span>` : ''}${g.ultimate ? ' <span class="badge">大招</span>' : ''}${g.innate ? ' <span class="badge">先天</span>' : ''}</div>
        ${g.augments.map(au => au.rows.map((r, i) => `<div class="aug-row"><span class="label">${esc(r.label)}</span><span>${esc(tierText(r.tiers))}</span>${i === 0 ? pickBadge(au.pick) : ''}</div>`).join('')).join('<div style="height:3px"></div>')}
      </div>`).join('');
  }
  if (a.generic && a.generic.length) {
    html += `<details><summary>物品强化（任何英雄通用）</summary>${a.generic.map(g => `<div class="entry">
        <div class="title"><span class="name">${esc(g.cn)}</span>${pickBadge(g.pick)}</div>
        <div class="sub">${esc(g.desc)}</div>
        ${g.rows.map(r => `<div class="aug-row"><span class="label">${esc(r.label)}</span><span>${esc(tierText(r.tiers))}</span></div>`).join('')}
      </div>`).join('')}</details>`;
  }
  return html;
}

function renderInv(inv) {
  if (!inv.length) return '<div class="empty">没有物品数据。</div>';
  const groups = {};
  inv.forEach(it => { (groups[it.loc] = groups[it.loc] || []).push(it); });
  return Object.keys(LOC_NAMES).filter(k => groups[k]).map(k => `<div class="sub">${LOC_NAMES[k]}</div>
    <div class="chips">${groups[k].map(it => itemChip(it.name, it.cn, it.kind === 'antique' ? 'antique' : '',
      it.into && it.into.length ? '可用来合成：' + it.into.map(t => t.cn).join('、') : '')).join('')}</div>`).join('');
}

// 本英雄商店池：仿 Dota 2 商店的图标墙。整个格子就是关注按钮（data-watch，和 ☆ 共用点击处理），
// 悬停（data-item）弹出 #tip 典藏卡片，data-note 补一行选取率口径和操作说明
const SHOP_HOT = 20;  // 选取率 ≥20% 的角标用亮金字
function shopTile(p, kind, owned) {
  const info = pickInfo(p.pick);
  const pct = p.pick && p.pick.win_pct || 0;
  const notes = [info && info.title, p.ach_new && '还没打造过，做出来「打造古董」成就 +1', owned && '已拥有',
    p.watched ? '点击图标取消收藏' : '点击图标加入收藏（悬浮面板会优先列出它还缺什么）'].filter(Boolean);
  const cls = ['shop-tile', kind, p.watched && 'on', owned && 'owned'].filter(Boolean).join(' ');
  const ico = (itemInfo.get(p.name) || {}).icon
    ? `<img src="/icons/${encodeURIComponent(p.name)}.png" alt="" loading="lazy" onerror="this.remove()">` : '';
  const prog = !owned && p.progress > 0 ? `<i class="tile-prog" style="width:${Math.round(p.progress * 100)}%"></i>` : '';
  return `<button type="button" class="${cls}" data-watch="${esc(p.name)}" data-on="${p.watched ? 1 : 0}" data-item="${esc(p.name)}"
      data-note="${esc(notes.join('。'))}" aria-pressed="${p.watched ? 'true' : 'false'}" aria-label="${esc(p.cn)}">
    <span class="tile-ico"><span class="tile-fb">${esc(p.cn)}</span>${ico}${prog}
      <span class="tile-star">${p.watched ? '★' : '☆'}</span>${owned ? '<span class="tile-own">✓</span>' : ''}
      ${pct > 0 ? `<span class="tile-pct${pct >= SHOP_HOT ? ' hot' : ''}">${pctText(pct).replace('.0%', '%')}</span>` : ''}</span>
    <span class="tile-name">${esc(p.cn)}</span></button>`;
}
// 组内按通关局选取率从高到低，同分按价格从高到低
const shopOrder = (a, b) => ((b.pick && b.pick.win_pct) || 0) - ((a.pick && a.pick.win_pct) || 0)
  || (b.price || 0) - (a.price || 0) || String(a.cn).localeCompare(String(b.cn), 'zh-CN');

// ---------- 商店选装搜索：和悬浮面板同一套规则（midway/itemsearch.py）----------
// 中文名、英文名、内部名（去掉 item_）、英文首字母缩写（Black King Bar → bkb）和常用别名（/api/catalog 的 search.aliases），
// 比较前去掉空格和符号、不分大小写；本英雄商店池的命中排在前面，搜索词非空时再补「其他装备（不在本英雄池）」
const SEARCH_STRIP = /[\s_'’`\-.·・,，:：;；()（）\[\]【】!！?？/\\]+/g;
const sNorm = s => String(s ?? '').replace(SEARCH_STRIP, '').toLowerCase();
function sAcronym(en) {
  const w = String(en || '').replace(/['’]s\b/g, '').match(/[A-Za-z0-9]+/g) || [];
  return w.length >= 2 ? w.map(x => x[0]).join('').toLowerCase() : '';
}
function sKeys(name, cn, en) {
  const al = (((catalog && catalog.search) || {}).aliases || {})[name] || [];
  return [...new Set([sNorm(cn), sNorm(en), sNorm(String(name).replace(/^item_/, '')), sAcronym(en), ...al.map(sNorm)]
    .filter(Boolean))];
}
// 0 = 完全相同，1 = 前缀，2 = 子串，null = 对不上
function sRank(q, keys) {
  let best = null;
  for (const k of keys) {
    const r = k === q ? 0 : k.startsWith(q) ? 1 : k.includes(q) ? 2 : null;
    if (r != null && (best == null || r < best)) best = r;
    if (best === 0) break;
  }
  return best;
}
const OTHER_TITLE = '其他装备（不在本英雄池）';
// groups：[{title, kind, list: [[p, owned], ...]}]（已按选取率排好）；others：池外可收藏的成品和古董
function filterPool(groups, others, query) {
  const q = sNorm(query);
  if (!q) return { groups, empty: false, query: '' };
  const limit = ((catalog && catalog.search) || {}).other_limit || 14;
  const hit = list => list.map(([p, owned], i) => {
    const en = p.en || (itemInfo.get(p.name) || {}).en || '';
    return { r: sRank(q, sKeys(p.name, p.cn, en)), i, e: [p, owned] };
  }).filter(x => x.r != null).sort((a, b) => a.r - b.r || a.i - b.i).map(x => x.e);
  const out = groups.map(g => Object.assign({}, g, { list: hit(g.list) })).filter(g => g.list.length);
  const seen = new Set(groups.flatMap(g => g.list.map(([p]) => p.name)));
  const rest = hit(others.filter(([p]) => !seen.has(p.name)));
  if (rest.length) out.push({ title: OTHER_TITLE, kind: 'other', list: rest.slice(0, limit), more: Math.max(0, rest.length - limit) });
  return { groups: out, empty: !out.length, query: q };
}

function renderPool(adv, query = '') {
  if (!adv.hero) return '<div class="empty">识别到英雄后显示该英雄能刷出的古董和成品装备。</div>';
  if (!adv.hero.known_pool) return '<div class="empty">没有这个英雄的商店池数据。</div>';
  const seen = new Set();
  const anti = [...(adv.pool_antiques || []).map(p => [p, false]), ...(adv.pool_owned || []).map(p => [p, true])]
    .filter(([p]) => !seen.has(p.name) && seen.add(p.name));
  const byPick = (a, b) => shopOrder(a[0], b[0]);
  const groups = [
    { title: '专属古董', kind: 'antique', list: anti.sort(byPick) },
    { title: '常规成品', kind: 'item', list: (adv.pool_items || []).map(p => [p, !!p.owned]).sort(byPick) },
  ].filter(g => g.list.length);
  const others = (adv.pool_others || []).map(p => [p, !!p.owned]).sort(byPick);
  const shown = filterPool(groups, others, query);
  const hits = shown.groups.reduce((n, g) => n + g.list.length, 0);
  let html = shown.query
    ? `<div class="sub dim shop-hint">匹配 ${hits} 件，点击图标即可加入 / 取消收藏（Esc 清空搜索）</div>`
    : `<div class="sub dim shop-hint" title="商店池数据来自${adv.pool_source === 'game' ? '本机游戏文件' : '迷乱奇境图鉴'}">点击图标即可加入 / 取消收藏，按通关局选取率排序</div>`;
  if (shown.empty) return html + '<div class="empty shop-none">没有找到匹配的装备</div>';
  html += shown.groups.map(g => `<div class="shop-group ${g.kind}">
      <div class="shop-head"><span class="t">${g.title}</span><span class="n">${g.list.length} 件${g.more ? `，还有 ${g.more} 件，多输几个字缩小范围` : ''}</span></div>
      <div class="shop-grid">${g.list.map(([p, owned]) => shopTile(p, g.kind === 'other' ? (p.kind === 'antique' ? 'antique' : 'item') : g.kind, owned)).join('')}</div></div>`).join('');
  return html;
}

// 「本英雄商店池」：搜索栏只挂载一次，之后每次收到新数据只重画下面的图标墙，
// 不会覆盖正在输入的搜索框、也不会打断中文输入法（和「悬浮窗设置」滑块一样）
let poolQuery = '', poolHero;
function renderPoolSection(adv) {
  const body = $('#sec-pool .body');
  if (!body.querySelector('.pool-search')) {
    body.innerHTML = `<div class="pool-search" hidden><span class="ps-ico" aria-hidden="true"></span>
        <input type="text" class="ps-input" placeholder="搜索装备（中/英）…" aria-label="搜索装备（中文名、英文名）"
          autocomplete="off" spellcheck="false" enterkeyhint="search">
        <button type="button" class="ps-clear" title="清空（Esc）" aria-label="清空搜索" hidden>×</button></div>
      <div class="pool-wall"></div>`;
    const input = body.querySelector('.ps-input'), clear = body.querySelector('.ps-clear');
    const apply = () => {
      poolQuery = input.value;
      clear.hidden = !input.value;
      if (last) body.querySelector('.pool-wall').innerHTML = renderPool(last, poolQuery);
    };
    input.addEventListener('input', ev => { if (!ev.isComposing) apply(); });  // 输入法选词中不过滤，选好再刷新
    input.addEventListener('compositionend', apply);
    input.addEventListener('keydown', ev => {
      if (ev.key !== 'Escape' || ev.isComposing) return;
      ev.preventDefault();
      if (input.value) { input.value = ''; apply(); } else input.blur();
    });
    clear.addEventListener('click', ev => {
      ev.stopPropagation();
      input.value = '';
      apply();
      input.focus();
    });
  }
  const hid = adv.hero ? (adv.hero.id || adv.hero.npc) : null;
  if (hid !== poolHero) {  // 换了英雄：搜索词清空（和悬浮面板一致）
    poolHero = hid;
    if (poolQuery) {
      body.querySelector('.ps-input').value = '';
      body.querySelector('.ps-clear').hidden = true;
      poolQuery = '';
    }
  }
  body.querySelector('.pool-search').hidden = !(adv.hero && adv.hero.known_pool);
  body.querySelector('.pool-wall').innerHTML = renderPool(adv, poolQuery);
}

const SLOT_NAMES = { item: '装备', shard: '阿哈利姆魔晶', souvenir: '纪念品', augmentupgrader: '强化升级', augmentcleanser: '强化清除' };

// ---------- 高难通关路线：Midway of Madness 难度 6+ 优先的胜利构筑（advisor 的 builds）----------
// 每套一张子卡：难度徽章 + 通关时长 + 「全加收藏」「仅看这套」，下面一排装备图标（点单个图标切换收藏，悬停看典藏卡片），
// 再两行柔和胶囊：纪念品、核心强化
const buildTime = s => s > 0 ? `${Math.floor(s / 60)}分${String(s % 60).padStart(2, '0')}秒` : '';
function buildIcon(it) {
  const info = itemInfo.get(it.name) || {};
  const cls = ['b-ico', it.antique && 'antique', it.watched && 'on', it.owned && 'owned', !it.known && 'unknown'].filter(Boolean).join(' ');
  const notes = [it.price ? `${fmt(it.price)} 金` : '', it.owned && '已拥有',
    it.known ? (it.watched ? '点击图标取消收藏' : '点击图标加入收藏') : ''].filter(Boolean).join('。');
  const img = info.icon ? `<img src="/icons/${encodeURIComponent(it.name)}.png" alt="" loading="lazy" onerror="this.remove()">` : '';
  const attrs = it.known ? ` data-watch="${esc(it.name)}" data-on="${it.watched ? 1 : 0}" aria-pressed="${it.watched ? 'true' : 'false'}"` : ' disabled';
  return `<button type="button" class="${cls}"${attrs} data-item="${esc(it.name)}" data-note="${esc(notes)}" aria-label="${esc(it.cn)}" title="${info.icon ? '' : esc(it.cn)}">
    <span class="b-fb">${esc(it.cn)}</span>${img}${it.watched ? '<span class="b-star">★</span>' : ''}${it.owned ? '<span class="b-own">✓</span>' : ''}</button>`;
}
function renderBuilds(adv) {
  if (!adv.hero) return '<div class="empty">识别到英雄后显示社区玩家打过的高难通关装备路线（难度 6+ 优先）。</div>';
  const list = adv.builds || [];
  if (!list.length) {
    return `<div class="empty">选取率参考数据里还没有${esc(adv.hero.cn)}的高难通关构筑（数据每天自动更新），可以点标题右边的链接去 Midway of Madness 看看。</div>`;
  }
  return list.map((b, i) => {
    const known = b.items.filter(x => x.known).length;
    const hi = b.diff >= 6;
    const add = b.all_watched
      ? '<button type="button" class="b-btn done" disabled title="这套装备已经全部在关注里">已全收藏</button>'
      : `<button type="button" class="b-btn add" data-batch="${i}" title="把这套里还没收藏的 ${known - b.watched_count} 件加入关注">全加收藏</button>`;
    const only = `<button type="button" class="b-btn only" data-batch="${i}" data-replace="1" title="把本英雄的关注换成这套装备">仅看这套</button>`;
    const sv = (b.souvenirs || []).map(s => `<span class="pill sv"${itemInfo.has(s.name) ? ` data-item="${esc(s.name)}"` : ''}>${ICO(s.name, 'ico-s')}${esc(s.cn)}</span>`).join('');
    const aug = (b.augments || []).map(a => `<span class="pill aug" title="${esc(a.cn)}">${esc(a.cn)}</span>`).join('');
    return `<div class="build${hi ? ' hi' : ''}">
      <div class="b-head"><span class="diff ${hi ? 'hi' : 'mid'}" title="难度 ${b.diff} 胜利">难${b.diff}</span>
        <span class="b-time" title="通关时长">${esc(buildTime(b.sec))}</span>
        ${b.ally ? '<span class="b-ally" title="不是发布者本人，是同一局里队友用这个英雄的构筑">队友位</span>' : ''}
        <a class="b-src" href="${esc(b.url)}" target="_blank" rel="noopener noreferrer" title="在 Midway of Madness 上看这套构筑">详情 ↗</a>
        <span class="b-acts">${add}${only}</span></div>
      <div class="b-items">${b.items.map(buildIcon).join('')}</div>
      ${sv ? `<div class="b-row"><span class="b-label">纪念品</span>${sv}</div>` : ''}
      ${aug ? `<div class="b-row"><span class="b-label">强化</span>${aug}</div>` : ''}
    </div>`;
  }).join('');
}
function renderBuildsHead(adv) {
  const a = $('#builds-link'), h = adv.hero;
  a.hidden = !(h && h.builds_url);
  if (h && h.builds_url) a.href = h.builds_url;
  $('#builds-sub').textContent = h && h.n6 ? `难6+ 优先 · 社区难6+ ${h.n6} 套` : '难6+ 优先';
}
document.addEventListener('click', async ev => {
  const btn = ev.target.closest && ev.target.closest('[data-batch]');
  if (!btn || !last || !last.hero) return;
  ev.preventDefault();
  ev.stopPropagation();
  const b = (last.builds || [])[Number(btn.dataset.batch)];
  if (!b) return;
  const replace = btn.dataset.replace === '1';
  btn.disabled = true;
  const j = await postJSON('/api/watch-batch', { hero: last.hero.id || last.hero.npc, items: b.items.filter(x => x.known).map(x => x.name), replace });
  if (j && j.ok) {
    toast(replace ? `已改为只关注这套（${j.watch.length} 件）` : (j.added.length ? `已加入收藏 ${j.added.length} 件` : '这套已经全部收藏了'));
    if (j.state) render(j.state);  // SSE 也会推送，这里先刷一次，关注区和商店池马上跟着变
  } else btn.disabled = false;
});

function renderLimited(adv) {
  const L = adv.limited || {};
  const items = L.items || [];
  if (!items.length) return '<div class="empty">没读到游戏里的限时特惠数据。</div>';
  const sw = L.slot_weights || {};
  const total = Object.values(sw).reduce((a, b) => a + b, 0);
  const rules = [`全英雄共用一个池，固定便宜 ${L.discount_pct ?? '?'}%，不能固定。`];
  if (total) rules.push('特惠栏刷出的类型：' + Object.entries(sw).sort((a, b) => b[1] - a[1])
    .map(([k, v]) => `${SLOT_NAMES[k] || k} ${Math.round(v / total * 100)}%`).join('、') + '。');
  if (L.cap_pct) {
    rules.push(L.cap != null
      ? `装备只从特惠价低于你当前金钱 ${L.cap_pct}%（${fmt(L.cap)} 金）的物品里出，都超出时不限。`
      : `装备只从特惠价低于当前金钱 ${L.cap_pct}% 的物品里出，都超出时不限。`);
  }
  if (L.late_min_cost) rules.push(`后期关卡只出原价 ${fmt(L.late_min_cost)} 金以上的。`);
  let html = `<div class="sub dim">${rules.join('')}</div>`;
  const key = r => r.watched || r.in_pool || r.relevant || r.base;  // r.base：本英雄专属的升级版
  const elig = r => r.eligible == null ? '' : (r.eligible ? '<span class="yes">当前金钱下可能出现</span>' : '<span class="dim">超出当前金钱范围</span>');
  const tags = r => [r.watched && '<span class="badge star">关注</span>', r.in_pool && '<span class="badge pool">本英雄池</span>',
    !r.in_pool && r.relevant && '<span class="badge pool">用得上</span>', r.owned && '<span class="badge">已拥有</span>',
    r.base && `<span class="badge antique">本英雄刷出的是它（原为 ${esc(r.base_cn)}）</span>`, pickBadge(r.pick)].filter(Boolean).join('');
  const main = items.filter(key), rest = items.filter(r => !key(r));
  html += main.map(r => `<div class="entry"><div class="title"><span class="name">${itemName(r.name, r.cn)}</span>${tags(r)}
      <span class="price">${fmt(r.sale)}</span><s class="dim">${fmt(r.price)}</s>${elig(r)}</div></div>`).join('');
  if (rest.length) {
    html += `<div class="sub">${main.length ? '其他' : '全部'}特惠物品（特惠价）</div><div class="chips">${rest.map(r =>
      itemChip(r.name, `${r.cn} ${fmt(r.sale)}`, (r.owned ? 'have ' : '') + (r.eligible === false ? 'faded' : ''),
        r.base ? `本英雄刷出的是它（原为 ${r.base_cn}）` : '')).join('')}</div>`;
  }
  return html;
}

function renderSouv(adv) {
  if (!adv.hero) return '<div class="empty">识别到英雄后显示他能拿到的纪念品。</div>';
  const S = adv.pool_souvenirs || {};
  if (!(S.main && S.main.length)) return '<div class="empty">没有这个英雄的纪念品池数据。</div>';
  const one = s => {
    const st = (itemInfo.get(s.name) || {}).stats || {};
    const txt = (st.abilities || []).map(a => richText(a.text)).join('<br>');
    return `<div class="entry"><div class="title"><span class="name">${itemName(s.name, s.cn)}</span>${pickBadge(s.pick)}</div>${txt ? `<div class="sub souv">${txt}</div>` : ''}</div>`;
  };
  let html = '<div class="sub dim">纪念品是到时候三选一，游戏不会把选项发给助手，这里列出本英雄能出现的全部纪念品方便对照。打开「悬浮窗设置」里的「选纪念品时在游戏内显示难 5+ 选取率」后，游戏里选纪念品时助手读屏认出选项，直接在每个选项上方标出选取率。</div>';
  html += `<div class="sub">主池（${S.main.length}）</div>` + S.main.map(one).join('');
  if (S.flex && S.flex.length) html += `<details><summary>补充池（${S.flex.length}）</summary>${S.flex.map(one).join('')}</details>`;
  return html;
}

function renderSettings(adv) {
  const s = adv.settings || {};
  const keys = Object.values(s.hotkeys || {});
  let html = `<label class="opt"><input type="checkbox" data-setting="only_with_dota"${s.only_with_dota ? ' checked' : ''}>
      只在 Dota 2 在前台时显示悬浮图标（切到别的窗口时自动隐藏，没开游戏时照常显示）</label>
    <label class="opt"><input type="checkbox" data-setting="click_through"${s.click_through ? ' checked' : ''}>
      面板鼠标穿透（点击和悬停都落到游戏上；点圆标或按快捷键恢复）</label>`;
  if (s.shop_marks_available) {
    html += `<label class="opt"><input type="checkbox" data-setting="shop_marks"${s.shop_marks ? ' checked' : ''}>
      在游戏商店里画框：金框是关注的物品，青框是它们还缺的配件和中间件（读屏幕画面认图标，不读游戏内存）</label>
    <label class="opt"><input type="checkbox" data-setting="souvenir_hints"${s.souvenir_hints ? ' checked' : ''}>
      选纪念品时在游戏内显示难 5+ 选取率：在每个候选纪念品上方标出难度 5+ 胜利构筑里的选取率，最高的标 ★（不用关注装备）</label>
    <label class="opt"><input type="checkbox" data-setting="shop_pick_hints"${s.shop_pick_hints ? ' checked' : ''}>
      买装备时在商店里显示选取率：在主商品和限时特惠装备上方标出本英雄通关局选取率，最高且 ≥10% 的标 ★（不用关注装备）</label>`;
  }
  if (s.shuffle_available) {
    html += `<label class="opt"><input type="checkbox" data-setting="shuffle_auto"${s.shuffle_auto ? ' checked' : ''}>
      神秘洗牌自动追踪：进入「神秘洗牌」亮牌画面时自动识别 24 格奖励并追踪 7 轮洗牌，结束后弹出 4×6 迷你棋盘（也可按快捷键或点面板「洗牌追踪」手动启动）</label>`;
  }
  html += keys.length
    ? `<div class="sub">快捷键（游戏里也能用，可以在 data/config.json 的 hotkeys 里改）</div>${keys.map(k =>
      `<div class="aug-row"><span class="label">${esc(k.keys)}</span><span class="${k.ok ? '' : 'no'}">${esc(k.label)}${k.ok ? '' : '（注册失败，可能被其他程序占用）'}</span></div>`).join('')}`
    : '<div class="sub dim">悬浮图标没开（--no-float）时没有快捷键。</div>';
  return html;
}

async function postJSON(url, body) {
  try {
    const r = await fetch(url, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
    const j = await r.json();
    if (!j.ok) toast(j.error || '保存失败');
    return j;
  } catch (e) { toast('保存失败：' + e); return null; }
}

document.addEventListener('click', ev => {
  const b = ev.target.closest && ev.target.closest('[data-watch]');
  if (!b || !last || !last.hero) return;
  ev.preventDefault();
  ev.stopPropagation();
  postJSON('/api/watch', { hero: last.hero.id || last.hero.npc, item: b.dataset.watch, value: b.dataset.on !== '1' });
});
$('#sec-settings .body').addEventListener('change', ev => {
  const k = ev.target.dataset && ev.target.dataset.setting;
  if (k) postJSON('/api/settings', { [k]: ev.target.checked });
});

// ---------- 悬浮窗大小（80%~150%）和不透明度（40%~100%），步进 5% ----------
// 控件只建一次：页面每次收到新数据都会重画设置区，重建滑块会打断正在进行的拖动。
// 游戏里面板「调整」区改了值，推送过来的数据会同步到这里
function pctSlider(o) {
  let busy = false, timer = null, sent = null;
  const box = () => $(o.sel);
  const clamp = v => {
    v = Math.round(Number(v) / o.step) * o.step;
    return Math.min(o.max, Math.max(o.min, Number.isFinite(v) ? v : o.def));
  };
  function show(pct) {
    const b = box();
    const r = b.querySelector('input[type="range"]');
    if (Number(r.value) !== pct) r.value = pct;
    r.style.setProperty('--p', `${(pct - o.min) / (o.max - o.min) * 100}%`);
    r.setAttribute('aria-valuetext', `${pct}%`);
    b.querySelector('.fs-val').textContent = `${pct}%`;
    b.querySelectorAll('[data-fs]').forEach(x => x.classList.toggle('on', Number(x.dataset.fs) === pct));
    b.querySelector('.fs-reset').disabled = pct === o.def;
  }
  function send(pct, now) {
    clearTimeout(timer);
    const go = async () => {
      sent = pct;
      const j = await postJSON('/api/settings', { [o.key]: pct / 100 });
      if (sent === pct) sent = null;
      if (j && j.ok && !busy) show(clamp(j.settings[o.key] * 100));
    };
    if (now) go(); else timer = setTimeout(go, 160);
  }
  function pick(pct, now) {
    pct = clamp(pct);
    show(pct);
    send(pct, now);
  }
  return function render(s) {
    const b = box();
    if (!b.firstChild) {
      b.innerHTML = `<div class="fs-box">
        <div class="fs-head"><span class="fs-title">${o.title}</span><span class="fs-val">${o.def}%</span>
          <button type="button" class="fs-reset" title="恢复默认 ${o.def}%">重置</button></div>
        <div class="fs-row">${o.lo}
          <input type="range" min="${o.min}" max="${o.max}" step="${o.step}" value="${o.def}" aria-label="${o.title}">
          ${o.hi}</div>
        <div class="fs-presets">${o.presets.map(p => `<button type="button" data-fs="${p}">${p}%</button>`).join('')}</div>
        <div class="fs-note">${o.note}</div>
      </div>`;
      const r = b.querySelector('input[type="range"]');
      r.addEventListener('pointerdown', () => { busy = true; });
      window.addEventListener('pointerup', () => { busy = false; });
      r.addEventListener('input', () => { busy = true; pick(r.value, false); });
      r.addEventListener('change', () => { busy = false; pick(r.value, true); });
      b.addEventListener('click', ev => {
        const x = ev.target.closest('button');
        if (!x) return;
        pick(x.classList.contains('fs-reset') ? o.def : x.dataset.fs, true);
      });
    }
    // 拖动中、或刚发出去的值还没生效时，不用推送过来的旧值覆盖滑块
    if (busy || sent != null) return;
    show(clamp((s[o.key] ?? 1) * 100));
  };
}

const renderFloatScale = pctSlider({
  sel: '#float-scale', key: 'float_scale', title: '悬浮窗大小', min: 80, max: 150, step: 5, def: 100,
  presets: [85, 100, 120, 140],
  lo: '<span class="fs-a s" aria-hidden="true">A</span>', hi: '<span class="fs-a l" aria-hidden="true">A</span>',
  note: '圆标、面板、文字和物品图标一起等比缩放，拖动后立即生效，不用重启；游戏里点面板上的「调整」，或按住 Ctrl 在面板、圆标上滚动滚轮也能调。',
});

const renderFloatOpacity = pctSlider({
  sel: '#float-opacity', key: 'float_opacity', title: '悬浮窗不透明度', min: 40, max: 100, step: 5, def: 100,
  presets: [60, 80, 100],
  lo: '<span class="fs-o lo" aria-hidden="true"></span>', hi: '<span class="fs-o hi" aria-hidden="true"></span>',
  note: '作用于悬浮面板、物品数值卡片和圆标，调低后能透过面板看到游戏画面；商店里的框和选取率角标始终不透明。',
});

// ---------- 成就 ----------
let hideDone = localStorage.getItem('ach:hideDone') === '1';

function renderAch(adv) {
  const p = adv.progress;
  if (!p) return '<div class="empty">没有成就数据。</div>';
  const a = p.antiques;
  let html = `<div class="ach-top"><span class="dim">${p.account ? '账号 ' + esc(p.account) : '还没认出账号，收到游戏数据后会按账号分开记录'}</span>`
    + `<label class="hide-done"><input type="checkbox" id="ach-hide"${hideDone ? ' checked' : ''}> 隐藏已完成</label></div>`;
  html += `<div class="sub">打造古董：<b class="${a.complete ? 'yes' : 'price'}">${a.count}/${a.target}</b>`
    + `（共 ${a.total} 件可计入。绿色是已打造；开着助手打出来的会自动记上，以前做过的点一下补记，再点取消）</div>`;
  if (!a.list_known) html += '<div class="warn-text">没读到游戏里的计入清单，下面列的是活动里的全部古董。</div>';
  html += '<div class="chips">' + a.items.map(it => {
    const tip = it.crafted ? `${it.how === 'auto' ? '助手自动记录' : '手动标记'}，点击取消` : '点击标记为已打造';
    return `<span class="chip toggle ${it.crafted ? 'have' : ''}" data-antique="${esc(it.name)}" title="${esc(tip)}">${ICO(it.name, 'ico-s')}${esc(it.cn)}</span>`;
  }).join('') + '</div>';
  html += renderSouvenirPanel(p.souvenirs);
  html += renderHeroPanel(p.heroes);
  const rows = p.achievements.filter(r => !(hideDone && r.done));
  html += '<div class="ach-list">' + rows.map(r => {
    const tag = r.auto ? '<span class="badge pool">自动完成</span>' : (r.auto_kind ? '<span class="badge" title="条件达成后自动勾选">自动</span>' : '');
    return `<label class="ach${r.done ? ' done' : ''}${r.secret ? ' secret' : ''}">
      <input type="checkbox" data-ach="${esc(r.id)}"${r.done ? ' checked' : ''}${r.auto ? ' disabled' : ''}>
      <span class="name" ${r.secret ? 'title="隐藏成就：鼠标移上来才显示"' : ''}>${esc(r.cn)}</span>${r.note ? `<span class="dim">${esc(r.note)}</span>` : ''}
      ${r.secret ? '<span class="badge">隐藏成就</span>' : ''}${tag}
    </label>`;
  }).join('') + '</div>';
  if (!rows.length) html += '<div class="empty">已经全部完成。</div>';
  return html;
}

// 「收集所有纪念品」面板：进度条 + 纪念品卡片网格（只看未收集、搜索、点一下切换）。状态记在本页，推送刷新时不丢
const svState = { open: localStorage.getItem('ach:svOpen') === '1', missing: localStorage.getItem('ach:svMissing') === '1', q: '' };
const HOW_TEXT = { auto_badge: '读屏自动', manual: '手动' };
let achComposing = false;  // 成就区的搜索框正在用输入法选词
function collMatch(q, name, cn) {
  if (!q) return true;
  const en = (itemInfo.get(name) || {}).en || '';
  return [cn, en].some(t => String(t || '').toLowerCase().includes(q));
}
function renderSouvenirPanel(sv) {
  if (!sv || !sv.total) return '';
  const q = svState.q.trim().toLowerCase();
  const pct = sv.count / sv.total;
  let html = `<div class="coll-panel" id="sv-panel"><div class="coll-head">`
    + `<button type="button" class="coll-fold" data-fold="sv" aria-expanded="${svState.open}">${svState.open ? '▾' : '▸'}</button>`
    + `<span class="coll-title">收集所有纪念品</span><span class="dim">（需击败第一个首领才会计入）</span>`
    + `<span class="coll-count${sv.complete ? ' yes' : ''}">已收集 <b>${sv.count}</b> / ${sv.total}</span></div>`
    + `<div class="coll-bar"><i style="width:${Math.round(pct * 1000) / 10}%"></i></div>`
    + `<div class="sub dim">选纪念品时助手会看图标右上角的「新」感叹号：没有感叹号说明游戏里已经收集过，自动记上；`
    + `有感叹号的会在游戏里的角标上标「新!」。也可以点卡片手动补记 / 取消。</div>`;
  if (!sv.list_known) html += '<div class="warn-text">没读到英雄商店池，下面列的是活动里的全部纪念品，清单不一定准。</div>';
  if (svState.open) {
    const list = sv.items.filter(it => !(svState.missing && it.collected) && collMatch(q, it.name, it.cn));
    html += `<div class="coll-tools"><input type="search" id="sv-q" class="coll-q" placeholder="搜索纪念品（中文 / 英文）" value="${esc(svState.q)}">`
      + `<label class="hide-done"><input type="checkbox" id="sv-missing"${svState.missing ? ' checked' : ''}> 只看未收集</label>`
      + `<span class="dim">${list.length} 件</span></div>`;
    html += '<div class="coll-grid">' + list.map(it => {
      const how = HOW_TEXT[it.how] || (it.how ? '已记录' : '');
      const tip = it.collected ? `已收集（${how}${it.at ? ' · ' + it.at : ''}），点击取消` : '未收集，点击标记为已收集';
      return `<button type="button" class="coll-card${it.collected ? ' have' : ''}" data-souvenir="${esc(it.name)}" title="${esc(tip)}">`
        + `<span class="coll-ico">${ICO(it.name, 'ico-sv')}</span><span class="coll-name">${esc(it.cn)}</span>`
        + `<span class="coll-tag">${it.collected ? '✓ ' + esc(how) : '未收集'}</span></button>`;
    }).join('') + '</div>';
    if (!list.length) html += `<div class="empty">${svState.missing && !q ? '全部收集齐了。' : '没有匹配的纪念品。'}</div>`;
  }
  return html + '</div>';
}

// 「全英雄通关木偶王+」面板：31 位英雄头像卡片，本局英雄高亮；GSI 不给难度，只能手动记
const heroState = { missing: localStorage.getItem('ach:heroMissing') === '1', q: '' };
function renderHeroPanel(hs) {
  if (!hs || !hs.total) return '';
  const q = heroState.q.trim().toLowerCase();
  const cur = hs.current && hs.current.counted ? hs.current : null;
  let html = `<div class="coll-panel" id="hero-panel"><div class="coll-head">`
    + `<span class="coll-title">全英雄通关木偶王+</span><span class="dim">（击败科里奥克奇）</span>`
    + `<span class="coll-count${hs.complete ? ' yes' : ''}">已通关 <b>${hs.count}</b> / ${hs.total}</span></div>`
    + `<div class="coll-bar"><i style="width:${Math.round(hs.count / hs.total * 1000) / 10}%"></i></div>`;
  if (cur) {
    html += `<div class="pk-cur${cur.done ? ' ok' : ''}${cur.post_game && !cur.done ? ' hot' : ''}"><b>本局英雄 · ${esc(cur.cn)}</b>`
      + `<span>${cur.done ? '已通关木偶王+' : '未通关木偶王+'}</span>`
      + (cur.done ? '' : `<button type="button" class="pk-btn${cur.post_game ? ' hot' : ''}" data-puppet="current">标记本局英雄已通木偶王+</button>`)
      + '</div>';
  }
  html += '<div class="sub dim">游戏数据里没有当前难度，助手不会把低难度通关当成木偶王+。用某个英雄在木偶王或更高难度下赢了以后点一下它（或上面的按钮）记下，再点取消。</div>';
  const list = hs.items.filter(it => !(heroState.missing && it.done) && (!q || [it.cn, it.npc.replace('npc_dota_hero_', '')].some(t => String(t).toLowerCase().includes(q))));
  html += `<div class="coll-tools"><input type="search" id="hero-q" class="coll-q" placeholder="搜索英雄" value="${esc(heroState.q)}">`
    + `<label class="hide-done"><input type="checkbox" id="hero-missing"${heroState.missing ? ' checked' : ''}> 只看未通关</label>`
    + `<span class="dim">${list.length} 位</span></div>`;
  html += '<div class="coll-grid hero-grid">' + list.map(it => {
    const isCur = cur && cur.npc === it.npc;
    const tip = (it.done ? `已通关木偶王+（${it.how === 'manual' ? '手动' : '已记录'}${it.at ? ' · ' + it.at : ''}），点击取消` : '未通关木偶王+，点击标记') + (isCur ? '。本局英雄' : '');
    return `<button type="button" class="coll-card${it.done ? ' have' : ''}${isCur ? ' cur' : ''}" data-hero="${esc(it.npc)}" title="${esc(tip)}">`
      + `<span class="coll-ico"><img class="ico-hero" src="/icons/${encodeURIComponent(it.npc)}.png" alt="" loading="lazy" onerror="this.remove()"></span>`
      + `<span class="coll-name">${esc(it.cn)}</span><span class="coll-tag">${isCur ? '本局 · ' : ''}${it.done ? '✓ 已通关' : '未通关'}</span></button>`;
  }).join('') + '</div>';
  if (!list.length) html += `<div class="empty">${heroState.missing && !q ? '全部英雄都通关了。' : '没有匹配的英雄。'}</div>`;
  return html + '</div>';
}

// 整个成就区每次推送都重画：正在搜索框里打字时，重画后把焦点和光标放回去
function renderAchKeepFocus(adv) {
  const body = $('#sec-ach .body');
  if (achComposing) return;  // 正在用输入法打字：这次推送先不重画成就区
  const act = document.activeElement;
  const id = act && body.contains(act) && act.id ? act.id : null;
  const pos = id && typeof act.selectionStart === 'number' ? [act.selectionStart, act.selectionEnd] : null;
  body.innerHTML = renderAch(adv);
  if (id) {
    const el = document.getElementById(id);
    if (el) { el.focus(); if (pos && el.setSelectionRange) el.setSelectionRange(pos[0], pos[1]); }
  }
}

async function postProgress(body, url = '/api/progress') {
  try {
    const r = await fetch(url, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
    const j = await r.json();
    if (!j.ok) toast('保存失败');
  } catch (e) { toast('保存失败：' + e); }
}

$('#sec-ach .body').addEventListener('click', ev => {
  const chipEl = ev.target.closest('[data-antique]');
  if (chipEl) postProgress({ type: 'antique', id: chipEl.dataset.antique, value: !chipEl.classList.contains('have') });
  const sv = ev.target.closest('[data-souvenir]');
  if (sv) {
    sv.classList.toggle('have');  // 先在页面上切换，推送回来再按服务器的结果画
    postProgress({ id: sv.dataset.souvenir, value: sv.classList.contains('have') }, '/api/progress/souvenir');
  }
  const hero = ev.target.closest('[data-hero]');
  if (hero) {
    hero.classList.toggle('have');
    postProgress({ id: hero.dataset.hero, value: hero.classList.contains('have') }, '/api/progress/hero');
  }
  const fold = ev.target.closest('[data-fold="sv"]');
  if (fold) {
    svState.open = !svState.open;
    localStorage.setItem('ach:svOpen', svState.open ? '1' : '0');
    if (last) renderAchKeepFocus(last);
  }
});
// 输入法选词时（composition）不重画，免得打断中文输入；选完再按新词过滤
$('#sec-ach .body').addEventListener('compositionstart', () => { achComposing = true; });
$('#sec-ach .body').addEventListener('compositionend', ev => {
  achComposing = false;
  if (ev.target.id === 'sv-q' || ev.target.id === 'hero-q') { onCollSearch(ev.target); }
});
$('#sec-ach .body').addEventListener('input', ev => {
  if (!ev.isComposing && !achComposing) onCollSearch(ev.target);
});
function onCollSearch(el) {
  if (el.id === 'sv-q') svState.q = el.value;
  else if (el.id === 'hero-q') heroState.q = el.value;
  else return;
  if (last) renderAchKeepFocus(last);
}
$('#sec-ach .body').addEventListener('change', ev => {
  const t = ev.target;
  if (t.id === 'ach-hide') {
    hideDone = t.checked;
    localStorage.setItem('ach:hideDone', hideDone ? '1' : '0');
    if (last) renderAchKeepFocus(last);
  } else if (t.id === 'hero-missing') {
    heroState.missing = t.checked;
    localStorage.setItem('ach:heroMissing', heroState.missing ? '1' : '0');
    if (last) renderAchKeepFocus(last);
  } else if (t.id === 'sv-missing') {
    svState.missing = t.checked;
    localStorage.setItem('ach:svMissing', svState.missing ? '1' : '0');
    if (last) renderAchKeepFocus(last);
  } else if (t.dataset && t.dataset.ach) {
    postProgress({ type: 'achievement', id: t.dataset.ach, value: t.checked });
  }
});

// ---------- 总渲染 ----------
function render(adv) {
  last = adv; receivedAt = Date.now();
  const st = adv.status || {};
  if (st.mode === 'gsi') lastGsi = adv;
  if (!manualSynced && adv.manual) { manual = adv.manual; manualSynced = true; syncManualUI(); }

  $('#conn').className = 'dot ' + (st.mode === 'manual' ? 'manual' : st.connected ? 'ok' : '');
  $('#hero').textContent = adv.hero
    ? `${adv.hero.cn}${adv.hero.level ? ' Lv' + adv.hero.level : ''}`
    : (st.mode === 'manual' ? '手动模式（未选英雄）' : '等待游戏数据…');
  $('#gold').textContent = adv.gold != null ? `${fmt(adv.gold)} 金` : '';
  $('#hero-meta').innerHTML = heroMeta(adv);
  $('#hero-puppet').innerHTML = puppetTag(adv);
  $('#notes').innerHTML = (st.notes || []).map(n => `<div class="note">${esc(n)}</div>`).join('');

  $('#sec-watch .body').innerHTML = renderWatch(adv);
  $('#sec-craft .body').innerHTML = renderCraft(adv.craftable || []);
  $('#sec-ready .body').innerHTML = renderReady(adv.ready || []);
  $('#sec-near .body').innerHTML = renderNear((adv.near || []).filter(e => !e.watched));
  $('#sec-shop .body').innerHTML = renderShop(adv.shopping || []);
  $('#sec-aug .body').innerHTML = renderAug(adv);
  $('#sec-inv .body').innerHTML = renderInv(adv.inventory || []);
  renderBuildsHead(adv);
  $('#sec-builds .body').innerHTML = renderBuilds(adv);
  renderPoolSection(adv);
  $('#sec-limited .body').innerHTML = renderLimited(adv);
  $('#sec-souv .body').innerHTML = renderSouv(adv);
  renderAchKeepFocus(adv);
  $('#settings-opts').innerHTML = renderSettings(adv);
  renderFloatScale(adv.settings || {});
  renderFloatOpacity(adv.settings || {});
  $('#ach-count').textContent = adv.progress ? `已完成 ${adv.progress.done_count}/${adv.progress.total}` : '';

  const m = st.meta || {};
  const tj = m.tujian_built ? `<a href="https://miluantujian.com/" target="_blank" rel="noopener">迷乱奇境图鉴</a>（${esc(m.tujian_built)}，玩家整理，以游戏内为准）` : '';
  $('#foot').innerHTML = (m.app_version ? `助手 v${esc(m.app_version)}。` : '') +
    `游戏数据：客户端 ${esc(m.client_version || '?')}，提取于 ${esc(m.gamedata_built || '?')}。` +
    (adv.pool_source === 'game'
      ? `英雄商店池、纪念品池、限时特惠和商店规则来自本机游戏文件${tj ? '；技能强化数值来自' + tj : ''}。`
      : (tj ? `英雄商店池与强化数值来自${tj}。` : '')) +
    '商店刷新是随机的，这里按配方和价格给出路线，不代表一定能刷到。' + metaFoot(adv.meta_stats_info) + footActions(st.tujian);
}

// 页面底部「数据来源」里的选取率口径
let statsBusy = false, tujianBusy = false;
function metaFoot(info) {
  if (!info) return '<br>选取率参考：暂无数据。';
  const st = info.steam || {}, cm = info.community || {};
  const range = st.from && st.to && st.from !== st.to ? `${st.from} ~ ${st.to}` : (st.to || info.sampled || '?');
  const when = info.origin === 'cache' ? `${esc(info.date || '?')} 数据，每日自动热更新` : `${esc(info.date || '?')} 数据，随助手发布，每天自动检查更新`;
  return `<br>选取率参考（${when}）：「通关」= Steam 全服连续 ${fmt(st.matches)} 局 / ${fmt(st.players)} 人次（不分难度，通关率 ${st.clear_rate ?? '?'}%，${esc(range)} 采集）`
    + `里该英雄通关局结算时 6 个装备槽带它的比例；「难5+」= 社区 ${esc(cm.source || 'Midway of Madness')} ${fmt(cm.builds)} 局难度 ${cm.min_difficulty ?? 5}+ 胜利构筑`
    + `（${fmt(cm.heroes)} 位英雄，${esc(cm.as_of || '?')}）里该英雄的纪念品、强化选取率。只反映当时多数玩家的选择，不代表一定最强。`;
}

// 页面底部的「更新选取率」（POST /api/update-stats）和「更新图鉴」（POST /api/update-tujian）按钮，以及当前图鉴的日期和来源
function tujianText(tj) {
  if (!tj || !tj.built) return '图鉴：缺失（点「更新图鉴」下载）';
  return `图鉴日期 ${esc(tj.built)}（${esc(tj.label || '本地')}）`;
}
function footActions(tj) {
  const sb = `<button type="button" id="btn-stats" class="foot-btn"${statsBusy ? ' disabled' : ''} title="立即从 GitHub 拉取最新的选取率参考数据（平时每 24 小时自动检查一次）">${statsBusy ? '更新中…' : '更新选取率'}</button>`;
  const tb = `<button type="button" id="btn-tujian" class="foot-btn"${tujianBusy ? ' disabled' : ''} title="立即从迷乱奇境图鉴 miluantujian.com 下载最新的技能强化和英雄池数据（平时启动后在后台自动更新；连不上时用程序内置的图鉴）">${tujianBusy ? '更新中…' : '更新图鉴'}</button>`;
  return `<br><span class="foot-actions">${sb}${tb}<span id="tj-status" class="tj-status">${tujianText(tj)}</span></span>`;
}

async function updateStats() {
  if (statsBusy) return;
  statsBusy = true;
  const b = $('#btn-stats');
  if (b) { b.disabled = true; b.textContent = '更新中…'; }
  try {
    const r = await fetch('/api/update-stats', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{}' });
    const j = await r.json();
    if (j.error === 'only local') toast('只能在运行助手的电脑上更新选取率');
    else toast(j.message || (j.updated ? `已热更新至 ${j.date}` : '当前已是最新'));
    statsBusy = false;
    if (j.updated) render(await (await fetch('/api/advice')).json());  // SSE 也会推送，这里先刷一次
  } catch (e) {
    toast('更新失败：' + e);
  } finally {
    statsBusy = false;
    const b2 = $('#btn-stats');
    if (b2) { b2.disabled = false; b2.textContent = '更新选取率'; }
  }
}

async function updateTujian() {
  if (tujianBusy) return;
  tujianBusy = true;
  const b = $('#btn-tujian');
  if (b) { b.disabled = true; b.textContent = '更新中…'; }
  toast('正在从 miluantujian.com 下载图鉴，网络慢时可能要半分钟…');
  try {
    const r = await fetch('/api/update-tujian', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{}' });
    const j = await r.json();
    if (j.error === 'only local') toast('只能在运行助手的电脑上更新图鉴');
    else toast(j.message || (j.updated ? `图鉴已更新（日期 ${j.built}）` : '图鉴已是最新'));
    tujianBusy = false;
    if (j.ok) {  // 换了图鉴：英雄列表等目录数据也重新拿一次（SSE 也会推送新的建议）
      await loadCatalog();
      render(await (await fetch('/api/advice')).json());
    }
  } catch (e) {
    toast('更新图鉴失败：' + e);
  } finally {
    tujianBusy = false;
    const b2 = $('#btn-tujian');
    if (b2) { b2.disabled = false; b2.textContent = '更新图鉴'; }
  }
}
$('#foot').addEventListener('click', e => {
  if (e.target.closest('#btn-stats')) updateStats();
  else if (e.target.closest('#btn-tujian')) updateTujian();
});

setInterval(() => {
  if (!last || !last.status) return;
  const st = last.status;
  if (st.gsi_age != null) {
    const age = Math.round(st.gsi_age + (Date.now() - receivedAt) / 1000);
    $('#conn').title = `最后一次收到游戏数据：${age} 秒前（共 ${st.gsi_count} 次）`;
  } else {
    $('#conn').title = '还没有收到游戏数据';
  }
}, 1000);

// ---------- 手动模式 ----------
function syncManualUI() {
  $('#manual').hidden = !manual.enabled;
  $('#btn-mode').textContent = manual.enabled ? '实时' : '手动';
  $('#btn-mode').classList.toggle('on', manual.enabled);
  if (catalog) {
    const hero = catalog.heroes.find(h => h.id === manual.hero || h.npc === manual.hero);
    $('#m-hero').value = hero ? hero.id : '';
  }
  $('#m-gold').value = manual.gold == null ? '' : manual.gold;
  const byName = new Map((catalog ? catalog.items : []).map(i => [i.name, i]));
  $('#m-list').innerHTML = manual.items.map((n, i) => {
    const it = byName.get(n);
    return `<span class="chip">${esc(it ? it.cn : n)}<span class="x" data-i="${i}" title="移除">×</span></span>`;
  }).join('') || '<span class="empty">还没有物品。</span>';
}

async function pushManual() {
  syncManualUI();
  try {
    await fetch('/api/manual', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(manual) });
  } catch (e) { toast('提交失败：' + e); }
}

function resolveItem(text) {
  const v = text.trim();
  if (!v || !catalog) return null;
  if (displayToName.has(v)) return displayToName.get(v);
  const low = v.toLowerCase();
  const hit = catalog.items.find(i => i.cn === v || (i.en && i.en.toLowerCase() === low))
    || catalog.items.find(i => (i.cn && i.cn.includes(v)) || (i.en && i.en.toLowerCase().includes(low)));
  return hit ? hit.name : null;
}

async function loadCatalog() {
  const r = await fetch('/api/catalog');
  catalog = await r.json();
  catalog.items.forEach(i => itemInfo.set(i.name, i));
  if (last) render(last);  // 目录到了以后补上图标和数值
  catalog.items = catalog.items.filter(i => i.kind !== 'recipe' && i.kind !== 'souvenir');  // 手动输入物品时不列出卷轴和纪念品
  const sel = $('#m-hero');
  sel.querySelectorAll('option:not([value=""])').forEach(o => o.remove());  // 图鉴更新后会再调一次，先清掉旧的
  catalog.heroes.slice().sort((a, b) => a.cn.localeCompare(b.cn, 'zh-CN')).forEach(h => {
    const o = document.createElement('option'); o.value = h.id; o.textContent = h.cn; sel.appendChild(o);
  });
  const count = new Map();
  catalog.items.forEach(i => count.set(i.cn, (count.get(i.cn) || 0) + 1));
  const dl = $('#m-items');
  dl.replaceChildren();
  displayToName.clear();
  catalog.items.forEach(i => {
    const display = count.get(i.cn) > 1 ? `${i.cn} · ${i.name.replace(/^item_/, '')}` : i.cn;
    displayToName.set(display, i.name);
    const o = document.createElement('option'); o.value = display; o.label = `${i.en} ${i.cost || ''}`; dl.appendChild(o);
  });
  syncManualUI();
}

$('#btn-mode').addEventListener('click', () => { manual.enabled = !manual.enabled; pushManual(); });
$('#m-hero').addEventListener('change', e => { manual.hero = e.target.value || null; pushManual(); });
$('#m-gold').addEventListener('change', e => { manual.gold = e.target.value === '' ? null : Number(e.target.value); pushManual(); });
$('#m-search').addEventListener('keydown', e => {
  if (e.key !== 'Enter') return;
  const name = resolveItem(e.target.value);
  if (!name) { toast('没找到这个物品'); return; }
  manual.items.push(name); e.target.value = ''; pushManual();
});
$('#m-list').addEventListener('click', e => {
  const i = e.target.dataset && e.target.dataset.i;
  if (i == null) return;
  manual.items.splice(Number(i), 1); pushManual();
});
$('#m-clear').addEventListener('click', () => { manual.items = []; pushManual(); });
$('#m-copy').addEventListener('click', () => {
  if (!lastGsi || !lastGsi.inventory.length) { toast('还没有实时数据可复制'); return; }
  manual.items = lastGsi.inventory.filter(i => ['inventory', 'backpack', 'stash'].includes(i.loc)).map(i => i.name);
  manual.hero = lastGsi.hero ? (lastGsi.hero.id || lastGsi.hero.npc) : manual.hero;
  manual.gold = lastGsi.gold;
  pushManual(); toast('已复制实时数据');
});

$('#btn-pin').addEventListener('click', async () => {
  try {
    const r = await fetch('/api/topmost', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ on: !pinned }) });
    const j = await r.json();
    if (j.windows > 0) {
      pinned = !pinned; $('#btn-pin').classList.toggle('on', pinned);
      toast(pinned ? '已置顶（游戏用无边框窗口或窗口化都可以，独占全屏会挡住）' : '已取消置顶');
    } else {
      toast(j.error === 'only local' ? '只能在运行助手的电脑上置顶' : '没找到助手窗口');
    }
  } catch (e) { toast('置顶失败：' + e); }
});

// ---------- 连接 ----------
function connect() {
  const es = new EventSource('/api/events');
  es.addEventListener('advice', ev => {
    try { render(JSON.parse(ev.data)); } catch (err) { console.error(err); }
  });
  es.onerror = () => {
    $('#conn').className = 'dot';
    $('#hero').textContent = '与助手程序断开，正在重连…';
  };
}

loadCatalog().catch(e => toast('加载物品列表失败：' + e));
connect();

// 「标记本局英雄已通木偶王+」（英雄栏和成就区都有）：服务器按当前英雄记
document.addEventListener('click', ev => {
  const b = ev.target.closest('[data-puppet]');
  if (!b) return;
  b.disabled = true;
  postProgress({ id: 'current', value: true }, '/api/progress/hero').then(() => toast('已记录：本局英雄通关木偶王+'));
});
