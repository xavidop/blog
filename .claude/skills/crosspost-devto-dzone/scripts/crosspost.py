#!/usr/bin/env python3
"""Cross-post helper for the xavidop.me Jekyll blog: find posts, check dev.to, build dev.to + DZone + Medium payloads.

Subcommands:
  status          List posts in a date range and whether dev.to already has them (by canonical URL / title).
  init-overrides  Write a per-post overrides skeleton (short description, tags, series, DZone type, order).
  build           Convert posts listed in an overrides file into payload JSON + upload-safe JPEG covers
                  (--targets devto,dzone,medium picks the platforms).

The build output goes to <repo>/.playwright-mcp/crosspost/ by default, because the Playwright MCP server may only
read files inside the repo, and page.route() serves these files to the dev.to / DZone / Medium pages from there.
"""
import argparse
import datetime
import glob
import html
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.request

DEVTO_USER = 'xavidop'
DZONE_TLDR_MIN, DZONE_TLDR_MAX = 120, 175  # DZone rejects a TL;DR outside this range.
JPEG_MAX_BYTES = 350_000                   # DZone's uploader returns HTTP 500 on larger covers despite its "1MB" label.

# DZone code-block language name + CodeMirror MIME. go/bash/json/yaml/text/Dockerfile/PowerShell were read from
# DZone's language picker; the rest come from CodeMirror's mode list, which is what DZone's picker is built on.
DZ_LANG = {
    'go': ('Go', 'text/x-go'), 'golang': ('Go', 'text/x-go'),
    'bash': ('Shell', 'text/x-sh'), 'sh': ('Shell', 'text/x-sh'), 'shell': ('Shell', 'text/x-sh'),
    'zsh': ('Shell', 'text/x-sh'), 'console': ('Shell', 'text/x-sh'),
    'json': ('JSON', 'application/json'), 'yaml': ('YAML', 'text/x-yaml'), 'yml': ('YAML', 'text/x-yaml'),
    'dockerfile': ('Dockerfile', 'text/x-dockerfile'), 'powershell': ('PowerShell', 'application/x-powershell'),
    'javascript': ('JavaScript', 'text/javascript'), 'js': ('JavaScript', 'text/javascript'),
    'typescript': ('TypeScript', 'application/typescript'), 'ts': ('TypeScript', 'application/typescript'),
    'python': ('Python', 'text/x-python'), 'py': ('Python', 'text/x-python'),
    'java': ('Java', 'text/x-java'), 'kotlin': ('Kotlin', 'text/x-kotlin'), 'csharp': ('C#', 'text/x-csharp'),
    'rust': ('Rust', 'text/x-rustsrc'), 'sql': ('SQL', 'text/x-sql'), 'xml': ('XML', 'application/xml'),
    'html': ('HTML', 'text/html'), 'toml': ('TOML', 'text/x-toml'), 'diff': ('Diff', 'text/x-diff'),
    'protobuf': ('ProtoBuf', 'text/x-protobuf'), 'proto': ('ProtoBuf', 'text/x-protobuf'),
    'swift': ('Swift', 'text/x-swift'),
    'text': ('Plain Text', 'text/plain'), 'txt': ('Plain Text', 'text/plain'), 'plaintext': ('Plain Text', 'text/plain'),
    '': ('Plain Text', 'text/plain'),
}

# Medium code blocks: fence language -> the highlight.js name Medium stores in data-code-block-lang. None means a
# plain block (no highlighting), which is what command output and unlabelled fences should get: Medium's
# auto-detection guesses wrong often (it read a YAML block as a Makefile).
MEDIUM_LANG = {
    'go': 'go', 'golang': 'go', 'bash': 'bash', 'sh': 'bash', 'shell': 'bash', 'zsh': 'bash', 'console': 'bash',
    'json': 'json', 'yaml': 'yaml', 'yml': 'yaml', 'dockerfile': 'dockerfile', 'javascript': 'javascript',
    'js': 'javascript', 'jsx': 'javascript', 'typescript': 'typescript', 'ts': 'typescript', 'tsx': 'typescript',
    'python': 'python', 'py': 'python', 'java': 'java', 'kotlin': 'kotlin', 'csharp': 'csharp', 'xml': 'xml',
    'html': 'xml', 'sql': 'sql', 'toml': 'ini', 'ini': 'ini', 'markdown': 'markdown', 'md': 'markdown',
    'makefile': 'makefile', 'diff': 'diff', 'graphql': 'graphql', 'protobuf': 'protobuf', 'proto': 'protobuf',
    'rust': 'rust', 'ruby': 'ruby', 'php': 'php', 'css': 'css', 'powershell': 'powershell', 'swift': 'swift',
    'text': None, 'txt': None, 'plaintext': None, 'mermaid': None, '': None,
}
# Medium topics are free text (up to 5 per story). dev.to-style tag -> the topic name people follow on Medium.
MEDIUM_TOPICS = {
    'go': 'Golang', 'ai': 'AI', 'llm': 'LLM', 'genkit': 'Genkit', 'kubernetes': 'Kubernetes', 'devops': 'DevOps',
    'opensource': 'Open Source', 'googlecloud': 'Google Cloud Platform', 'aws': 'AWS', 'azure': 'Azure',
    'security': 'Security', 'tutorial': 'Programming', 'cicd': 'Ci Cd Pipeline', 'testing': 'Testing',
    'database': 'Database', 'mcp': 'Mcp Server', 'langchain': 'Langchain', 'typescript': 'Typescript',
    'javascript': 'JavaScript', 'java': 'Java', 'python': 'Python', 'node': 'Nodejs', 'serverless': 'Serverless',
    'agents': 'AI Agent', 'a2a': 'AI Agent', 'gemini': 'Gemini', 'voiceai': 'Voice Assistant',
    'livekit': 'Livekit', 'temporal': 'Temporal', 'webdev': 'Web Development', 'cli': 'Cli',
    'openai': 'OpenAI', 'ollama': 'Ollama', 'firebase': 'Firebase', 'github': 'Github', 'nlu': 'NLU',
    'conversationalai': 'Conversational AI', 'debugging': 'Debugging', 'monorepo': 'Monorepo',
}
MEDIUM_MAX_TOPICS = 5
MEDIUM_SUBTITLE_MAX = 140
TARGETS = ('devto', 'dzone', 'medium')

TAG_ALIASES = {'golang': 'go', 'gcp': 'googlecloud', 'k8s': 'kubernetes', 'ci-cd': 'cicd', 'genai': 'ai',
               'generative-ai': 'ai', 'llms': 'llm', 'typescript': 'typescript', 'nodejs': 'node'}
DZONE_TYPES = {'tutorial', 'analysis', 'opinion', 'news', 'review'}


def fail(msg):
    sys.exit(f'error: {msg}')


def repo_root():
    try:
        root = subprocess.run(['git', 'rev-parse', '--show-toplevel'], capture_output=True, text=True, check=True).stdout.strip()
        if os.path.exists(os.path.join(root, '_config.yml')):
            return root
    except (subprocess.CalledProcessError, FileNotFoundError):
        pass
    # <repo>/.claude/skills/crosspost-devto-dzone/scripts/crosspost.py
    return os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..', '..', '..'))


def site_url(root):
    m = re.search(r'^url:\s*(\S+)', open(os.path.join(root, '_config.yml')).read(), re.M)
    return (m.group(1) if m else 'https://xavidop.me').rstrip('/')


def split_post(path):
    raw = open(path).read()
    if not raw.startswith('---\n'):
        fail(f'{path}: no frontmatter')
    fm, body = raw[4:].split('\n---\n', 1)
    return fm, body


def fm_field(fm, key):
    m = re.search(rf'^{key}:\s*(.*)$', fm, re.M)
    return m.group(1).strip() if m else None


def fm_list(fm, key):
    inline = fm_field(fm, key)
    if inline and inline.startswith('['):
        return [x.strip().strip('"\'') for x in inline.strip('[]').split(',') if x.strip()]
    m = re.search(rf'^{key}:\s*\n((?:\s+- .*\n?)+)', fm + '\n', re.M)
    return [x.strip().strip('"\'') for x in re.findall(r'^\s+- (.*)$', m.group(1), re.M)] if m else []


def fm_description(fm):
    m = re.search(r'^description:\s*[>|]-?\s*\n((?:[ \t]+.*\n?)+)', fm + '\n', re.M)
    text = ' '.join(l.strip() for l in m.group(1).splitlines()) if m else (fm_field(fm, 'description') or '').strip('"\'')
    return strip_lang_suffix(text)


def url_categories(path, fm):
    """Categories as Jekyll puts them in the permalink (/:categories/:year-:month-:day-:title/): the folder that
    holds _posts first, then the front matter categories that are not that folder. genkit/_posts/x.md with
    categories [gcp, genkit] lives at /genkit/gcp/x/, not /gcp/genkit/x/."""
    folder = os.path.basename(os.path.dirname(os.path.dirname(os.path.abspath(path))))
    return [folder] + [c for c in fm_list(fm, 'categories') if c != folder]


def strip_lang_suffix(s):
    return re.sub(r'\s*\((English|Spanish|Español)\)\s*$', '', s.strip())


class Post:
    def __init__(self, root, path):
        self.path = path
        self.name = os.path.basename(path)[:-3]
        self.date = self.name[:10]
        self.fm, self.body = split_post(path)
        title = fm_field(self.fm, 'title') or ''
        self.title = strip_lang_suffix(title.strip('"\'').replace('\\"', '"'))
        self.description = fm_description(self.fm)
        self.categories = fm_list(self.fm, 'categories')
        self.tags = fm_list(self.fm, 'tags')
        self.lang = fm_field(self.fm, 'lang') or 'en'
        self.image = fm_field(self.fm, 'image')
        site = site_url(root)
        self.canonical = f"{site}/{'/'.join(url_categories(path, self.fm))}/{self.name}/"
        self.cover_url = site + self.image if self.image else None
        self.cover_path = os.path.join(root, self.image.lstrip('/')) if self.image else None


def all_posts(root):
    paths = [p for p in glob.glob(os.path.join(root, '*', '_posts', '*.md')) if '/_site/' not in p]
    return sorted((Post(root, p) for p in paths), key=lambda p: p.name)


def select(posts, since=None, until=None, names=None):
    out = posts
    if names:
        wanted = {os.path.basename(n)[:-3] if n.endswith('.md') else os.path.basename(n) for n in names}
        out = [p for p in out if p.name in wanted]
        missing = wanted - {p.name for p in out}
        if missing:
            fail(f'unknown posts: {sorted(missing)}')
    if since:
        out = [p for p in out if p.date >= since]
    if until:
        out = [p for p in out if p.date <= until]
    return out


# ---------------------------------------------------------------- status

def devto_articles():
    """Public, published articles only. dev.to's edge caches each list URL for up to an hour (a cache-buster
    param is ignored, but per_page is part of the key), so vary the page size per run to get a fresh list.
    The logged-in /api/articles/me/all check in the browser stays authoritative and also sees drafts."""
    size = 70 + int(time.time()) % 30
    arts, page = [], 1
    while True:
        req = urllib.request.Request(f'https://dev.to/api/articles?username={DEVTO_USER}&per_page={size}&page={page}',
                                     headers={'User-Agent': 'crosspost-skill'})
        with urllib.request.urlopen(req, timeout=30) as r:
            batch = json.load(r)
        arts += batch
        if len(batch) < size:
            return arts
        page += 1


def norm_title(s):
    return re.sub(r'[^a-z0-9]+', ' ', s.lower()).strip()


def cmd_status(args):
    root = repo_root()
    posts = select(all_posts(root), args.since, args.until, args.posts)
    arts = devto_articles()
    by_canon = {(a.get('canonical_url') or '').rstrip('/'): a for a in arts}
    by_title = {norm_title(a['title']): a for a in arts}
    rows = []
    for p in posts:
        a = by_canon.get(p.canonical.rstrip('/')) or by_title.get(norm_title(p.title))
        rows.append({'name': p.name, 'title': p.title, 'lang': p.lang, 'canonical': p.canonical,
                     'devto': a['url'] if a else None})
    if args.json:
        print(json.dumps(rows, indent=1))
        return
    print(f'{len(rows)} post(s); dev.to public articles checked: {len(arts)} (drafts are not visible here)')
    for r in rows:
        flag = 'on dev.to ' if r['devto'] else 'NOT on dev.to'
        lang = '' if r['lang'] == 'en' else f' [lang={r["lang"]}]'
        print(f"{flag:13} {r['name']}{lang}\n{'':13}   {r['title']}" + (f"\n{'':13}   {r['devto']}" if r['devto'] else ''))
    print('\nDZone and Medium cannot be checked from here (Cloudflare blocks scripts); check them in the browser.')


# ---------------------------------------------------------------- init-overrides

def suggest_tags(p):
    tags = []
    for t in p.categories + p.tags:
        t = TAG_ALIASES.get(t.lower(), t.lower())
        t = re.sub(r'[^a-z0-9]', '', t)
        if t and t not in tags:
            tags.append(t)
    return tags[:4]


def cmd_init_overrides(args):
    root = repo_root()
    posts = select(all_posts(root), args.since, args.until, args.posts)
    if not posts:
        fail('no posts selected')
    if os.path.exists(args.out) and not args.force:
        fail(f'{args.out} exists (use --force to overwrite)')
    skeleton = {}
    for i, p in enumerate(posts):
        fits = DZONE_TLDR_MIN <= len(p.description) <= DZONE_TLDR_MAX and '—' not in p.description
        comparison = re.search(r'\bvs\.?\b|comparison|compared', p.title + ' ' + ' '.join(p.tags), re.I)
        skeleton[p.name] = {
            'order': i + 1,
            'short_description': p.description if fits else '',
            '_full_description': p.description,
            'tags': suggest_tags(p),
            'series': None,
            'dzone_type': 'analysis' if comparison else 'tutorial',
            'medium_tags': medium_topics({'tags': suggest_tags(p)}),
        }
    json.dump(skeleton, open(args.out, 'w'), indent=2, ensure_ascii=False)
    todo = [n for n, v in skeleton.items() if not v['short_description']]
    print(f'wrote {args.out} for {len(skeleton)} post(s)')
    if todo:
        print(f'short_description needed ({DZONE_TLDR_MIN}-{DZONE_TLDR_MAX} chars, no em dashes) for:')
        for n in todo:
            print(f'  {n} (full description is {len(skeleton[n]["_full_description"])} chars)')


# ---------------------------------------------------------------- build

def resolve_post_url(root, site, target):
    d, name = target.split('/', 1)
    path = os.path.join(root, d, '_posts', name + '.md')
    if not os.path.exists(path):
        fail(f'post_url target not found: {target}')
    fm, _ = split_post(path)
    return f"{site}/{'/'.join(url_categories(path, fm))}/{name}/"


FENCED_BLOCK = re.compile(r'(^([ \t]*)(```|~~~).*?^\2\3[ \t]*$)', re.S | re.M)


def map_prose(md, fn):
    """Apply fn to everything outside fenced code blocks, leaving code untouched."""
    parts, last = [], 0
    for m in FENCED_BLOCK.finditer(md):
        parts += [fn(md[last:m.start()]), m.group(1)]
        last = m.end()
    return ''.join(parts + [fn(md[last:])])


def clean_body(root, site, p):
    body = re.sub(r'^\{:\.no_toc\}\n1\. this unordered seed list.*\n\{:toc\}\n', '', p.body, flags=re.M)
    body = re.sub(r'\{%\s*post_url\s+(\S+)\s*%\}', lambda m: resolve_post_url(root, site, m.group(1)), body)
    # Jekyll-only guards around code that holds {{ }} (YAML templates, Go templates). The platforms do not need
    # them: dev.to escapes Liquid inside code itself, DZone has no Liquid.
    body = map_prose(body, lambda t: re.sub(r'^\{%-?\s*(?:end)?raw\s*-?%\}[ \t]*\n', '', t, flags=re.M))
    # The same guards inline, in prose or inside a code block: {% raw %}{{ x }}{% endraw %}. Jekyll removes them
    # everywhere, so the copies must not show them.
    body = re.sub(r'\{%-?\s*raw\s*-?%\}(.*?)\{%-?\s*endraw\s*-?%\}', r'\1', body, flags=re.S)

    # The blog draws ```mermaid blocks as diagrams; dev.to and DZone show them as code. The n-th mermaid block of a
    # post becomes the image assets/img/blog/mermaid/<post-name>-<n>.png (a screenshot of the diagram on the blog,
    # light theme) when that file exists, and stays a code block otherwise.
    seen = [0]

    def mermaid_image(m):
        if not re.match(r'[ \t]*(?:```|~~~)mermaid\b', m.group(1)):
            return m.group(1)
        seen[0] += 1
        rel = f'assets/img/blog/mermaid/{p.name}-{seen[0]}.png'
        if not os.path.exists(os.path.join(root, rel)):
            print(f'warning: {p.name}: mermaid block {seen[0]} has no image at {rel}; it stays a code block', file=sys.stderr)
            return m.group(1)
        return f'![Diagram of the flow described above]({site}/{rel})'
    body = FENCED_BLOCK.sub(mermaid_image, body)

    def absolutize(text):
        text = re.sub(r'\]\((/[^)\s]*)\)', lambda m: f']({site}{m.group(1)})', text)                 # md links/images
        return re.sub(r'(src|href)="(/[^"]*)"', lambda m: f'{m.group(1)}="{site}{m.group(2)}"', text)  # raw HTML
    body = map_prose(body, absolutize)
    # Hydejack figure: an image line, a caption line, then {:.figure}. The caption becomes an italic line.
    body = map_prose(body, lambda t: re.sub(r'^(!\[[^\n]*\)(?:\{:[^}\n]*\})?)\n([^\n{][^\n]*)\n\{:\.figure\}[ \t]*$',
                                            r'\1\n\n*\2*', t, flags=re.M))
    body = map_prose(body, lambda t: re.sub(r'\)\{:\.lead[^}]*\}', ')', t))  # Hydejack full-width image attrs
    outside_code = FENCED_BLOCK.sub('', body)
    if re.search(r'\{:[^}]*\}', outside_code):
        fail(f'{p.name}: leftover kramdown attribute ({re.search(r"{:[^}]*}", outside_code).group(0)}); handle it first')
    if '{%' in outside_code:
        fail(f'{p.name}: Liquid tag outside code blocks ({re.search(r"{%.{0,40}", outside_code).group(0)}); resolve it first')
    return body.lstrip('\n')


def tilde_fence_nested_backticks(md):
    """dev.to pairs ``` before its Liquid pass, so a code block containing ``` (e.g. a Go "```json" literal) gets
    split and the article fails with "Unknown tag 'endraw'". Re-fence those blocks with ~~~ (renders the same)."""
    def refence(m):
        return m.group(0) if '```' not in m.group(3) else f'{m.group(1)}~~~{m.group(2)}\n{m.group(3)}\n{m.group(1)}~~~'
    return re.sub(r'^([ \t]*)```(\S*)\n(.*?)\n\1```[ \t]*$', refence, md, flags=re.S | re.M)


def to_dzone_html(md, name, warnings):
    out = subprocess.run(['pandoc', '-f', 'gfm-gfm_auto_identifiers', '-t', 'html', '--wrap=none',
                          '--syntax-highlighting=none'], input=md, capture_output=True, text=True, check=True).stdout

    def code(m):
        lang = (m.group(1) or '').lower()
        if lang not in DZ_LANG:
            warnings.append(f'{name}: code language "{lang}" not mapped, using Plain Text')
        label, mime = DZ_LANG.get(lang, DZ_LANG[''])
        text = html.unescape(m.group(2))
        esc = html.escape(text, quote=True)
        return (f'<div class="codeMirror-wrapper" contenteditable="false"><div contenteditable="false">'
                f'<div class="codeHeader"><div class="nameLanguage">{label}</div>'
                f'<i class="icon-cancel-circled-1 cm-remove">&nbsp;</i></div>'
                f'<div class="codeMirror-code--wrapper" data-code="{esc}" data-lang="{mime}">'
                f'<pre><code lang="{mime}">{esc}</code></pre></div></div></div>')

    out, n = re.subn(r'<pre(?: class="([\w+#-]+)")?><code>(.*?)</code></pre>', code, out, flags=re.S)
    if '<pre' in out.replace('<pre><code lang=', ''):
        fail(f'{name}: pandoc produced a <pre> block the DZone converter did not recognise')
    return out, n


MEDIUM_TAGS_OK = {'p', 'h3', 'h4', 'strong', 'em', 'a', 'code', 'pre', 'ul', 'ol', 'li', 'blockquote', 'img', 'br',
                  'hr', 'del', 'table', 'thead', 'tbody', 'tr', 'th', 'td', 'colgroup', 'col', 'figure', 'figcaption'}


def medium_topics(o):
    """Topics for Medium: the override's medium_tags when given, else the dev.to tags mapped to Medium names."""
    if o.get('medium_tags'):
        return list(o['medium_tags'])
    out = []
    for t in o.get('tags') or []:
        name = MEDIUM_TOPICS.get(t, t.capitalize())
        if name not in out:
            out.append(name)
    return out[:MEDIUM_MAX_TOPICS]


def medium_subtitle(o, p):
    """Subtitle line under the story title (at most 140 characters, Medium's limit for a preview subtitle). Uses
    the override's medium_subtitle, else as many whole sentences of the short description (or the post
    description) as fit."""
    if o.get('medium_subtitle'):
        return o['medium_subtitle']
    text = (o.get('short_description') or p.description or '').strip()
    if len(text) <= MEDIUM_SUBTITLE_MAX:
        return text
    best = ''
    for m in re.finditer(r'[.!?](?=\s|$)', text):
        if m.end() > MEDIUM_SUBTITLE_MAX:
            break
        best = text[:m.end()]
    return best


def medium_lists(out):
    """Medium lists are one level deep and an item holds one line of inline text. A pasted <li> with a code block,
    an image or a second paragraph in it comes out as empty items and empty code blocks. So every list is
    flattened: a plain list stays a list (nested items join their parent's level); a list with blocks in it, or
    a numbered list with bullets nested in it, is broken up, with numbered items written as "1. ..." paragraphs
    (a list that restarts after a block would count from 1 again) and bullet runs kept as short lists."""
    tokens = re.split(r'(</?(?:ul|ol|li)(?:\s[^>]*)?>)', out)

    def parse_list(i):
        """tokens[i] opens a list. Returns ((kind, start, items), index after the closing tag); an item is a
        list of strings and nested lists."""
        kind = tokens[i][1:3]
        start = int((re.search(r'start="(\d+)"', tokens[i]) or [0, 1])[1])
        items, i = [], i + 1
        while not tokens[i].startswith('</' + kind):
            if tokens[i].startswith('<li'):
                item, i = [], i + 1
                while not tokens[i].startswith('</li'):
                    if re.match(r'<[uo]l[\s>]', tokens[i]):
                        sub, i = parse_list(i)
                        item.append(sub)
                    else:
                        item.append(tokens[i])
                        i += 1
                items.append(item)
            i += 1
        return (kind, start, items), i + 1

    def flatten(lst, parts):
        kind, start, items = lst
        for n, item in enumerate(items, start):
            lead = True
            for child in item:
                if isinstance(child, tuple):
                    flatten(child, parts)
                    continue
                for c in re.split(r'(<!--xp-code-\d+-->|<p>.*?</p>)', child, flags=re.S):
                    c = c.strip()
                    if not c:
                        continue
                    if c.startswith('<!--xp-code') or '<img' in c or not lead:
                        parts.append(('block', c if c.startswith('<') else f'<p>{c}</p>', n))
                    else:
                        parts.append((kind, re.sub(r'^<p>|</p>$', '', c), n))
                        lead = False

    def render(lst):
        parts = []
        flatten(lst, parts)
        kinds = {k for k, _, _ in parts}
        if len(kinds) == 1 and 'block' not in kinds:
            start = f' start="{lst[1]}"' if lst[0] == 'ol' and lst[1] != 1 else ''
            return f'<{lst[0]}{start}>' + ''.join(f'<li>{t}</li>' for _, t, _ in parts) + f'</{lst[0]}>'
        res, in_ul = [], False
        for k, t, n in parts:
            if k == 'ul':
                res.append(('' if in_ul else '<ul>') + f'<li>{t}</li>')
                in_ul = True
                continue
            if in_ul:
                res.append('</ul>')
                in_ul = False
            res.append(f'<p>{n}. {t}</p>' if k == 'ol' else t)
        return '\n'.join(res + (['</ul>'] if in_ul else []))

    res, i = [], 0
    while i < len(tokens):
        if re.match(r'<[uo]l[\s>]', tokens[i]):
            lst, i = parse_list(i)
            res.append(render(lst))
        else:
            res.append(tokens[i])
            i += 1
    return ''.join(res)


def to_medium_html(md, p, warnings, subtitle):
    """HTML that survives a paste into Medium's editor (references/medium.md). What the editor does to a paste:
    h1 becomes the story title; h2 and h3 both become the large heading and h4 the small one (there are only two
    levels); a <pre> is split into several blocks at every empty line; data-code-block-lang sets the highlighter;
    <table> is flattened to one line of text; nested lists are flattened; <figcaption> is dropped; an <img> is
    fetched by Medium's servers, so its src must be a public URL (a data: URI only survives when tiny).
    So: headings shift one level down (h4+ become bold lines), empty code lines get a single space, a code block
    loses the indentation all its lines share (Medium trims the whitespace that opens a block), list items
    keep inline text only (medium_lists), and tables stay as <table data-xp-table="n"> for the paste snippet,
    which renders each one to a PNG, uploads it to Medium and swaps in the image."""
    out = subprocess.run(['pandoc', '-f', 'gfm-gfm_auto_identifiers', '-t', 'html', '--wrap=none',
                          '--syntax-highlighting=none'], input=md, capture_output=True, text=True, check=True).stdout
    blocks = []

    def code(m):
        lang = (m.group(1) or '').lower()
        if lang not in MEDIUM_LANG:
            warnings.append(f'{p.name}: code language "{lang}" not mapped for Medium, using a plain block')
        hl = MEDIUM_LANG.get(lang)
        lines = html.unescape(m.group(2)).rstrip('\n').split('\n')
        # Medium trims the whitespace that opens a block, which would shift the first line of an indented
        # fragment (a YAML list item shown out of its file) against the rest. Remove the indentation the whole
        # block shares instead, so the lines keep their relative positions.
        indent = min((len(line) - len(line.lstrip(' \t')) for line in lines if line.strip()), default=0)
        lines = [line[indent:] if line.strip() else ' ' for line in lines]
        if lines[0][:1] in (' ', '\t'):
            warnings.append(f'{p.name}: a code block opens with a line indented deeper than the rest; Medium '
                            f'will drop that indentation')
        text = '\n'.join(lines)
        attrs = f'data-code-block-mode="2" spellcheck="false" data-code-block-lang="{hl}"' if hl else \
            'data-code-block-mode="0" spellcheck="false"'
        blocks.append(f'<pre {attrs}>{html.escape(text, quote=False)}</pre>')
        return f'<!--xp-code-{len(blocks) - 1}-->'

    out, ncode = re.subn(r'<pre(?: class="([\w+#-]+)")?><code>(.*?)</code></pre>', code, out, flags=re.S)
    if '<pre' in out:
        fail(f'{p.name}: pandoc produced a <pre> block the Medium converter did not recognise')
    out = re.sub(r'<(/?)h[56]>', r'<\1h4>', out)
    out = re.sub(r'<h4>(.*?)</h4>', r'<p><strong>\1</strong></p>', out, flags=re.S)
    out = re.sub(r'<(/?)h3>', r'<\1h4>', out)
    out = re.sub(r'<(/?)h[12]>', r'<\1h3>', out)
    # A <p> inside a pasted blockquote leaves an empty quote behind it, so each paragraph of a quote becomes its
    # own <blockquote> (Medium draws consecutive quotes as one).
    out = re.sub(r'<blockquote>\s*(.*?)\s*</blockquote>',
                 lambda m: ''.join(f'<blockquote>{q.strip()}</blockquote>' for q in
                                   re.split(r'</p>\s*<p>', re.sub(r'^<p>|</p>$', '', m.group(1).strip()))),
                 out, flags=re.S)
    out = medium_lists(out)
    ntables = [0]

    def table(m):
        ntables[0] += 1
        return f'<table data-xp-table="{ntables[0]}">'
    out = re.sub(r'<table[^>]*>', table, out)
    odd = sorted({t.lower() for t in re.findall(r'<([a-zA-Z][a-zA-Z0-9]*)[\s>/]', out)} - MEDIUM_TAGS_OK)
    if odd:
        warnings.append(f'{p.name}: HTML tags Medium may drop: {odd}')
    out = re.sub(r'<!--xp-code-(\d+)-->', lambda m: blocks[int(m.group(1))], out)
    cover = f'<p><img src="{html.escape(p.cover_url)}" alt="{html.escape(p.title)}"></p>\n' if p.cover_url else ''
    # An <h4> right after the title becomes the story's subtitle, the line Medium shows on cards, in feeds and
    # in link previews. Without it Medium uses the first text it finds, which is the "Introduction" heading; the
    # subtitle box on the publish page (stageUpdatePostMetadata) does not change that.
    sub = f'<h4>{html.escape(subtitle, quote=False)}</h4>\n' if subtitle else ''
    return f'<h1>{html.escape(p.title, quote=False)}</h1>\n{sub}{cover}{out}', ncode, ntables[0]


def jpeg_cover(src, dst):
    """DZone-safe cover: JPEG under JPEG_MAX_BYTES (macOS sips)."""
    if not shutil.which('sips'):
        return None
    for q in (88, 80, 72, 65, 58, 50, 42):
        subprocess.run(['sips', '-s', 'format', 'jpeg', '-s', 'formatOptions', str(q), src, '--out', dst],
                       capture_output=True, check=True)
        if os.path.getsize(dst) < JPEG_MAX_BYTES:
            return dst
    return None


def validate_override(name, o, targets, p):
    errs = []
    if 'devto' in targets or 'dzone' in targets:
        sd = o.get('short_description') or ''
        if not DZONE_TLDR_MIN <= len(sd) <= DZONE_TLDR_MAX:
            errs.append(f'short_description is {len(sd)} chars, needs {DZONE_TLDR_MIN}-{DZONE_TLDR_MAX}')
        if '—' in sd:
            errs.append('short_description contains an em dash')
    tags = o.get('tags') or []
    if not 1 <= len(tags) <= 4 or any(not re.fullmatch(r'[a-z0-9]+', t) for t in tags):
        errs.append(f'tags must be 1-4 lowercase alphanumeric words, got {tags}')
    if 'dzone' in targets and o.get('dzone_type') not in DZONE_TYPES:
        errs.append(f'dzone_type must be one of {sorted(DZONE_TYPES)}')
    if 'medium' in targets:
        topics = medium_topics(o)
        if not 1 <= len(topics) <= MEDIUM_MAX_TOPICS or any(len(t) > 25 for t in topics):
            errs.append(f'medium_tags must be 1-{MEDIUM_MAX_TOPICS} topics of at most 25 characters, got {topics}')
        sub = medium_subtitle(o, p)
        if not 20 <= len(sub) <= MEDIUM_SUBTITLE_MAX or '—' in sub:
            errs.append(f'medium_subtitle needed: 20-{MEDIUM_SUBTITLE_MAX} chars, no em dashes (no whole sentence of '
                        f'the description fits; got {len(sub)} chars)')
    return [f'{name}: {e}' for e in errs]


def cmd_build(args):
    if not shutil.which('pandoc'):
        fail('pandoc is required (brew install pandoc)')
    targets = [t.strip() for t in args.targets.split(',') if t.strip()]
    if not targets or set(targets) - set(TARGETS):
        fail(f'--targets takes a comma-separated list out of {", ".join(TARGETS)}')
    root = repo_root()
    site = site_url(root)
    overrides = json.load(open(args.overrides))
    posts = {p.name: p for p in select(all_posts(root), names=list(overrides))}
    errs = [e for n, o in overrides.items() for e in validate_override(n, o, targets, posts[n])]
    if errs:
        fail('fix the overrides file:\n  ' + '\n  '.join(errs))
    out_dir = args.out or os.path.join(root, '.playwright-mcp', 'crosspost')
    os.makedirs(os.path.join(out_dir, 'img'), exist_ok=True)
    warnings, manifest = [], []
    ordered = sorted(overrides.items(), key=lambda kv: (kv[1].get('order', 999), kv[0]))
    for name, o in ordered:
        p = posts[name]
        md = clean_body(root, site, p)
        n_fences = len(re.findall(r'^\s*```', md, re.M)) // 2
        payload = {
            'name': name, 'title': p.title, 'description': p.description, 'date': p.date,
            'short_description': o.get('short_description'), 'canonical': p.canonical, 'cover_url': p.cover_url,
            'cover_jpg': None, 'tags': o['tags'], 'series': o.get('series'), 'dzone_type': o.get('dzone_type'),
            'code_blocks': n_fences, 'tables': 0,
        }
        if 'devto' in targets:
            payload['devto_md'] = tilde_fence_nested_backticks(md)
        if 'dzone' in targets:
            payload['dzone_html'], ncode = to_dzone_html(md, name, warnings)
            if ncode != n_fences:
                fail(f'{name}: converted {ncode} code blocks but found {n_fences} fences')
            if p.cover_path and os.path.exists(p.cover_path) and jpeg_cover(p.cover_path, os.path.join(out_dir, 'img', name + '.jpg')):
                payload['cover_jpg'] = name + '.jpg'
            elif p.cover_path and os.path.exists(p.cover_path):
                warnings.append(f'{name}: could not make a JPEG cover under {JPEG_MAX_BYTES} bytes')
        if 'medium' in targets:
            payload['medium_subtitle'] = medium_subtitle(o, p)
            payload['medium_html'], ncode, payload['tables'] = to_medium_html(md, p, warnings, payload['medium_subtitle'])
            payload['medium_tags'] = medium_topics(o)
            if ncode != n_fences:
                fail(f'{name}: converted {ncode} code blocks for Medium but found {n_fences} fences')
        if not (p.cover_path and os.path.exists(p.cover_path)):
            warnings.append(f'{name}: no cover image in frontmatter or file missing ({p.image})')
        if p.lang != 'en':
            warnings.append(f'{name}: lang is {p.lang}')
        json.dump(payload, open(os.path.join(out_dir, name + '.json'), 'w'))
        manifest.append({k: payload.get(k) for k in ('name', 'title', 'date', 'canonical', 'series', 'dzone_type',
                                                     'code_blocks', 'tables', 'cover_jpg', 'medium_tags')})
    json.dump({'generated': datetime.datetime.now().isoformat(timespec='seconds'), 'site': site, 'targets': targets,
               'posts': manifest}, open(os.path.join(out_dir, 'manifest.json'), 'w'), indent=1)
    print(f'built {len(manifest)} payload(s) for {", ".join(targets)} in {out_dir} (publish order below)')
    for i, m in enumerate(manifest, 1):
        cover = f" cover={'ok' if m['cover_jpg'] else 'MISSING'}" if 'dzone' in targets else ''
        print(f"{i:2}. {m['name']}  code={m['code_blocks']} tables={m['tables']}{cover}"
              f"{'  series=' + m['series'] if m['series'] else ''}"
              f"{'  topics=' + '/'.join(m['medium_tags']) if m['medium_tags'] else ''}")
    for w in warnings:
        print('warning:', w)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest='cmd', required=True)
    for name in ('status', 'init-overrides'):
        s = sub.add_parser(name)
        s.add_argument('posts', nargs='*', help='post names or paths (default: all in range)')
        s.add_argument('--since', help='YYYY-MM-DD, inclusive')
        s.add_argument('--until', help='YYYY-MM-DD, inclusive')
        if name == 'status':
            s.add_argument('--json', action='store_true')
        else:
            s.add_argument('--out', required=True, help='overrides JSON to write (keep it outside the repo)')
            s.add_argument('--force', action='store_true')
    b = sub.add_parser('build')
    b.add_argument('--overrides', required=True)
    b.add_argument('--out', help='output dir (default: <repo>/.playwright-mcp/crosspost)')
    b.add_argument('--targets', default=','.join(TARGETS),
                   help='comma-separated platforms to build for (default: %(default)s); a Medium-only build needs '
                        'no short_description or dzone_type')
    args = ap.parse_args()
    {'status': cmd_status, 'init-overrides': cmd_init_overrides, 'build': cmd_build}[args.cmd](args)


if __name__ == '__main__':
    main()
