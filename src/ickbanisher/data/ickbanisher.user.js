// ==UserScript==
// @name         ickbanisher
// @namespace    ickbanisher
// @version      __ICKB_VERSION__
// @description  Hide Reddit posts you don't want to see, and learn from what you block.
// @match        https://www.reddit.com/*
// @match        https://sh.reddit.com/*
// @run-at       document-start
// @inject-into  content
// @noframes
// @grant        GM_xmlhttpRequest
// @grant        GM_getValue
// @grant        GM_setValue
// @grant        GM_registerMenuCommand
// @connect      127.0.0.1
// @connect      localhost
// @downloadURL  http://127.0.0.1:__ICKB_PORT__/__ICKB_TOKEN__/ickbanisher.user.js
// @updateURL    http://127.0.0.1:__ICKB_PORT__/__ICKB_TOKEN__/ickbanisher.user.js
// ==/UserScript==

(() => {
  'use strict';

  // Every Reddit (Shreddit) selector lives here: when Reddit changes its markup, edit this map.
  const SEL = {
    post: 'shreddit-post',
    card: 'article', // light-DOM wrapper around a feed post; controls go here
    flair: 'shreddit-post-flair',
    body: '[slot="text-body"]',
    comment: 'shreddit-comment[author]',
    commentBody: '[slot="comment"]', // first match inside the comment; replies come after it
    commentMeta: '[slot="commentMeta"]', // author line; controls go here
    search: '[data-testid="sdui-post-unit"]',
    searchCard: 'search-telemetry-tracker', // its data-faceplate-tracking-context JSON has post + subreddit
    searchTitle: '[data-testid="post-title-text"]',
  };

  // ---- pure functions: also loaded by tests/matcher.test.mjs ----

  const escapeRx = (s) => s.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');

  const terse = (k) =>
    k.pattern ? `k:/${k.pattern}/${k.flags || ''}` : k.subreddit ? `r/${k.subreddit}:${k.phrase}` : `k:${k.phrase}`;

  function compile(rules) {
    const pinned = rules.pinned || {};
    const learned = rules.learned || {};
    const names = (kind) => new Set([...(pinned[kind] || []), ...(learned[kind] || []).map((r) => r.name)]);
    const keywords = [...(pinned.keywords || []), ...(learned.keywords || [])].flatMap((k) => {
      try {
        const rx = k.pattern
          ? new RegExp(k.pattern, k.flags || '')
          : new RegExp(`(?<![\\p{L}\\p{N}_])${escapeRx(k.phrase)}(?![\\p{L}\\p{N}_])`, 'iu');
        return [{ rx, sub: k.subreddit || '', label: terse(k) }];
      } catch {
        return []; // an invalid pinned pattern is skipped; the other rules keep working
      }
    });
    return { subs: names('subreddits'), users: names('users'), domains: new Set(pinned.domains || []), keywords };
  }

  // Label of the first rule that hides `item`, or ''.
  function matches(item, c) {
    if (item.sub && c.subs.has(item.sub)) return `r/${item.sub}`;
    if (item.author && c.users.has(item.author)) return `u/${item.author}`;
    for (const d of c.domains) if (item.domain && (item.domain === d || item.domain.endsWith(`.${d}`))) return `d:${d}`;
    const text = [item.title, item.flair, item.body].join('\n');
    for (const k of c.keywords) if ((!k.sub || k.sub === item.sub) && k.rx.test(text)) return k.label;
    return '';
  }

  // Hides exact-name rules before the page paints. matches() stays the source of truth.
  function css(c) {
    const q = (s) => s.replace(/["\\]/g, '\\$&');
    const posts = [];
    const comments = [];
    for (const s of c.subs) posts.push(`shreddit-post[subreddit-prefixed-name="r/${q(s)}" i]`);
    for (const u of c.users) {
      posts.push(`shreddit-post[author="${q(u)}" i]`);
      comments.push(`shreddit-comment[author="${q(u)}" i]`);
    }
    for (const d of c.domains) posts.push(`shreddit-post[domain="${q(d)}" i]`, `shreddit-post[domain$=".${q(d)}" i]`);
    if (!posts.length && !comments.length) return '';
    const all = [...posts, ...comments].join(',');
    const cards = posts.length ? `, html:not(.ickb-reveal) ${SEL.card}:has(:is(${posts.join(',')}))` : '';
    return `html:not(.ickb-reveal) :is(${all})${cards} {display:none !important}\n`;
  }

  if (typeof document === 'undefined') {
    module.exports = { compile, matches, css };
    return;
  }

  // ---- browser ----

  const BRIDGE = 'http://127.0.0.1:__ICKB_PORT__';
  const TOKEN = '__ICKB_TOKEN__';
  const UNDO_MS = 5000;
  const SUB_RX = /^[a-z0-9_]{2,21}$/;
  const USER_RX = /^[a-z0-9_-]{3,20}$/;
  const BASE_CSS = `
html:not(.ickb-reveal) .ickb-hidden {display:none !important}
.ickb-reveal .ickb-hidden {opacity:.45; outline:2px dashed #d33}
.ickb-bar {display:flex; gap:6px; align-items:center; margin:2px 8px; font:12px/1.6 system-ui,sans-serif}
.ickb-bar button, #ickb-toast button {all:unset; cursor:pointer; padding:0 6px; border:1px solid currentColor; border-radius:8px; opacity:.65}
.ickb-bar button:hover, .ickb-bar button:focus-visible, #ickb-toast button:focus-visible {opacity:1; outline:2px solid}
.ickb-label, .ickb-allow {display:none}
.ickb-reveal .ickb-on .ickb-label, .ickb-reveal .ickb-on .ickb-allow {display:inline}
#ickb-toast {position:fixed; left:16px; bottom:16px; z-index:2147483647; display:flex; gap:12px; padding:8px 12px;
  border-radius:8px; background:#222; color:#fff; font:14px system-ui,sans-serif}
`;

  let rules = GM_getValue('rules', null) || { version: 0, pinned: {}, learned: {} };
  let compiled = compile(rules);
  const bars = new WeakMap();
  const style = document.createElement('style');
  style.id = 'ickb-style';
  // Firefox can run document-start scripts before <html> exists: mount once it does.
  const mountStyle = () => style.isConnected || document.documentElement?.append(style);
  mountStyle();
  if (BRIDGE.includes('ICKB_PORT')) {
    console.error('ickbanisher: this copy was not installed from the bridge; open the link `ickbanisher url` prints');
  }

  const attr = (el, name) => (el.getAttribute(name) || '').trim();
  // Text of el without our own control bar.
  const textOf = (el) =>
    el
      ? [...el.childNodes]
          .filter((n) => !n.classList?.contains('ickb-bar'))
          .map((n) => n.textContent)
          .join(' ')
          .replace(/\s+/g, ' ')
          .trim()
      : '';

  function itemOf(el, kind) {
    if (kind === 'comment') {
      const body = textOf(el.querySelector(SEL.commentBody)).slice(0, 500);
      return { sub: '', author: attr(el, 'author').toLowerCase(), domain: '', title: '', flair: '', body, url: attr(el, 'permalink') };
    }
    if (kind === 'search') {
      let ctx = {};
      try {
        ctx = JSON.parse(cardOf(el, kind).getAttribute('data-faceplate-tracking-context') || '{}');
      } catch {
        // unreadable context: fall back to the visible title
      }
      const link = el.querySelector(SEL.searchTitle);
      const sub = (ctx.subreddit?.name || '').replace(/^r\//i, '').toLowerCase();
      const title = ctx.post?.title || textOf(link);
      return { sub, author: '', domain: '', title, flair: '', body: '', url: link?.getAttribute('href') || '' };
    }
    return {
      sub: attr(el, 'subreddit-prefixed-name').replace(/^r\//i, '').toLowerCase(),
      author: attr(el, 'author').toLowerCase(),
      domain: attr(el, 'domain').toLowerCase(),
      title: attr(el, 'post-title'),
      flair: textOf(el.querySelector(SEL.flair)),
      body: textOf(el.querySelector(SEL.body)).slice(0, 500),
      url: attr(el, 'permalink'),
    };
  }

  const cardOf = (el, kind) =>
    kind === 'post' ? el.closest(SEL.card) || el : kind === 'search' ? el.closest(SEL.searchCard) || el : el;

  const eventOf = (action, it, rule) => ({
    action,
    subreddit: it.sub,
    author: it.author,
    title: it.title,
    flair: it.flair,
    body: it.body,
    url: it.url,
    rule,
  });

  const api = (method, path, body, headers = {}) =>
    new Promise((resolve, reject) =>
      GM_xmlhttpRequest({
        method,
        url: BRIDGE + path,
        anonymous: true,
        timeout: 5000,
        headers: { 'X-Ickbanisher-Token': TOKEN, 'Content-Type': 'application/json', ...headers },
        data: body ? JSON.stringify(body) : undefined,
        onload: resolve,
        onerror: reject,
        ontimeout: reject,
      }),
    );

  const outbox = () => GM_getValue('outbox', []);
  const setOutbox = (items) => GM_setValue('outbox', items);

  function setRules(next) {
    rules = next;
    GM_setValue('rules', next);
    refresh();
  }

  // Server rules plus blocks still waiting in the outbox, then re-check the whole page.
  function refresh() {
    compiled = compile(rules);
    for (const e of outbox()) if (e.local) compiled[e.local.kind].add(e.local.name);
    style.textContent = BASE_CSS + css(compiled);
    scan(document);
  }

  function button(act, label, title) {
    const b = document.createElement('button');
    b.type = 'button';
    b.className = `ickb-${act}`;
    b.dataset.act = act;
    b.textContent = label;
    b.title = title;
    b.setAttribute('aria-label', title);
    return b;
  }

  function makeBar(el, kind) {
    const bar = document.createElement('div');
    bar.className = 'ickb-bar';
    if (kind === 'post') {
      bar.append(button('block', '×', 'Hide this post'), button('sub', 'r/×', 'Block this subreddit'));
    }
    const label = document.createElement('span');
    label.className = 'ickb-label';
    bar.append(button('user', 'u/×', 'Block this user'), label, button('allow', 'allow', 'Show this: it was hidden by mistake'));
    bar.addEventListener('click', (e) => {
      const b = e.target.closest('button[data-act]');
      if (!b) return;
      e.preventDefault();
      e.stopPropagation(); // keep Reddit from opening the post
      act(b.dataset.act, el, kind);
    });
    return bar;
  }

  function handle(el, kind) {
    const card = cardOf(el, kind);
    if (!bars.has(el)) {
      // Light DOM only: nodes appended inside shreddit-post's shadow host would not render.
      // Search results get no controls; they are only filtered.
      const host =
        kind === 'post' ? (card !== el ? card : null) : kind === 'comment' ? el.querySelector(SEL.commentMeta) : null;
      if (host && host.closest(SEL.comment + ', ' + SEL.card) === (kind === 'post' ? card : el)) {
        const bar = makeBar(el, kind);
        bars.set(el, bar);
        host.append(bar);
      }
    }
    const force = card.dataset.ickbForce;
    const label = force === 'show' ? '' : force === 'hide' ? 'you' : matches(itemOf(el, kind), compiled);
    card.classList.toggle('ickb-hidden', !!label);
    if (label) card.dataset.ickbRule = label;
    else delete card.dataset.ickbRule;
    const bar = bars.get(el);
    if (bar) {
      bar.classList.toggle('ickb-on', !!label);
      bar.querySelector('.ickb-label').textContent = label && `hidden by ${label}`;
    }
  }

  const within = (root, sel) => [...(root.matches?.(sel) ? [root] : []), ...root.querySelectorAll(sel)];

  function scan(root) {
    for (const p of within(root, SEL.post)) handle(p, 'post');
    for (const c of within(root, SEL.comment)) handle(c, 'comment');
    for (const s of within(root, SEL.search)) handle(s, 'search');
  }

  // Everything you do is queued for UNDO_MS, then sent. The queue survives a closed tab or a
  // stopped bridge: the next page load sends it.
  function queue(entry, message, onUndo) {
    Object.assign(entry, { id: Math.random().toString(36).slice(2), due: Date.now() + UNDO_MS });
    setOutbox([...outbox(), entry]);
    refresh();
    toast(message, () => {
      setOutbox(outbox().filter((e) => e.id !== entry.id));
      onUndo?.();
      refresh();
    });
  }

  function act(action, el, kind) {
    const it = itemOf(el, kind);
    const card = cardOf(el, kind);
    if (action === 'block') {
      card.dataset.ickbForce = 'hide';
      queue({ path: '/v1/events', body: eventOf('block', it) }, 'Post hidden', () => delete card.dataset.ickbForce);
    } else if (action === 'allow') {
      const rule = card.dataset.ickbRule;
      card.dataset.ickbForce = 'show';
      queue({ path: '/v1/events', body: eventOf('allow', it, rule) }, `Allowed (was hidden by ${rule})`, () => delete card.dataset.ickbForce);
    } else {
      const [prefix, name, ok, kindKey] =
        action === 'sub' ? ['r/', it.sub, SUB_RX, 'subs'] : ['u/', it.author, USER_RX, 'users'];
      if (!ok.test(name)) return toast(`Can't block "${name || 'unknown'}"`);
      queue({ path: '/v1/rules/manual', body: { add: prefix + name }, local: { kind: kindKey, name } }, `Blocked ${prefix}${name}`);
    }
  }

  function toast(message, onUndo) {
    document.getElementById('ickb-toast')?.remove();
    const t = document.createElement('div');
    t.id = 'ickb-toast';
    t.setAttribute('role', 'status');
    t.append(message);
    if (onUndo) {
      const b = button('undo', 'Undo', 'Undo');
      b.addEventListener('click', () => {
        t.remove();
        onUndo();
      });
      t.append(b);
    }
    document.body.append(t);
    setTimeout(() => t.remove(), UNDO_MS);
  }

  let flushing = false;
  async function flush() {
    if (flushing) return;
    flushing = true;
    let changed = false;
    try {
      for (const e of outbox().filter((x) => x.due <= Date.now())) {
        let r;
        try {
          r = await api('POST', e.path, e.body);
        } catch {
          break; // bridge not reachable: keep everything for the next try
        }
        if (r.status >= 500) break;
        setOutbox(outbox().filter((x) => x.id !== e.id)); // sent, or refused for good (4xx)
        changed = true;
        if (r.status !== 200) console.warn('ickbanisher: bridge refused', e.body, r.responseText);
        else if (e.path === '/v1/rules/manual') rules = JSON.parse(r.responseText);
      }
    } finally {
      flushing = false;
      if (changed) setRules(rules);
    }
  }

  async function pull() {
    try {
      const r = await api('GET', '/v1/rules', null, { 'If-None-Match': `"${rules.version}"` });
      if (r.status === 200) setRules(JSON.parse(r.responseText));
      else if (r.status !== 304) console.warn('ickbanisher: GET /v1/rules returned', r.status);
    } catch {
      // Keep using the cached rules; clicks wait in the outbox until the bridge answers.
      console.warn(`ickbanisher: bridge not reachable at ${BRIDGE}; clicks are queued`);
    }
  }

  async function addRule() {
    const text = prompt('ickbanisher rule:   r/sub   u/user   d:domain   k:phrase   k:/regex/i   r/sub:phrase');
    if (!text) return;
    try {
      const r = await api('POST', '/v1/rules/manual', { add: text });
      if (r.status !== 200) return toast(`Not added: ${JSON.parse(r.responseText).error}`);
      setRules(JSON.parse(r.responseText));
      toast(`Added ${text}`);
    } catch {
      toast('The ickbanisher bridge is not running; rule not added');
    }
  }

  const toggleReveal = () => document.documentElement.classList.toggle('ickb-reveal');

  new MutationObserver((records) => {
    mountStyle();
    for (const r of records) {
      for (const n of r.addedNodes) {
        if (n.nodeType !== 1 || n.closest('.ickb-bar, #ickb-toast')) continue;
        scan(n);
        // Text and flair can arrive after the post or comment element itself.
        const host = n.parentElement?.closest(`${SEL.post}, ${SEL.comment}`);
        if (host) handle(host, host.matches(SEL.post) ? 'post' : 'comment');
      }
    }
  }).observe(document, { childList: true, subtree: true });

  document.addEventListener(
    'keydown',
    (e) => {
      if (e.altKey && e.shiftKey && e.code === 'KeyF') {
        e.preventDefault();
        addRule();
      }
    },
    true,
  );
  GM_registerMenuCommand('Add a rule (Alt+Shift+F)', addRule);
  GM_registerMenuCommand('Show / hide hidden items', toggleReveal);

  refresh();
  flush().then(pull);
  setInterval(flush, 1000);
})();
