---
name: crosspost-devto-dzone
description: Cross-post (syndicate) articles from Xavi's Jekyll blog xavidop.me to dev.to (https://dev.to/xavidop), DZone (https://dzone.com/authors/xavidop) and Medium (https://medium.com/@xavidop), with canonical links back to the blog. Covers finding which posts are not published yet, converting kramdown/Jekyll markdown for each platform, publishing on dev.to, submitting to DZone moderation, and building, verifying and publishing Medium stories through the logged-in browser. Use this whenever the user asks to publish, republish, share, cross-post or syndicate blog posts or "my articles" on dev.to, DEV Community, Forem, DZone or Medium, asks which posts are still missing on those sites, wants the pending Medium drafts published, or wants to fix a cross-posted article there, even if they only name one of the platforms.
---

# Cross-post blog posts to dev.to, DZone and Medium

Posts live in `<folder>/_posts/YYYY-MM-DD-slug.md` and are canonical on `https://xavidop.me/<categories>/<name>/`
(the folder first, then any other front matter category: `genkit/_posts` with `categories: [gcp, genkit]` is
`/genkit/gcp/<name>/`). dev.to publishes immediately; DZone only takes submissions to its editorial moderation
queue; Medium publishes immediately but only a few stories per day. Every copy points back to xavidop.me (dev.to
`canonical_url`, DZone "Original Source", Medium canonical link) so search credit stays with the blog.

No site gets an API key here: everything goes through the **user's logged-in sessions in the Playwright MCP
browser**. dev.to's editor endpoints, DZone's editor form and Medium's editor plus its GraphQL calls are driven
with `browser_run_code_unsafe`.

## Ground rules

- **Publishing is public and outward-facing.** The user's request to cross-post authorizes it, but list the exact
  posts you are about to publish first. Never publish anything already on the platform (check both published and
  drafts), and never create a second copy when a run is retried: the snippets are written to skip or rebuild
  existing items.
- **Keep executed code visible.** Paste the snippets from the reference files inline into
  `browser_run_code_unsafe`. Only data (JSON payloads, JPEGs) is read from disk, through `page.route`. Loading a
  JS file via the tool's `filename` parameter was blocked by the auto-mode permission check as unreviewable code;
  do not route around such a denial, ask the user instead.
- **Content stays the blog's content.** Do not rewrite articles. The only new text is the short description, the
  Medium subtitle and the tags. They follow Xavi's style: no em dashes, plain and direct, his voice (see the
  `writing-style-preferences` memory). Format changes a platform forces (Medium has no tables, so they become
  images) are fine; say so in the report.
- Verify each step with real output (API state, reloaded forms, screenshots) before claiming it worked. On
  Medium that means comparing the **stored** story after a reload, not the editor you pasted into.

## Workflow

Paths below are relative to the repo root. `SK=.claude/skills/crosspost-devto-dzone`.

### 1. Pick the posts and check what already exists

```bash
python3 $SK/scripts/crosspost.py status --since YYYY-MM-DD      # or: status <post-name> ...
```

This lists posts in the range and whether dev.to already has them (matched by canonical URL, then title). It sees
only public dev.to articles, and it cannot see DZone or Medium (Cloudflare blocks scripts). So also run the browser
checks after the build in step 3 produces the manifest: the dev.to session check (`references/devto.md` §1, which
includes drafts), the DZone status check (`references/dzone.md` §2) and the Medium status
(`references/medium.md` §2). Skip non-English posts (`lang=es`) unless the user asks for them.

Before any browser step, make sure the user is logged in to the sites involved in the Playwright browser. If not,
ask them to log in there and wait.

When the user names one platform, work on that one only: `--targets` in step 3 builds just what it needs.

### 2. Write the overrides (short descriptions, tags, series, type, order)

```bash
python3 $SK/scripts/crosspost.py init-overrides <names...> --out <scratchpad>/overrides.json
```

Then edit that file (keep it outside the repo). For each post:

- `short_description`: **120-175 characters** (DZone's TL;DR limit), no em dashes. It becomes the dev.to
  description, DZone's TL;DR and DZone's meta description. Condense the post's own `_full_description`; keep its
  hook and its concrete numbers ("73 lines in Genkit Go against 272 in LangChainGo"). Not needed for a
  Medium-only build. For a post that is already on dev.to, reuse its description from
  `https://dev.to/api/articles?username=xavidop`.
- `tags`: 1-4 lowercase alphanumeric dev.to tags, most relevant first. Prefer tags people follow (`go`, `ai`,
  `devops`, `kubernetes`, `aws`, `azure`, `googlecloud`, `security`, `opensource`, `tutorial`, `llm`) plus one
  specific one (`genkit`, `langchain`, `cicd`).
- `series`: a dev.to series name for launch sets that read in order (existing: `mamori`, `senro`, `jev`, `tamesu`,
  `hikyaku`), else `null`.
- `dzone_type`: `analysis` for comparisons, `tutorial` for guides (also `opinion`, `news`, `review`).
- `medium_tags` (optional): up to 5 Medium topic names. Left out, they come from `tags` through the
  `MEDIUM_TOPICS` map in the script (`go` becomes `Golang`, `ai` becomes `AI`).
- `medium_subtitle` (optional): the line under the story title, **at most 140 characters**, no em dashes. Left
  out, it is as many whole sentences of the short description (or the post description) as fit; the build asks
  for one when not even the first sentence fits. Shorten the short description rather than writing something new.
- `order`: publish order. Oldest first; inside a series, the introduction first and then the natural reading order.

### 3. Build the payloads

```bash
python3 $SK/scripts/crosspost.py build --overrides <scratchpad>/overrides.json [--targets devto,dzone,medium]
```

Writes `.playwright-mcp/crosspost/<name>.json`, `img/<name>.jpg` and `manifest.json` (that folder is where the
Playwright MCP server is allowed to read from). The build strips the frontmatter and Hydejack TOC seed, drops the
`{% raw %}` / `{% endraw %}` guards (on their own lines or inline), turns a Hydejack figure caption into an italic
line, swaps each ```mermaid block for the image `assets/img/blog/mermaid/<post-name>-<n>.png` when it exists (no
platform draws Mermaid; take the image from the diagram on the live blog in light mode, at twice its size),
resolves `{% post_url %}` and root-relative links to absolute xavidop.me URLs, re-fences code blocks that contain
``` (dev.to breaks on them), renders DZone HTML with pandoc in DZone's code-block format, makes a JPEG cover under
350 KB, and renders the HTML that survives a paste into Medium's editor (`medium_html`, see
`references/medium.md` §1). It refuses to build when an override breaks a rule, and prints warnings for anything
it could not map. Needs `pandoc`, and `sips` (macOS) for the covers.

Before publishing anywhere, request every canonical URL, image and internal link of the payloads once. A 404 there
is either a permalink the script got wrong or a dead link in the blog post itself; fix the post (and tell the
user) rather than carrying the dead link to three sites.

### 4. dev.to

Follow `references/devto.md`: session check → preview validation of every post (no side effects) → first post as
a draft, check its fields and a screenshot of the preview → publish all in manifest order → verify.

### 5. DZone

Follow `references/dzone.md`: status check → submit `new` posts in batches of up to five → verify that every post
reads `MODERATION`.

### 6. Medium

Follow `references/medium.md`: status → build the first post as a draft and show the user a screenshot → build
every story as a verified draft (§3) → publish. Medium rate-limits publishing (5 stories, then `RateLimited` for
well over an hour), so for more than a handful of posts build all the drafts first and publish with §4 over
several sittings; tell the user how many went live and how many wait. Each published story notifies the
followers, so for a large backlog ask the user about the pace before the first publish.

### 7. Clean up and report

- `rm -rf .playwright-mcp` (build output, screenshots and console logs from the browser tool; never commit it)
  and confirm `git status` shows only what you meant to change.
- Update the `crossposting-devto-dzone` memory with the date of the newest post cross-posted per site, and with
  the queue of Medium drafts that still wait for the rate limit.
- Report to the user:
  - dev.to: one link per published article, grouped by series or topic.
  - DZone: count submitted and "In Moderation"; editors publish later and may retitle.
  - Medium: links to the live stories, and the drafts that are ready but not published yet.
  - Anything that differs from the blog version (new short descriptions, JPEG covers on DZone, dev.to's tab
    expansion in code, tables as images and the subtitle line on Medium) and anything skipped or left as a
    draft, with the reason.
  - Anything odd you noticed on the accounts or in the blog posts (a broken title on an older post, a dead
    internal link), and whether you fixed it.

## Files

- `scripts/crosspost.py`: `status`, `init-overrides`, `build`. Constants at the top hold the dev.to username,
  DZone's TL;DR limits, the JPEG size cap, the code-language maps for DZone and Medium and the Medium topic names.
- `references/devto.md`: dev.to snippets (session check, preview validation, draft, publish, verify) and fixes.
- `references/dzone.md`: DZone editor model, snippets (status, batch submit, verify) and fixes.
- `references/medium.md`: how Medium's editor treats a paste, its GraphQL calls and limits, snippets (status,
  build + verify, publish queue, verify live, fix a live story) and fixes.
