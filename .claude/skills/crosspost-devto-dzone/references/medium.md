# Medium: build verified drafts, publish, verify

All snippets run through `browser_run_code_unsafe` with the code pasted **inline**. Replace `<REPO>` with the
absolute repo path. Each snippet serves the build output with `page.route('https://medium.com/__xp/**')`, so a
medium.com page can `fetch('/__xp/<name>.json')`.

The tool echoes the snippet back and its output gets clipped, so every snippet stores its result in `window.name`.
Read it with a second, short call: `browser_evaluate` with `() => window.name`.

## Contents
1. How Medium works here (read this first)
2. Status: what is already on Medium
3. Build every story as a verified draft (and publish)
4. Publish ready drafts when the rate limit allows
5. Verify the live stories
6. Fix a live story
7. Troubleshooting

## 1. How Medium works here

There is no API route: Medium stopped issuing integration tokens. Its **Import a story** tool
(`medium.com/p/import`) is not usable either: it dropped every code block and table of a test post, kept
"(English)" in the title, appended the blog's related-posts block, and failed outright on a long post. So a story
is made by **pasting prepared HTML into the editor** (`payload.medium_html`) and the rest goes through the
GraphQL calls the site itself makes (`POST /_/graphql`, session cookies, no token).

What the editor does to a paste, and what `crosspost.py` does about it:

| Pasted | Becomes | Handled by |
|---|---|---|
| `<h1>` | story title | title is the first line of `medium_html` |
| `<h4>` right after the title | the **subtitle** (shown on cards, feeds, link previews) | `medium_subtitle`; without it the preview reads "Introduction" |
| `<h2>`, `<h3>` | large heading | blog `##` |
| `<h4>` | small heading | blog `###`; deeper levels become bold lines |
| `<pre data-code-block-mode="2" data-code-block-lang="go">` | highlighted code block | `MEDIUM_LANG` map; mode `0` = plain |
| empty line inside `<pre>` | splits the block in two | empty lines carry one space |
| whitespace opening a `<pre>` | trimmed | the block's shared indentation is removed |
| `<table>` | one line of joined text | snippet renders each table to a PNG and uploads it |
| `<img src>` | figure, fetched by **Medium's servers** | src must be public: the blog, or Medium's CDN |
| `<li>` holding a code block or two paragraphs | empty items and empty code blocks | `medium_lists` flattens lists |
| nested list | one level | same |
| `<p>` inside `<blockquote>` | extra empty quote | one `<blockquote>` per paragraph |
| `<figcaption>` | dropped | Hydejack captions become an italic line |
| straight quotes in prose | curly quotes | the checks ignore quote style |

Three behaviours that cost a lot to find:

- **"Saved" is not saved.** The editor sends a paste to Medium in pieces, one `POST /p/<id>/deltas` every 5
  seconds, and shows "Saved" after the first piece. A long post needs 40 to 80 seconds. Leaving earlier stores a
  truncated story (missing cover, missing code blocks, text starting mid-article), and it looks fine in the
  editor you just left. The only proof is to **load the story again and compare it with the payload**, which
  the build snippet does. A "Leave site?" dialog means pieces are still unsent; it also makes the browser tool
  stop the snippet.
- **Publishing is rate limited: 5 stories per rolling 24 hours.** `setPostPublished` returned `RateLimited`
  after 5 stories on 2026-11-17, still did 22 hours later, and accepted exactly 5 more on 2026-11-18 once 24
  hours had passed since the first batch. "Schedule for later"
  (`updatePostPublishSchedule`) hits the same limit. Build every draft first, then publish in several sittings
  with section 4. Republishing a story that is already live is not limited.
- **Image fetches fail now and then.** A pasted `<img>` is fetched by Medium's servers and sometimes that
  fails for an image that is fine ("Something went wrong uploading the image"). The build snippet then uploads
  the blog's images itself from the repo. A failed fetch leaves no figure behind, which is one more reason the
  stored copy is compared image by image.
- **New stories are throttled too.** After about three new drafts in a few minutes the editor stays on
  `/new-story` and never creates the story. Nothing is lost; the build snippet waits two minutes and pastes again.

Calls used (all `POST https://medium.com/_/graphql` with a JSON array of one operation):

| Purpose | Mutation | Variables |
|---|---|---|
| canonical link | `updateCanonicalUrl(input: UpdateCanonicalUrlInput!)` | `{input: {postId, url}}` |
| topics | `setPostTags(targetPostId: ID!, tagNames: [String!]!)` | up to 5 names |
| publish | `setPostPublished(input: SetPostPublishedInput!)` | `{input: {postId}}`; `__typename` is `MutationSuccess` or `RateLimited` |
| read back | `postResult(id) { ... on Post { isPublished isLocked mediumUrl canonicalUrl previewContent { subtitle } tags { displayTitle } } }` | |
| my live stories | `viewer { postsConnection(first: 25, after: "") { edges { node { id title canonicalUrl } } pageInfo { hasNextPage endCursor } } }` | drafts are not in it: read their ids from the links on `/me/stories` |

Image upload: `POST /_/upload`, multipart field `uploadedFile`, header `X-XSRF-Token: window.GLOBALS.xsrfToken`
(that global exists on editor pages only). The answer holds `fileId`; the image is then
`https://cdn-images-1.medium.com/max/1600/<fileId>`. The subtitle box on the publish page
(`stageUpdatePostMetadata`) changes nothing, even when typed by hand; only the `<h4>` under the title works.

## 2. Status: what is already on Medium

Lists every post of the manifest as `live`, `draft` or `new`, matched by canonical URL. Run it before building
and again at the end. If the page shows "Sign in", ask the user to log in to Medium in the Playwright browser.

```js
async (page) => {
  const DATA = '<REPO>/.playwright-mcp/crosspost/';
  await page.goto('https://medium.com/me/stories', { waitUntil: 'domcontentloaded' });
  await page.waitForTimeout(3500);
  let n = -1, same = 0;
  while (same < 3) { await page.evaluate(() => window.scrollTo(0, document.body.scrollHeight)); await page.waitForTimeout(1200); const c = await page.locator('a[href*="/p/"][href*="/edit"]').count(); same = c === n ? same + 1 : 0; n = c; }
  const draftIds = await page.evaluate(() => [...new Set([...document.querySelectorAll('a[href*="/p/"][href*="/edit"]')].map(a => (a.href.match(/\/p\/([0-9a-f]+)\/edit/) || [])[1]).filter(Boolean))]);
  await page.route('https://medium.com/__xp/**', r => r.fulfill({ path: DATA + r.request().url().split('/__xp/')[1] }));
  const res = await page.evaluate(async draftIds => {
    const gql = async (query, variables) => (await (await fetch('/_/graphql', { method: 'POST', credentials: 'include', headers: { 'content-type': 'application/json' }, body: JSON.stringify([{ operationName: 'X', variables, query }]) })).json())[0].data;
    const viewer = (await gql('query X { viewer { id username } }', {})).viewer;
    if (!viewer) return 'NOT LOGGED IN';
    const stories = []; let after = '';
    for (let i = 0; i < 40; i++) { const c = (await gql('query X($after: String!) { viewer { postsConnection(first: 25, after: $after) { edges { node { id title canonicalUrl mediumUrl previewContent { subtitle } } } pageInfo { hasNextPage endCursor } } } }', { after })).viewer.postsConnection; stories.push(...c.edges.map(e => ({ ...e.node, live: true }))); if (!c.pageInfo.hasNextPage) break; after = c.pageInfo.endCursor; }
    for (const id of draftIds) { const b = (await gql('query X($postId: ID!) { postResult(id: $postId) { __typename ... on Post { id title canonicalUrl previewContent { subtitle } tags { displayTitle } } } }', { postId: id })).postResult; if (b && b.id) stories.push({ ...b, live: false }); }
    const man = await (await fetch('/__xp/manifest.json')).json();
    const norm = s => (s || '').replace(/\/$/, '');
    const lines = man.posts.map(p => { const s = stories.find(x => norm(x.canonicalUrl) === norm(p.canonical)) || stories.find(x => !x.canonicalUrl && x.title === p.title); return (s ? (s.live ? 'live  ' : 'draft ') : 'new   ') + p.name + (s ? ' ' + s.id + (s.live ? ' ' + s.mediumUrl : '') : ''); });
    return 'user ' + viewer.username + ', live stories ' + stories.filter(s => s.live).length + ', drafts ' + draftIds.length + '\n' + lines.join('\n');
  }, draftIds);
  await page.unroute('https://medium.com/__xp/**');
  await page.evaluate(o => { window.name = o; }, res);
  const l = res.split('\n');
  return l[0] + '\n' + ['live', 'draft', 'new'].map(k => k + ': ' + l.filter(x => x.startsWith(k + ' ')).length).join(', ');
}
```

## 3. Build every story as a verified draft (and publish)

For each post, in manifest order: open a new story (or the existing draft with the same canonical URL or title,
so a retry rebuilds in place and never makes a second copy), upload the tables as images, paste, wait until the
editor has stopped sending, **load the story again and compare what Medium stored with the payload** (every code
block, every paragraph, every image, the subtitle), then set the canonical link and the topics and read them
back. Only a story that passes all of it is published, and only with `PUBLISH = true`.

Start with `PUBLISH = false` and `NAMES` set to one post, open the draft (`https://medium.com/p/<id>/edit`), take
a screenshot of the top, a table and a code block, and show the user before going on. Then run the rest in batches
of about eight posts per call (a post takes about a minute). A post that fails stops the batch: read the line,
fix the cause and run the batch again.

```js
async (page) => {
  const REPO = '<REPO>/';
  const DATA = REPO + '.playwright-mcp/crosspost/';
  const SITE = 'https://xavidop.me/';
  const NAMES = null;        // null = every post in the manifest, in order; or a list of post names
  const PUBLISH = false;     // true = publish each new story once the stored copy is verified
  const REBUILD_LIVE = [];   // names of live stories to paste again and republish (section 6)
  const CSS = `body{margin:0;background:#fff}#t{display:inline-block;padding:2px;background:#fff}
table{border-collapse:collapse;font:15px/1.45 -apple-system,BlinkMacSystemFont,"Segoe UI",Helvetica,Arial,sans-serif;color:#242424;min-width:480px;max-width:860px}
th,td{border:1px solid #d9d9d9;padding:9px 13px;text-align:left;vertical-align:top}
th{background:#f4f4f4;font-weight:600}tr:nth-child(even) td{background:#fafafa}
code{font:13px/1.4 Menlo,Monaco,Consolas,monospace;background:#f0f0f0;padding:1px 5px;border-radius:3px}a{color:inherit}`;
  await page.context().grantPermissions(['clipboard-read', 'clipboard-write'], { origin: 'https://medium.com' });
  const out = [];
  const note = async line => { out.push(line); await page.evaluate(o => { window.name = o; }, out.join('\n')); };
  // A "Leave site?" dialog stops the snippet. It is only switched off after the save has gone quiet, and the
  // story is compared again after the reload, so nothing unsaved can slip through.
  const quiet = () => page.evaluate(() => { window.onbeforeunload = null; window.addEventListener('beforeunload', e => e.stopImmediatePropagation(), true); });
  const editor = async url => { await quiet(); await page.goto(url, { waitUntil: 'domcontentloaded' }); await page.locator('.postArticle-content .graf').first().waitFor({ timeout: 30000 }); await page.waitForTimeout(2500); };
  const serve = () => page.route('https://medium.com/__xp/**', r => r.fulfill({ path: DATA + r.request().url().split('/__xp/')[1] }));
  // Upload bytes to Medium from the editor page (it holds the XSRF token); returns the CDN URL.
  const upload = b64 => page.evaluate(async b64 => {
    const bin = atob(b64), u8 = new Uint8Array(bin.length); for (let i = 0; i < bin.length; i++) u8[i] = bin.charCodeAt(i);
    const type = u8[0] === 0xFF && u8[1] === 0xD8 ? 'image/jpeg' : u8[0] === 0x89 ? 'image/png' : u8[0] === 0x47 ? 'image/gif' : 'image/webp';
    const fd = new FormData(); fd.append('uploadedFile', new Blob([u8], { type }), 'image.' + type.split('/')[1]);
    const r = await fetch('/_/upload', { method: 'POST', credentials: 'include', headers: { 'X-XSRF-Token': window.GLOBALS.xsrfToken, 'X-Requested-With': 'XMLHttpRequest', 'Accept': 'application/json' }, body: fd });
    return 'https://cdn-images-1.medium.com/max/1600/' + JSON.parse((await r.text()).replace(/^[^{]*/, '')).payload.value.fileId;
  }, b64);
  const check = html => page.evaluate(src => {
    const d = document.createElement('div'); d.innerHTML = src;
    const r = document.querySelector('.postArticle-content');
    const code = s => s.replace(/ /g, ' ').split('\n').map(l => l.replace(/\s+$/, '')).join('\n').replace(/^\n+|\n+$/g, '');
    const text = s => s.replace(/[‘’“”'"]/g, '').replace(/…/g, '...').replace(/[–—-]+/g, '-').replace(/\s+/g, ' ').trim();
    const sp = [...d.querySelectorAll('pre')].map(e => code(e.textContent)), gp = [...r.querySelectorAll('pre')].map(e => code((e.querySelector('.pre--content') || e).innerText));
    const st = [...d.querySelectorAll('h1,p,li,h3,h4,blockquote')].filter(e => !e.querySelector('img')).map(e => text(e.textContent)).filter(Boolean);
    const gt = new Set([...r.querySelectorAll('.graf')].filter(e => !/PRE|FIGURE/.test(e.tagName)).map(e => text(e.textContent)));
    const miss = st.filter(t => !gt.has(t)).length, preBad = sp.filter((s, i) => s !== gp[i]).length + Math.abs(sp.length - gp.length);
    const figs = [...r.querySelectorAll('figure img')].filter(i => /cdn-images|miro\.medium/.test(i.src)).length, want = d.querySelectorAll('img').length;
    return { ok: preBad === 0 && miss === 0 && figs === want && !!r.querySelector('.graf--subtitle'), sum: 'pre ' + gp.length + '/' + sp.length + ' bad ' + preBad + ' prose ' + (st.length - miss) + '/' + st.length + ' fig ' + figs + '/' + want };
  }, html);

  // What already exists, by canonical URL (a draft that has none yet: by title).
  await quiet();
  await page.goto('https://medium.com/me/stories', { waitUntil: 'domcontentloaded' });
  await page.waitForTimeout(3500);
  let n = -1, same = 0;
  while (same < 3) { await page.evaluate(() => window.scrollTo(0, document.body.scrollHeight)); await page.waitForTimeout(1200); const c = await page.locator('a[href*="/p/"][href*="/edit"]').count(); same = c === n ? same + 1 : 0; n = c; }
  const draftIds = await page.evaluate(() => [...new Set([...document.querySelectorAll('a[href*="/p/"][href*="/edit"]')].map(a => (a.href.match(/\/p\/([0-9a-f]+)\/edit/) || [])[1]).filter(Boolean))]);
  await serve();
  const { stories, names } = await page.evaluate(async draftIds => {
    const gql = async (query, variables) => (await (await fetch('/_/graphql', { method: 'POST', credentials: 'include', headers: { 'content-type': 'application/json' }, body: JSON.stringify([{ operationName: 'X', variables, query }]) })).json())[0].data;
    const stories = []; let after = '';
    for (let i = 0; i < 40; i++) { const c = (await gql('query X($after: String!) { viewer { postsConnection(first: 25, after: $after) { edges { node { id title canonicalUrl } } pageInfo { hasNextPage endCursor } } } }', { after })).viewer.postsConnection; stories.push(...c.edges.map(e => ({ ...e.node, live: true }))); if (!c.pageInfo.hasNextPage) break; after = c.pageInfo.endCursor; }
    for (const id of draftIds) { const b = (await gql('query X($postId: ID!) { postResult(id: $postId) { __typename ... on Post { id title canonicalUrl } } }', { postId: id })).postResult; if (b && b.id) stories.push({ ...b, live: false }); }
    return { stories, names: (await (await fetch('/__xp/manifest.json')).json()).posts.map(p => p.name) };
  }, draftIds);
  await page.unroute('https://medium.com/__xp/**');
  const norm = s => (s || '').replace(/\/$/, '');
  let limited = false;

  for (const NAME of NAMES || names) {
    await serve();
    const p = await page.evaluate(async name => (await fetch('/__xp/' + name + '.json')).json(), NAME);
    await page.unroute('https://medium.com/__xp/**');
    const known = stories.find(s => norm(s.canonicalUrl) === norm(p.canonical)) || stories.find(s => !s.canonicalUrl && s.title === p.title);
    if (known && known.live && !REBUILD_LIVE.includes(NAME)) { await note(NAME + ' ' + known.id + ' already live, skipped'); continue; }
    let html = p.medium_html, id = known && known.id, st = { ok: false, sum: 'not pasted' }, tries = 0, ownImages = false, how = '';
    while (!st.ok && tries++ < 4) {
      await editor(id ? 'https://medium.com/p/' + id + '/edit' : 'https://medium.com/new-story');
      // Tables -> images: render each at 2x in a scratch tab, upload the PNG and point the <img> at Medium's
      // CDN, which the paste handler can fetch.
      const tables = html.match(/<table data-xp-table="\d+">[\s\S]*?<\/table>/g) || [];
      if (tables.length) {
        const tp = await page.context().newPage();
        try {
          await tp.goto('about:blank');
          const cdp = await tp.context().newCDPSession(tp);
          await cdp.send('Emulation.setDeviceMetricsOverride', { width: 1100, height: 900, deviceScaleFactor: 2, mobile: false });
          for (const t of tables) {
            await tp.setContent('<style>' + CSS + '</style><div id="t">' + t + '</div>', { waitUntil: 'load' });
            await tp.locator('#t').waitFor({ timeout: 10000 });
            html = html.replace(t, '<p><img src="' + await upload((await tp.locator('#t').screenshot({ scale: 'device' })).toString('base64')) + '" alt="Table"></p>');
          }
        } finally { await tp.close(); }
        await page.bringToFront();
      }
      // Fallback after "Something went wrong uploading the image": Medium's servers could not fetch a blog
      // image, so upload the blog's images from the repo instead.
      if (ownImages) {
        await page.route('https://medium.com/__repo/**', r => r.fulfill({ path: REPO + decodeURIComponent(r.request().url().split('/__repo/')[1]) }));
        for (const src of [...new Set((html.match(/<img src="[^"]+"/g) || []).map(m => m.slice(10, -1)).filter(u => u.startsWith(SITE)))]) {
          const b64 = await page.evaluate(async path => { const u8 = new Uint8Array(await (await fetch('/__repo/' + path)).arrayBuffer()); let s = ''; for (let i = 0; i < u8.length; i += 32768) s += String.fromCharCode.apply(null, u8.subarray(i, i + 32768)); return btoa(s); }, src.slice(SITE.length));
          html = html.split(src).join(await upload(b64));
        }
        await page.unroute('https://medium.com/__repo/**');
        how = ' (blog images uploaded from the repo)';
      }
      // Paste, then wait until the editor has stopped sending the story: no /deltas or upload request for 15 s.
      let pending = 0, last = Date.now();
      const busy = /\/deltas|\/_\/upload|\/new-story\?/;
      const onReq = r => { if (r.method() === 'POST' && busy.test(r.url())) { pending++; last = Date.now(); } };
      const onEnd = r => { if (r.method() === 'POST' && busy.test(r.url())) { pending--; last = Date.now(); } };
      page.on('request', onReq); page.on('requestfinished', onEnd); page.on('requestfailed', onEnd);
      await page.locator('.postArticle-content .graf').first().click({ timeout: 20000 });
      await page.keyboard.press('Meta+a');
      await page.evaluate(async h => navigator.clipboard.write([new ClipboardItem({ 'text/html': new Blob([h], { type: 'text/html' }), 'text/plain': new Blob([''], { type: 'text/plain' }) })]), html);
      await page.keyboard.press('Meta+v');
      const t0 = Date.now();
      let alert = '';
      while (Date.now() - t0 < 600000) {
        await page.waitForTimeout(2000);
        alert = await page.evaluate(() => ((document.querySelector('.overlay') || {}).innerText || '').slice(0, 80));
        id = id || (page.url().match(/\/p\/([0-9a-f]+)\/edit/) || [])[1];
        if (alert || (!id && Date.now() - t0 > 45000)) break;
        if (id && pending <= 0 && Date.now() - last > 15000 && Date.now() - t0 > 20000) break;
      }
      page.off('request', onReq); page.off('requestfinished', onEnd); page.off('requestfailed', onEnd);
      if (alert && /uploading the image/.test(alert) && !ownImages) { ownImages = true; st = { ok: false, sum: 'image upload refused' }; await page.locator('.overlay button', { hasText: 'OK' }).click().catch(() => {}); await page.waitForTimeout(8000); continue; }
      if (alert) { st = { ok: false, sum: 'ALERT ' + alert }; break; }
      if (!id) { st = { ok: false, sum: 'Medium did not create the story' }; await page.waitForTimeout(120000); continue; }
      // The proof is what Medium stored: load the story again and compare it with the payload.
      await editor('https://medium.com/p/' + id + '/edit');
      st = await check(html);
      st.sum += ' saved in ' + Math.round((Date.now() - t0) / 1000) + 's' + how;
    }
    let res = (st.ok ? 'OK ' : 'FAILED ') + st.sum;
    if (st.ok && await page.locator('button[data-action="republish"]').count()) {
      // A live story: "Save and publish" pushes the corrected version (not rate limited).
      await page.locator('button[data-action="republish"]').click();
      await page.waitForURL(/postPublishedType=repub/, { timeout: 30000 }).then(() => { res += ' REPUBLISHED'; }, () => { res += ' REPUBLISH DID NOT FINISH'; });
      await page.goto('https://medium.com/me/stories', { waitUntil: 'domcontentloaded' });
    } else if (st.ok) {
      const r = await page.evaluate(async ([id, p, publish]) => {
        const gql = async (operationName, query, variables) => { const r = await fetch('/_/graphql', { method: 'POST', credentials: 'include', headers: { 'content-type': 'application/json' }, body: JSON.stringify([{ operationName, variables, query }]) }); const j = await r.json().catch(() => null); return r.status === 200 && j && !j[0].errors ? j[0].data : { err: r.status + ' ' + JSON.stringify(j).slice(0, 160) }; };
        const plain = s => (s || '').replace(/[‘’“”'"]/g, '').slice(0, 100);
        const Q = 'query X($postId: ID!) { postResult(id: $postId) { __typename ... on Post { id isPublished isLocked mediumUrl canonicalUrl previewContent { subtitle } tags { displayTitle } } } }';
        const c = await gql('UpdateCanonicalUrl', 'mutation UpdateCanonicalUrl($input: UpdateCanonicalUrlInput!) { updateCanonicalUrl(input: $input) { __typename } }', { input: { postId: id, url: p.canonical } });
        const t = await gql('SetPostTagsMutation', 'mutation SetPostTagsMutation($targetPostId: ID!, $tagNames: [String!]!) { setPostTags(targetPostId: $targetPostId, tagNames: $tagNames) { __typename } }', { targetPostId: id, tagNames: p.medium_tags });
        let b = (await gql('X', Q, { postId: id })).postResult || {};
        const ready = !c.err && !t.err && b.canonicalUrl === p.canonical && (b.tags || []).length === p.medium_tags.length && plain((b.previewContent || {}).subtitle) === plain(p.medium_subtitle) && !b.isLocked;
        if (!ready) return 'NOT READY ' + JSON.stringify({ c, t, b }).slice(0, 300);
        if (!publish || b.isPublished) return 'draft ready';
        const pub = await gql('SubmitPublishPostMutation', 'mutation SubmitPublishPostMutation($input: SetPostPublishedInput!) { setPostPublished(input: $input) { __typename } }', { input: { postId: id } });
        const kind = pub.err || (pub.setPostPublished || {}).__typename;
        if (kind !== 'MutationSuccess') return 'draft ready, not published (' + kind + ')';
        await new Promise(r => setTimeout(r, 3000));
        b = (await gql('X', Q, { postId: id })).postResult || {};
        return (b.isPublished ? 'PUBLISHED ' : 'draft ready, publish unclear ') + b.mediumUrl;
      }, [id, p, PUBLISH && !limited]);
      if (/RateLimited/.test(r)) limited = true;   // keep building drafts, stop trying to publish
      res += ' ' + r;
    }
    await note(NAME + ' ' + (id || '-') + ' ' + res);
    if (!/draft ready|REPUBLISHED$|PUBLISHED http/.test(res)) break;
    if (/PUBLISHED http/.test(res)) await page.waitForTimeout(10000);
  }
  return 'done';
}
```

A good line reads `<name> <id> OK pre 42/42 bad 0 prose 145/145 fig 11/11 saved in 78s draft ready`.

## 4. Publish ready drafts when the rate limit allows

Needs no build output. It finds the drafts whose canonical URL points at the blog, checks that each has topics, a
real subtitle and no paywall, and publishes oldest first until `MAX` or until Medium answers `RateLimited`. Run it
with `MAX = 0` to list the queue. Put post names in `ORDER` when same-day posts must go out in reading order (an
introduction before its follow-ups).

```js
async (page) => {
  const MAX = 0;        // publish at most this many drafts now (0 = only list the queue)
  const ORDER = [];     // optional: post names in publish order; otherwise by canonical URL, oldest first
  const SITE = 'https://xavidop.me/';
  await page.goto('https://medium.com/me/stories', { waitUntil: 'domcontentloaded' });
  await page.waitForTimeout(3500);
  let n = -1, same = 0;
  while (same < 3) { await page.evaluate(() => window.scrollTo(0, document.body.scrollHeight)); await page.waitForTimeout(1200); const c = await page.locator('a[href*="/p/"][href*="/edit"]').count(); same = c === n ? same + 1 : 0; n = c; }
  const ids = await page.evaluate(() => [...new Set([...document.querySelectorAll('a[href*="/p/"][href*="/edit"]')].map(a => (a.href.match(/\/p\/([0-9a-f]+)\/edit/) || [])[1]).filter(Boolean))]);
  const res = await page.evaluate(async ([ids, max, order, site]) => {
    const gql = async (operationName, query, variables) => { const r = await fetch('/_/graphql', { method: 'POST', credentials: 'include', headers: { 'content-type': 'application/json' }, body: JSON.stringify([{ operationName, variables, query }]) }); const j = await r.json().catch(() => null); return r.status === 200 && j && !j[0].errors ? j[0].data : { err: r.status + ' ' + JSON.stringify(j).slice(0, 160) }; };
    const Q = 'query X($postId: ID!) { postResult(id: $postId) { __typename ... on Post { id title isPublished isLocked mediumUrl canonicalUrl previewContent { subtitle } tags { displayTitle } } } }';
    const sleep = ms => new Promise(r => setTimeout(r, ms));
    const posts = [];
    for (const id of ids) { const b = (await gql('X', Q, { postId: id })).postResult; if (b && (b.canonicalUrl || '').startsWith(site)) posts.push(b); }
    const name = b => b.canonicalUrl.replace(/\/$/, '').split('/').pop();
    const key = b => { const i = order.indexOf(name(b)); return i < 0 ? '1' + name(b) : '0' + String(i).padStart(4, '0'); };
    posts.sort((a, b) => key(a) < key(b) ? -1 : 1);
    const out = ['account drafts ' + ids.length + ', cross-posts among them ' + posts.length]; let done = 0;
    for (const b of posts) {
      const ready = b.tags.length > 0 && !b.isLocked && !!b.previewContent.subtitle && b.previewContent.subtitle !== 'Introduction';
      if (!ready) { out.push('NOT READY ' + name(b) + ' ' + b.id); continue; }
      if (done >= max) { out.push('draft     ' + name(b) + ' ' + b.id); continue; }
      const pub = await gql('SubmitPublishPostMutation', 'mutation SubmitPublishPostMutation($input: SetPostPublishedInput!) { setPostPublished(input: $input) { __typename } }', { input: { postId: b.id } });
      const kind = pub.err || (pub.setPostPublished || {}).__typename;
      if (kind !== 'MutationSuccess') { out.push('LIMIT     ' + name(b) + ' ' + b.id + ' (' + kind + ')'); max = 0; continue; }
      await sleep(3000);
      const a = (await gql('X', Q, { postId: b.id })).postResult || {};
      out.push((a.isPublished ? 'PUBLISHED ' : 'UNCLEAR   ') + name(b) + ' ' + a.mediumUrl); done++;
      await sleep(10000);
    }
    return out.join('\n');
  }, [ids, MAX, ORDER, SITE]);
  await page.evaluate(o => { window.name = o; }, res);
  const l = res.split('\n');
  return l[0] + '\n' + ['PUBLISHED', 'LIMIT', 'NOT READY', 'draft '].map(k => k.trim() + ': ' + l.filter(x => x.startsWith(k)).length).join(', ');
}
```

This publishes whatever the draft holds, so only drafts that passed section 3 belong in the queue. When drafts
stay behind, write the remaining queue (names in order) into the `crossposting-devto-dzone` memory so a later
session can finish it.

## 5. Verify the live stories

Reads each public page the way a reader gets it and compares the code blocks with the payload.

```js
async (page) => {
  const DATA = '<REPO>/.playwright-mcp/crosspost/';
  const LIVE = { '<post-name>': '<medium id>' };   // from the status output
  const out = [];
  for (const [name, id] of Object.entries(LIVE)) {
    await page.goto('https://medium.com/p/' + id, { waitUntil: 'domcontentloaded' });
    await page.waitForTimeout(4000);
    for (let i = 0; i < 10; i++) { await page.evaluate(() => window.scrollBy(0, 5000)); await page.waitForTimeout(300); }
    await page.route('**/__xp/**', r => r.fulfill({ path: DATA + r.request().url().split('/__xp/')[1], headers: { 'access-control-allow-origin': '*' } }));
    out.push(await page.evaluate(async n => {
      const p = await (await fetch('/__xp/' + n + '.json')).json();
      const d = document.createElement('div'); d.innerHTML = p.medium_html;
      const a = document.querySelector('article');
      const code = s => s.replace(/ /g, ' ').split('\n').map(l => l.replace(/\s+$/, '')).join('\n').replace(/^\n+|\n+$/g, '');
      const sp = [...d.querySelectorAll('pre')].map(e => code(e.textContent)), gp = [...a.querySelectorAll('pre')].map(e => code(e.innerText));
      const figs = a.querySelectorAll('figure').length, want = d.querySelectorAll('img').length + d.querySelectorAll('table').length;
      const ok = sp.length === gp.length && sp.every((s, i) => s === gp[i]) && figs === want && (document.querySelector('link[rel=canonical]') || {}).href === p.canonical && !/Member-only story/.test(a.innerText.slice(0, 400));
      return (ok ? 'OK    ' : 'CHECK ') + n + ' pre ' + gp.length + '/' + sp.length + ' figures ' + figs + '/' + want + ' canonical ' + ((document.querySelector('link[rel=canonical]') || {}).href === p.canonical) + ' description "' + ((document.querySelector('meta[property="og:description"]') || {}).content || '').slice(0, 60) + '"';
    }, name));
    await page.unroute('**/__xp/**');
  }
  await page.evaluate(o => { window.name = o; }, out.join('\n'));
  return out.join('\n');
}
```

## 6. Fix a live story

Change the blog post, run `crosspost.py build` again, and run the section 3 snippet with `NAMES = ['<post-name>']`
and `REBUILD_LIVE = ['<post-name>']`. It pastes the new version over the story, verifies the stored copy and
clicks "Save and publish". The URL, claps and responses stay.

## 7. Troubleshooting

| Symptom | Cause | Fix |
|---|---|---|
| Story is cut short, cover or code blocks missing, text starts mid-article | The page was left while the editor was still sending `/deltas` | Rebuild it with section 3; never judge a story by the editor it was pasted into |
| `Medium did not create the story` | New-story throttle (about three in a few minutes) | The snippet waits 2 minutes and retries; if it gives up, run the batch again |
| `draft ready, not published (RateLimited)` | Publish limit: 5 stories per rolling 24 hours | Keep building drafts; publish 5 a day with section 4, 24 hours after the previous batch |
| `bad N` in the check | A code block differs: usually a first line that lost its indentation | `crosspost.py` removes shared indentation; a block whose first line is indented deeper than the rest gets a build warning |
| `prose N-1/N`, the missing one is a quote | A blockquote with several paragraphs | The build writes one `<blockquote>` per paragraph |
| "Something went wrong uploading the image" | Medium's servers could not fetch an `<img>`. It also happens now and then with images that are fine (two mamori covers on 2026-11-17 and 19) | The section 3 snippet pastes again with the blog's images uploaded from the repo through `/_/upload`. A `data:` URI or an image missing from the repo still fails |
| A live story has no cover, the first image is a table | The cover fetch failed on a build made before the reload check existed | Rebuild it with section 6 |
| `Cannot read properties of undefined (reading 'xsrfToken')` | Upload attempted from a page that is not the editor | Upload from `/new-story` or `/p/<id>/edit` |
| Snippet ends early with "Modal state" | A "Leave site?" dialog: the editor had unsent changes | Wait for the save to go quiet before navigating (section 3 does) |
| Table screenshot times out on `#t` | Scratch tab not ready | `goto('about:blank')` before `setContent`, as in the snippet |
| Card or link preview says "Introduction" | Story has no subtitle line | Rebuild with a `medium_subtitle` (section 6 for a live story) |
| Canonical URL 404s | Post folder and front matter categories differ (`genkit/_posts` + `categories: [gcp, genkit]` is `/genkit/gcp/...`) | `crosspost.py` builds the permalink folder first; check new layouts with a request before publishing |
