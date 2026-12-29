"""discobox_up.sh step 0g follows the site's Claude credential mode (ADR 26-11-02-001, amendment 2026-11-22/23).

On 11/22 the box moved to the subscription secret. Step 0g rewrote any bound secret's refresh command to the WIF mint, so a
stack_up would have pointed the subscription secret at the dead credits route. These tests pin the fix.
"""
import json
import os
import re
import subprocess
import sys

import pytest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))
LIB = os.path.join(ROOT, 'scripts', 'lid')
sys.path.insert(0, LIB)


def _mode(tmp_path, site):
    y = tmp_path / 'stack.yaml'
    y.write_text('host: {machine: m}\ncomponents:\n  - name: discobox\n    claude_secret_name: Claude API via WIF\n')
    (tmp_path / 'site.yaml').write_text(json.dumps(site))
    return subprocess.run(['bash', os.path.join(LIB, 'claude_cred.sh'), str(y)], capture_output=True, text=True)


def test_subscription_mode_refreshes_from_the_subscription_script(tmp_path):
    r = _mode(tmp_path, {'components': {'discobox': {'claude_credential': 'subscription'}}})
    assert r.returncode == 0, r.stderr
    out = dict(l.split('=', 1) for l in r.stdout.splitlines())
    assert out['MODE'] == 'subscription'
    assert out['REFRESH'] == 'sudo -n -u epi-wif /usr/local/libexec/epistemic/sub_token.sh'
    assert out['SCRIPT'] == 'sub_token.sh'
    assert 'wif_token' not in out['REFRESH'] and out['OTHER'] == 'wif_token.sh'


def test_default_mode_is_wif(tmp_path):
    r = _mode(tmp_path, {})
    assert r.returncode == 0, r.stderr
    out = dict(l.split('=', 1) for l in r.stdout.splitlines())
    assert out['MODE'] == 'wif'
    assert out['REFRESH'] == 'sudo -n -u epi-wif /usr/local/libexec/epistemic/wif_token.sh'


@pytest.mark.parametrize('bad', ['credits', 'subscription; reboot', '', 'WIF'])
def test_unknown_mode_is_refused(tmp_path, bad):
    import stack_site
    y = tmp_path / 'stack.yaml'
    y.write_text('host: {machine: m}\ncomponents: []\n')
    (tmp_path / 'site.yaml').write_text(json.dumps({'components': {'discobox': {'claude_credential': bad}}}))
    with pytest.raises(SystemExit):
        stack_site.load(str(y))


def test_step_0g_uses_the_mode_and_mints_wif_only_in_wif_mode():
    src = open(os.path.join(LIB, 'discobox_up.sh')).read()
    g = src[src.index('# 0g.'):src.index('ok "claude secret $sid bound to claude-code"')]
    assert 'claude_cred.sh' in g
    assert 'REFRESH="sudo -n -u epi-wif $MINT"' not in g          # the old hard-wired WIF refresh
    assert '[ "$MODE" = wif ]' in g                               # the WIF mint check is guarded by the mode
    # a second secret bound as CLAUDE_CODE_OAUTH_TOKEN is refused, never silently added
    assert 'another secret is bound as CLAUDE_CODE_OAUTH_TOKEN' in g


def test_sub_token_script_is_in_the_repo_and_never_echoes():
    p = os.path.join(LIB, 'sub_token.sh')
    s = open(p).read()
    assert 'gcloud secrets versions access latest --secret "$SECRET" --project "$PROJECT"' in s
    body = s.split('set -euo pipefail', 1)[1]
    assert all(l.rstrip().endswith('>&2; exit 2;; esac') for l in body.splitlines() if 'echo' in l)   # only its refusal


def test_sub_token_carries_no_site_value_and_refuses_to_run_unrendered(tmp_path):
    # the project and secret are the site's (site.yaml components.discobox.subscription_secret_ref), rendered into the
    # root-owned copy by step 0g; the repo's copy has placeholders and refuses to run as it is
    s = open(os.path.join(LIB, 'sub_token.sh')).read()
    assert "PROJECT='@SUB_PROJECT@'" in s and "SECRET='@SUB_SECRET@'" in s
    b = tmp_path / 'bin'
    b.mkdir()
    (b / 'gcloud').write_text(f'#!/bin/sh\ntouch {tmp_path}/called\n')
    (b / 'gcloud').chmod(0o755)
    r = subprocess.run(['bash', os.path.join(LIB, 'sub_token.sh')], capture_output=True, text=True,
                       env=dict(os.environ, PATH=f'{b}:/usr/bin:/bin'), timeout=30)
    assert r.returncode == 2 and not (tmp_path / 'called').exists(), r.stdout + r.stderr


def test_step_0g_renders_the_sites_secret_ref_into_the_root_owned_script():
    g = _step_0g()
    assert 'subscription_secret_ref.project' in g and 'subscription_secret_ref.secret' in g
    assert 's/@SUB_PROJECT@/' in g and 's/@SUB_SECRET@/' in g
    assert re.search(r'sudo install -m 0750 -o root -g epi-wif "\$\w+" "\$SUB"', g)   # the rendered copy, root-owned
    assert 'from Secret Manager ($SUBP/$SUBS)' in g   # the site's values in the message (no literal: test_site_values)
    # subscription mode without the ref is refused before any host change
    first_change = min(g.index(c) for c in ('sudo useradd', 'sudo install', '/etc/sudoers.d/epistemic-wif', 'secret create'))
    assert g.index('|| die "subscription mode needs components.discobox.subscription_secret_ref') < first_change


@pytest.mark.parametrize('mode, p, s, refused', [('subscription', '', '', True), ('subscription', 'proj', '', True),
                                                  ('subscription', '', 'tok', True), ('subscription', 'proj', 'tok', False),
                                                  ('wif', '', '', False)])
def test_subscription_mode_without_its_ref_is_refused(mode, p, s, refused):
    line = next(l for l in _step_0g().splitlines() if 'subscription mode needs components.discobox' in l)
    r = subprocess.run(['bash', '-c', f'die(){{ echo "DIED $*"; exit 3; }}; MODE={mode}; SUBP={p}; SUBS={s}; {line}; echo went-on'],
                       capture_output=True, text=True, timeout=30)
    assert (r.returncode == 3 and 'DIED' in r.stdout) if refused else (r.returncode == 0 and 'went-on' in r.stdout), r.stdout


def test_the_render_puts_the_sites_values_in_and_the_rendered_script_runs_with_them(tmp_path):
    line = next(l for l in _step_0g().splitlines() if l.startswith('SUBR=$(mktemp); sed '))
    r = subprocess.run(['bash', '-c', f'L={LIB}; SUBP=proj-one; SUBS=tok_1; {line}; cat "$SUBR"; rm -f "$SUBR"'],
                       capture_output=True, text=True, timeout=30)
    rendered = r.stdout
    assert "PROJECT='proj-one'; SECRET='tok_1'" in rendered and '@SUB_' not in rendered.split('set -euo pipefail', 1)[1]
    (tmp_path / 'sub.sh').write_text(rendered)
    b = tmp_path / 'bin'
    b.mkdir()
    (b / 'gcloud').write_text('#!/bin/sh\necho "$@"\n')   # a fake that shows what it was asked
    (b / 'gcloud').chmod(0o755)
    out = subprocess.run(['bash', str(tmp_path / 'sub.sh')], capture_output=True, text=True, timeout=30,
                         env=dict(os.environ, PATH=f'{b}:/usr/bin:/bin')).stdout
    assert out.split() == ['secrets', 'versions', 'access', 'latest', '--secret', 'tok_1', '--project', 'proj-one', '--quiet']


@pytest.mark.parametrize('ref, ok', [({'project': 'my-gcp-project', 'secret': 'claude-token_1'}, True),
                                      ({'project': 'p; reboot', 'secret': 's'}, False),
                                      ({'project': 'my-gcp-project', 'secret': 'a/b'}, False),
                                      ({'project': 'my-gcp-project'}, True),
                                      ({'project': 'my-gcp-project', 'other': 'x'}, False)])
def test_the_secret_ref_is_validated(tmp_path, ref, ok):
    import stack_site
    y = tmp_path / 'stack.yaml'
    y.write_text('host: {machine: m}\ncomponents:\n  - name: discobox\n')
    (tmp_path / 'site.yaml').write_text(json.dumps({'components': {'discobox': {'subscription_secret_ref': ref}}}))
    if ok:
        stack_site.load(str(y))
    else:
        with pytest.raises(SystemExit):
            stack_site.load(str(y))


def test_sub_token_keeps_gcloud_config_in_a_private_dir():
    # a fixed /tmp path can be made first by the box user, who could then point epi-wif's gcloud at its own endpoint
    s = open(os.path.join(LIB, 'sub_token.sh')).read()
    assert '/tmp/epi-wif-gcloud' not in s
    assert 'CLOUDSDK_CONFIG=$(mktemp -d)' in s


def _step_0g():
    src = open(os.path.join(LIB, 'discobox_up.sh')).read()
    return src[src.index('# 0g.'):src.index('ok "claude secret $sid bound to claude-code"')]


def test_the_other_mode_script_is_named(tmp_path):
    for mode, other in (('subscription', 'wif_token.sh'), ('wif', 'sub_token.sh')):
        r = _mode(tmp_path, {'components': {'discobox': {'claude_credential': mode}}})
        assert dict(l.split('=', 1) for l in r.stdout.splitlines())['OTHER'] == other


def test_step_0g_refuses_a_secret_that_refreshes_from_the_other_mode_and_checks_before_changing_it():
    g = _step_0g()
    assert 'case "$rc_now" in *"$OTHER"*) die ' in g
    guard, other_check, rewrite = (g.index('case "$rc_now" in *"$OTHER"*)'), g.index('[ -z "$other" ] || die '),
                                   g.index('secret update "$sid" --refresh-command'))
    assert guard < rewrite and other_check < rewrite
    # ...and before any host change: a refusal after the sudo rule was narrowed would break the live secret's refresh
    first_change = min(g.index(c) for c in ('sudo useradd', 'sudo install', '/etc/sudoers.d/epistemic-wif', 'secret create'))
    assert guard < first_change and other_check < first_change


def test_the_sudo_rule_allows_only_the_modes_script():
    g = _step_0g()
    assert 'NOPASSWD: $TOKEN \\"\\""' in g and '$MINT \\"\\", $SUB' not in g


def _0g_line(part):
    return next(l for l in _step_0g().splitlines() if part in l)


def _bash(script, **env):
    return subprocess.run(['bash', '-c', script], capture_output=True, text=True, timeout=30, env=dict(os.environ, **env))


DIE = 'die(){ echo "DIED $*"; exit 3; }; '


@pytest.mark.parametrize('mode, name, ttl', [('wif', 'Claude API via WIF', '5m'),
                                             ('subscription', 'Claude subscription (setup-token)', '1h')])
def test_each_mode_names_its_secret_and_its_token_ttl(mode, name, ttl):
    line = _0g_line('then SN=')
    r = _bash(f'get(){{ [ "$1" = claude_secret_name ] && echo "Claude API via WIF"; }}; MODE={mode}; {line}; '
              'printf "%s\\n%s\\n" "$SN" "$TTL"')
    assert r.stdout.splitlines() == [name, ttl], r.stdout + r.stderr
    create = _0g_line('J secret create')
    assert '--name "$SN"' in create and '--ttl "$TTL"' in create


@pytest.mark.parametrize('mode, refused', [('wif', True), ('subscription', False)])
def test_the_wif_ids_are_required_only_in_wif_mode(tmp_path, mode, refused):
    line = _0g_line('anthropic_wif.env missing')
    r = _bash(DIE + f'sudo(){{ return 1; }}; MODE={mode}; {line}; echo went-on', HOME=str(tmp_path))
    assert ('DIED' in r.stdout) == refused and ('went-on' in r.stdout) != refused, r.stdout + r.stderr


@pytest.mark.parametrize('token, ok', [('sk-ant-oat01-' + 'A' * 60, True), ('sk-ant-oat01-' + 'a_-9' * 24, True),
                                       ('sk-ant-oat01-' + 'A' * 59, False), ('sk-ant-api03-' + 'A' * 95, False),
                                       ('', False), ('sk-ant-oat01-' + 'A' * 60 + ' x', False)])
def test_the_subscription_token_must_have_the_setup_token_shape(token, ok):
    g = _step_0g()
    start = g.index('  sudo -n -u epi-wif "$SUB" 2>/dev/null |')
    check = g[start:g.index('\n', g.index('has the wrong shape"', start))]
    r = _bash(DIE + 'sudo(){ printf "%s\\n" "$TOK"; }; SUB=x; SUBP=p; SUBS=s; ' + check + '\necho went-on', TOK=token)
    assert ('went-on' in r.stdout) == ok and ('DIED' in r.stdout) != ok, r.stdout + r.stderr
    assert not token or token not in r.stdout + r.stderr   # the value is never printed


def test_sub_token_removes_its_private_gcloud_config_dir(tmp_path):
    line = next(l for l in _step_0g().splitlines() if l.startswith('SUBR=$(mktemp); sed '))
    rendered = _bash(f'L={LIB}; SUBP=proj-one; SUBS=tok_1; {line}; cat "$SUBR"; rm -f "$SUBR"').stdout
    (tmp_path / 'sub.sh').write_text(rendered)
    b = tmp_path / 'bin'
    b.mkdir()
    (b / 'gcloud').write_text('#!/bin/sh\ntest -d "$CLOUDSDK_CONFIG" && echo "$CLOUDSDK_CONFIG"\n')
    (b / 'gcloud').chmod(0o755)
    (tmp_path / 't').mkdir()
    r = subprocess.run(['bash', str(tmp_path / 'sub.sh')], capture_output=True, text=True, timeout=30,
                       env=dict(os.environ, PATH=f'{b}:/usr/bin:/bin', TMPDIR=str(tmp_path / 't')))
    d = r.stdout.strip()
    assert d.startswith(str(tmp_path / 't')) and not os.path.exists(d), r.stdout + r.stderr


WIF_CMD = 'sudo -n -u epi-wif /usr/local/libexec/epistemic/wif_token.sh'


# Whole-tree review of 68e7c96: only the other mode's script was refused; any other refresh command (empty, static,
# custom) on an existing secret was rewritten to this mode's. Now only this mode's script is ever rewritten.
@pytest.mark.parametrize('sid, rc_now, refused', [
    ('sec_a', WIF_CMD, False),
    ('sec_a', 'bash /home/u/stack/repo/scripts/lid/wif_token.sh', False),   # this mode's script, an older command
    ('sec_a', '', True), ('sec_a', 'echo sk-ant-oat01-static', True), ('sec_a', '/opt/custom/mint.sh', True),
    ('sec_a', WIF_CMD.replace('wif_token', 'sub_token'), True),
    ('', '', False)])   # no secret yet: this run creates it with the mode's own command
def test_step_0g_rewrites_only_this_modes_refresh_command(sid, rc_now, refused):
    g = _step_0g()
    checks = [l for l in g.splitlines() if '"$rc_now"' in l and ' die ' in l]
    first_change = min(g.index(c) for c in ('sudo useradd', 'sudo install', '/etc/sudoers.d/epistemic-wif', 'secret create'))
    assert all(g.index(c) < first_change for c in checks)
    r = _bash(DIE + f'MODE=wif; SCRIPT=wif_token.sh; OTHER=sub_token.sh; sid={sid}; rc_now="$RC"\n' + '\n'.join(checks)
              + '\necho went-on', RC=rc_now)
    assert ('DIED' in r.stdout) == refused and ('went-on' in r.stdout) != refused, r.stdout + r.stderr
    assert 'static' not in r.stdout   # a refresh command can hold a secret: never printed


def test_a_second_oauth_binding_is_found(tmp_path):
    g = _step_0g()
    line = next(l for l in g.splitlines() if l.startswith('other=$('))
    code = line[line.index("-c '") + 4:line.rindex("' \"$sid\")")]
    bindings = {'secretBindings': [
        {'secretId': 'sec_mine', 'envVar': 'CLAUDE_CODE_OAUTH_TOKEN'},
        {'secretId': 'sec_old', 'envVar': 'CLAUDE_CODE_OAUTH_TOKEN'},
        {'secretId': 'sec_gh', 'envVar': 'GITHUB_TOKEN'}]}
    r = subprocess.run([sys.executable, '-I', '-c', code, 'sec_mine'], input=json.dumps(bindings), capture_output=True,
                       text=True, timeout=30)
    assert r.stdout.split() == ['sec_old'], r.stdout + r.stderr
