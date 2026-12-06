"""Publish the motions on their own GitHub Pages sites (Raven, 2026-12-05: "Split motions", "Let's try splitting this
into multiple repos as a test for other new gen apps like Rise and the World armor viewer").

WHY: a published Pages site may be no larger than 1 GB (docs.github.com, "GitHub Pages limits"); one repo publishes one
site, and Git LFS files, release downloads (no CORS) and other branches cannot be served to the page. The motions are
4.4 GB, so they are packed BY MONSTER into repos <PREFIX>1, <PREFIX>2 ..., each its own Pages site under BUDGET, and
the main site keeps the page, models and textures. Pages answers any origin (Access-Control-Allow-Origin: *), so the
page fetches a motion from its site by URL; docs/motion-sites.json (written here, served by the main site) says which
site holds which monster, and index.html rewrites each list's file to that site when it is not served locally.

FOR ANOTHER APP: change the settings block (OWNER, MAIN, PREFIX, SRC_SUB, STAGE, BUDGET, README text). The unit that is
kept together is one folder under SRC_SUB (here a monster's motion lists).

Assignments are STABLE: a key keeps its site across runs (motion-sites.json is read back), so a rebuild only touches the
sites whose files changed. New keys go to the first site with room, else a new site; removed keys are dropped.

usage (from the viewer folder):
  python scripts/publish_split.py plan     assign keys to sites, write docs/motion-sites.json, print the sizes
  python scripts/publish_split.py stage    plan, then build each site's repo under STAGE (hard links) and commit
  python scripts/publish_split.py push     stage, then create missing GitHub repos (public), turn Pages on (GitHub
                                           Actions), and push. Needs `gh` logged in.
"""
import json
import os
import shutil
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
DOCS = os.path.join(REPO, 'docs')

# ---- settings -------------------------------------------------------------------------------------------------------
OWNER = 'ArmoredRaven17'
MAIN = 'mhw-monster-viewer'                        # the main site (page, models, textures)
PREFIX = 'mhw-monster-viewer-motions-'             # site n is OWNER/PREFIX<n>
SRC_SUB = 'poses/monsters'                         # under docs/: one folder per key, kept together
STAGE = os.path.join(os.path.dirname(REPO), 'MHW-Motion-Sites')   # where the site repos are built
BUDGET = 900 * 1000 * 1000                         # bytes per site, under the 1 GB cap with room to grow
BRANCH = 'master'
GIT_IDENTITY_FROM = r'C:\Coding Repos\mhfu-monster-viewer'        # a repo whose local user.name / user.email to use
TITLE = 'MHW Monster Viewer motions'
GAME_NOTICE = ('Monster Hunter: World, Monster Hunter World: Iceborne and all of their models, textures, animations and '
               'data are © CAPCOM CO., LTD. All rights reserved. This is an unofficial, non-commercial fan project, not '
               'affiliated with, endorsed by, or supported by Capcom. Every asset was extracted from a personally owned '
               'copy of the game (the PC release) and is shown for reference only.')
AI_USE = ("Anthropic's [Claude Code](https://claude.com/claude-code) was used for decoding the game files, extracting "
          'assets, code generation and code assistance. However, this app was manually reviewed, tested, validated '
          'and revised by me.')
# ---------------------------------------------------------------------------------------------------------------------

SITES_JSON = os.path.join(DOCS, 'motion-sites.json')
MAIN_URL = 'https://%s.github.io/%s/' % (OWNER.lower(), MAIN)
BASE_URL = 'https://%s.github.io/%s' % (OWNER.lower(), PREFIX)
WORKFLOW = """# Publishes this repo's files to GitHub Pages (the same workflow as the viewer's own repo).
name: Deploy Pages

on:
  push:
    branches: [%s]
  workflow_dispatch:

permissions:
  contents: read
  pages: write
  id-token: write

concurrency:
  group: pages
  cancel-in-progress: true

jobs:
  deploy:
    runs-on: ubuntu-latest
    environment:
      name: github-pages
      url: ${{ steps.deployment.outputs.page_url }}
    steps:
      - uses: actions/checkout@v4
      - uses: actions/configure-pages@v5
      - uses: actions/upload-pages-artifact@v3
        with:
          path: .
      - id: deployment
        uses: actions/deploy-pages@v4
""" % BRANCH


def sizes():
    src = os.path.join(DOCS, SRC_SUB)
    out = {}
    for k in sorted(os.listdir(src)):
        d = os.path.join(src, k)
        if os.path.isdir(d):
            out[k] = sum(os.path.getsize(os.path.join(d, f)) for f in os.listdir(d))
    return out


def plan():
    sz = sizes()
    old = {}
    if os.path.exists(SITES_JSON):
        old = json.load(open(SITES_JSON, encoding='utf-8')).get('sites', {})
    sites = {int(n): [k for k in keys if k in sz] for n, keys in old.items()}
    placed = {k for keys in sites.values() for k in keys}
    used = {n: sum(sz[k] for k in keys) for n, keys in sites.items()}
    for k in sz:                                      # new keys, in key order
        if k in placed:
            continue
        n = next((n for n in sorted(sites) if used[n] + sz[k] <= BUDGET), None)
        if n is None:
            n = max(sites, default=0) + 1
            sites[n], used[n] = [], 0
        sites[n].append(k)
        used[n] += sz[k]
    for n in sorted(sites):
        sites[n].sort()
        print('site %d: %2d keys, %4.0f MB%s' % (n, len(sites[n]), used[n] / 1e6,
                                                '  OVER BUDGET' if used[n] > BUDGET else ''))
        if used[n] > 1e9:
            sys.exit('site %d is over 1 GB: move keys out by hand in %s' % (n, SITES_JSON))
    doc = {'_about': 'Which motion site holds which monster\'s motions (scripts/publish_split.py). The page fetches '
                     'docs/<file> from base + n + "/" + <file> when it is not served locally.',
           'base': BASE_URL, 'budget': BUDGET,
           'sites': {str(n): sites[n] for n in sorted(sites)}}
    with open(SITES_JSON, 'w', encoding='utf-8') as f:
        json.dump(doc, f, ensure_ascii=False, indent=1)
    print('wrote', SITES_JSON)
    return doc


def git(cwd, *args, check=True):
    return subprocess.run(['git', *args], cwd=cwd, check=check, capture_output=True, text=True).stdout.strip()


def link_tree(src, dst):
    """dst mirrors src: hard links (copies across drives), stale files removed."""
    os.makedirs(dst, exist_ok=True)
    want = set(os.listdir(src))
    for f in os.listdir(dst):
        if f not in want:
            p = os.path.join(dst, f)
            shutil.rmtree(p) if os.path.isdir(p) else os.remove(p)
    for f in want:
        s, d = os.path.join(src, f), os.path.join(dst, f)
        if os.path.exists(d) and os.path.getsize(d) == os.path.getsize(s) and os.path.samefile(s, d):
            continue
        if os.path.exists(d):
            os.remove(d)
        try:
            os.link(s, d)
        except OSError:
            shutil.copyfile(s, d)


def site_readme(n, keys):
    return ('# %s, part %d\n\nMotion files for the [MHW Monster Viewer](%s) (%d monsters: %s). They are served from '
            'here because a GitHub Pages site may hold at most 1 GB; the viewer loads them from this site. Not an app '
            'on its own.\n\nBuilt by `scripts/publish_split.py` in the viewer\'s repo, '
            'https://github.com/%s/%s.\n\n## Game content\n\n%s\n\n## AI Use\n\n%s\n'
            % (TITLE, n, MAIN_URL, len(keys), ', '.join(keys), OWNER, MAIN, GAME_NOTICE, AI_USE))


def stage(doc):
    name = git(GIT_IDENTITY_FROM, 'config', 'user.name')
    email = git(GIT_IDENTITY_FROM, 'config', 'user.email')
    os.makedirs(STAGE, exist_ok=True)
    for n, keys in doc['sites'].items():
        root = os.path.join(STAGE, PREFIX + n)
        os.makedirs(root, exist_ok=True)
        if not os.path.isdir(os.path.join(root, '.git')):
            git(root, 'init', '-b', BRANCH)
        git(root, 'config', 'user.name', name)
        git(root, 'config', 'user.email', email)
        git(root, 'config', 'core.autocrlf', 'false')
        sub = os.path.join(root, *SRC_SUB.split('/'))
        os.makedirs(sub, exist_ok=True)
        for k in os.listdir(sub):                    # keys that moved away or were removed
            if k not in keys:
                shutil.rmtree(os.path.join(sub, k))
        for k in keys:
            link_tree(os.path.join(DOCS, *SRC_SUB.split('/'), k), os.path.join(sub, k))
        files = {
            'README.md': site_readme(int(n), keys),
            '.nojekyll': '',
            '.github/workflows/deploy-pages.yml': WORKFLOW,
            'index.html': ('<!DOCTYPE html><meta charset="utf-8"><title>%s, part %s</title>'
                           '<meta http-equiv="refresh" content="0; url=%s"><p>Motion files for the '
                           '<a href="%s">MHW Monster Viewer</a>.</p>\n' % (TITLE, n, MAIN_URL, MAIN_URL)),
        }
        for rel, text in files.items():
            p = os.path.join(root, *rel.split('/'))
            os.makedirs(os.path.dirname(p), exist_ok=True)
            with open(p, 'w', encoding='utf-8', newline='\n') as f:
                f.write(text)
        git(root, 'add', '-A')
        if git(root, 'status', '--porcelain'):
            git(root, 'commit', '-q', '-m', 'Motions for %d monsters (%s .. %s)\n\nCo-Authored-By: Claude Opus 5.5 '
                '<noreply@anthropic.com>' % (len(keys), keys[0], keys[-1]))
            print('site %s: committed' % n)
        else:
            print('site %s: no change' % n)


def gh(*args, check=True):
    return subprocess.run(['gh', *args], check=check, capture_output=True, text=True)


def push(doc):
    for n in doc['sites']:
        repo = PREFIX + n
        root = os.path.join(STAGE, repo)
        full = '%s/%s' % (OWNER, repo)
        if gh('repo', 'view', full, check=False).returncode != 0:
            gh('repo', 'create', full, '--public', '--description',
               'Motion files for the MHW Monster Viewer, part %s (%s)' % (n, MAIN_URL))
            print('created', full)
        if not git(root, 'remote', check=False):
            git(root, 'remote', 'add', 'origin', 'https://github.com/%s.git' % full)
        pages_on = gh('api', 'repos/%s/pages' % full, check=False).returncode == 0
        if pages_on:
            allow_branch(full)
        else:
            pages_on = enable_pages(full)
        print('pushing', full, '...', flush=True)
        subprocess.run(['git', 'push', '-u', 'origin', BRANCH], cwd=root, check=True)
        if not pages_on:                              # an empty repo may refuse Pages: turn it on now, then deploy
            if not enable_pages(full):
                sys.exit('could not turn Pages on for %s' % full)
            gh('workflow', 'run', 'deploy-pages.yml', '-R', full, '--ref', BRANCH)
            print('deploy started:', full)


def enable_pages(full):
    """Pages on, deployed by GitHub Actions. Turned on while the repo is empty, GitHub's github-pages environment allows
    only `main` to deploy (2026-12-05: the first runs failed 'Branch "master" is not allowed to deploy to github-pages
    due to environment protection rules'), so BRANCH is added to its branch policies."""
    r = gh('api', '-X', 'POST', 'repos/%s/pages' % full, '-f', 'build_type=workflow', check=False)
    print('pages on (GitHub Actions):' if r.returncode == 0 else 'pages not on yet:', full,
          '' if r.returncode == 0 else r.stderr.strip()[:200])
    if r.returncode == 0:
        allow_branch(full)
    return r.returncode == 0


def allow_branch(full):
    have = gh('api', 'repos/%s/environments/github-pages/deployment-branch-policies' % full,
              '--jq', '.branch_policies[].name', check=False).stdout.split()
    if BRANCH not in have:
        gh('api', '-X', 'POST', 'repos/%s/environments/github-pages/deployment-branch-policies' % full,
           '-f', 'name=' + BRANCH, '-f', 'type=branch', check=False)
        print('github-pages environment: %s may deploy' % BRANCH, full)


if __name__ == '__main__':
    cmd = sys.argv[1] if len(sys.argv) > 1 else 'plan'
    d = plan()
    if cmd in ('stage', 'push'):
        stage(d)
    if cmd == 'push':
        push(d)
