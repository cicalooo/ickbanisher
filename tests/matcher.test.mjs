// node --test tests/matcher.test.mjs : the userscript's pure matching functions.
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';
import vm from 'node:vm';

const src = readFileSync(new URL('../src/ickbanisher/data/ickbanisher.user.js', import.meta.url), 'utf8');
const module = { exports: {} };
vm.runInNewContext(src, { module }); // no `document`, so the script exports instead of starting
const { compile, matches, css } = module.exports;

const rules = {
  pinned: {
    subreddits: ['badsub'],
    users: ['spammer'],
    domains: ['spam.com'],
    keywords: [{ pattern: 'crypto\\s*moon', flags: 'i' }, { phrase: 'ai art', subreddit: 'pics' }, { pattern: '(' }],
  },
  learned: { subreddits: [{ name: 'noisy' }], users: [], keywords: [{ id: 'kw_001', phrase: 'drama' }] },
};
const c = compile(rules);
const post = (o) => ({ sub: 'ok', author: 'someone', domain: '', title: '', flair: '', body: '', ...o });

test('names and domains', () => {
  assert.equal(matches(post({ sub: 'badsub' }), c), 'r/badsub');
  assert.equal(matches(post({ sub: 'noisy' }), c), 'r/noisy');
  assert.equal(matches(post({ author: 'spammer' }), c), 'u/spammer');
  assert.equal(matches(post({ domain: 'cdn.spam.com' }), c), 'd:spam.com');
  assert.equal(matches(post({ domain: 'notspam.com' }), c), '');
});

test('phrases match whole words only, any case', () => {
  assert.equal(matches(post({ title: 'More DRAMA today' }), c), 'k:drama');
  assert.equal(matches(post({ title: 'melodramatic cat' }), c), '');
  assert.equal(matches(post({ flair: 'Drama' }), c), 'k:drama');
});

test('subreddit-scoped phrase and pinned regex', () => {
  assert.equal(matches(post({ sub: 'pics', title: 'My AI art' }), c), 'r/pics:ai art');
  assert.equal(matches(post({ sub: 'art', title: 'My AI art' }), c), '');
  assert.equal(matches(post({ body: 'CRYPTO  moon soon' }), c), 'k:/crypto\\s*moon/i');
});

test('an invalid pinned pattern is skipped', () => {
  assert.equal(c.keywords.length, 3);
});

test('css hides exact names, scoped off in reveal mode', () => {
  const out = css(c);
  assert.match(out, /html:not\(\.ickb-reveal\)/);
  assert.match(out, /shreddit-post\[subreddit-prefixed-name="r\/badsub" i\]/);
  assert.match(out, /shreddit-comment\[author="spammer" i\]/);
  assert.match(out, /article:has\(/);
  assert.equal(css(compile({})), '');
});
