"""No site value in the repository. stack/site.yaml (not committed) holds the site's own names, ids and addresses; the
repo carries placeholders only. Two checks: no file holds a Discobox id of the real shape (sec_/pool_/prov_ and 16
characters, other than the x placeholder) or a personal home path; and, where a site file exists (on the box, or on the
operator's machine; LID_SITE_YAML can point at one), none of its identifying values (below) appears in any file of the
tree."""
import os
import re

import yaml

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))
SKIP_DIRS = {'.git', '__pycache__', '.hypothesis', '.pytest_cache', 'mutants'}
SHAPES = re.compile(r'\b(?:sec|pool|prov)_(?!x{16}\b)[a-z0-9]{16}\b|/Users/[A-Za-z]')


def _files():
    for d, dirs, files in os.walk(ROOT):
        dirs[:] = [x for x in dirs if x not in SKIP_DIRS]
        for f in files:
            p = os.path.join(d, f)
            if os.path.relpath(p, ROOT) == os.path.join('stack', 'site.yaml'):
                continue
            try:
                yield os.path.relpath(p, ROOT), open(p, errors='replace').read()
            except OSError:
                continue


# The keys whose values identify the site. Not the enums or generic ones (claude_credential is "wif" or "subscription",
# words the tree uses; a zone or a box user can be an ordinary word), which would fail the check on every box.
IDENTIFYING = {('host', 'name'), ('host', 'rebuild_name'), ('host', 'project'), ('host', 'internal_ip'),
               ('host', 'commit_name'), ('host', 'commit_email'), ('discobox', 'claude_secret'), ('pool', 'id'),
               ('pool', 'provider'), ('subscription_secret_ref', 'project'), ('subscription_secret_ref', 'secret')}


def _values(v, parent=None):
    if isinstance(v, dict):
        for k, x in v.items():
            if k == 'refuse_patterns' and isinstance(x, list):   # other projects' host names
                yield from (p for p in x if isinstance(p, str) and p)
            elif isinstance(x, dict):
                yield from _values(x, k)
            elif (parent, k) in IDENTIFYING and isinstance(x, str) and x:
                yield x


def test_only_identifying_site_values_are_checked():
    site = {'host': {'project': 'proj-one', 'zone': 'us-central1-a', 'user': 'builder', 'refuse_patterns': ['other-box']},
            'components': {'discobox': {'claude_credential': 'subscription', 'claude_secret': 'sec_x',
                                        'subscription_secret_ref': {'project': 'proj-two', 'secret': 'tok'}}}}
    assert set(_values(site)) == {'proj-one', 'other-box', 'sec_x', 'proj-two', 'tok'}


def test_no_site_value_in_the_tree():
    hits = [f'{p}: {m.group(0)[:4]}...' for p, s in _files() for m in SHAPES.finditer(s)]
    site = os.environ.get('LID_SITE_YAML') or os.path.join(ROOT, 'stack', 'site.yaml')
    if os.path.exists(site):
        values = set(_values(yaml.safe_load(open(site)) or {}))
        # the example's own placeholders may coincide with a real value (a zone), so it is not read against the site file
        hits += [f'{p}: a value of the site file' for p, s in _files() if p != os.path.join('stack', 'site.example.yaml')
                 for v in values if v in s]
    assert not hits, hits   # the value itself is never printed, only where it is
