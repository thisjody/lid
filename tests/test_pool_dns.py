"""The pool DNS check (stack/GAPS.md G16). On 12/27 the pool VM's DNS forwarder (passt) twice stopped forwarding (cause
unknown); the egress proxy then answered every fetch with 502 ("lookup ... on 127.0.0.11:53: server misbehaving"), so agent
boxes never came up, while shell boxes and the host's DNS were fine. pool_dns fetches a public name through a box's proxy
twice, a minute apart; anything but HTTP 200 on both fails (the body is not checked). Plain http, so the proxy's own status
(502 on a failed lookup, 403/407 on a refusal) comes back to curl. pool_dns_box runs it in a box of its own (deny-by-default,
allowed only example.com, recorded until archived); stack_test (l) and disco_job.sh's preflight both call it, and the job
refuses with exit 12 when the pool does not resolve, before its own box is made."""
import os
import re
import subprocess

import pytest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))
LIB = os.path.join(ROOT, 'scripts', 'lid', 'stack_lib.sh')


def _src(*p):
    return open(os.path.join(ROOT, *p)).read()


def _fake_curl(b, body):
    (b / 'curl').write_text('#!/bin/sh\n' + body)
    (b / 'curl').chmod(0o755)


def _pool_dns(tmp_path, curl_body):
    """Run stack_lib's pool_dns with the box runner replaced by `env PATH=<fake curl>`: the faked resolver."""
    fn = re.search(r'^pool_dns\(\)\{.*\}$', _src('scripts', 'lid', 'stack_lib.sh'), re.M).group(0)
    b = tmp_path / 'bin'
    b.mkdir()
    _fake_curl(b, curl_body)
    return subprocess.run(['bash', '-c', f'{fn}\npool_dns env PATH={b}:/usr/bin:/bin'], capture_output=True, text=True,
                          timeout=30, env=dict(os.environ, POOL_DNS_GAP='0'))


def test_a_lookup_that_fails_on_the_second_try_fails(tmp_path):
    # 12/27: the forwarder failed again ~2.5 min after a fresh pool start, so one lookup at start is not enough
    n = tmp_path / 'n'
    r = _pool_dns(tmp_path, f'echo x >> {n}\n[ "$(wc -l < {n})" -gt 1 ] && {{ printf 502; exit 0; }}\nprintf 200\n')
    assert r.returncode != 0 and '502' in r.stdout and '2 of 2' in r.stdout, r.stdout + r.stderr


def test_the_two_lookups_are_a_minute_apart_by_default():
    assert '${POOL_DNS_GAP:-60}' in _src('scripts', 'lid', 'stack_lib.sh')


def test_an_answer_from_the_origin_passes(tmp_path):
    r = _pool_dns(tmp_path, 'printf 200\n')
    assert r.returncode == 0 and '200' in r.stdout, r.stdout + r.stderr


def test_a_proxy_that_cannot_resolve_fails(tmp_path):
    # what the proxy did on 12/27: 502 to the client (curl reports the proxy's code with -o /dev/null -w)
    r = _pool_dns(tmp_path, 'echo "lookup example.com on 127.0.0.11:53: server misbehaving" >&2\nprintf 502\n')
    assert r.returncode != 0 and '502' in r.stdout, r.stdout + r.stderr


def test_a_refusal_by_the_proxy_itself_fails(tmp_path):
    # a deny-by-default proxy answers 403 (or 407) from its own policy without looking the name up: not an answer
    for code in ('403', '407', '301'):
        d = tmp_path / code
        d.mkdir()
        r = _pool_dns(d, f'printf {code}\n')
        assert r.returncode != 0, code + r.stdout + r.stderr


def test_no_answer_at_all_fails(tmp_path):
    r = _pool_dns(tmp_path, 'printf 000\nexit 6\n')
    assert r.returncode == 1, r.stdout + r.stderr


def test_a_box_that_cannot_run_the_fetch_is_box_trouble_not_a_dead_pool(tmp_path):
    # `discobox shell` failing (box gone, server restarting) prints no code at all: that is the check's own box failing
    # (exit 7 for a job), not the pool's DNS (exit 12, "restart the pool")
    fn = re.search(r'^pool_dns\(\)\{.*\}$', _src('scripts', 'lid', 'stack_lib.sh'), re.M).group(0)
    r = subprocess.run(['bash', '-c', f'{fn}\npool_dns false'], capture_output=True, text=True, timeout=30,
                       env=dict(os.environ, POOL_DNS_GAP='0'))
    assert r.returncode == 2, r.stdout + r.stderr


# -- pool_dns_box: the box it runs in ----------------------------------------------------------------------------------

FAKE_DISCOBOX = r'''#!/bin/bash
# A Discobox fake: create prints an id (or fails), update records, shell runs the command here, rm archives.
shift   # --auto-start-server=false
echo "$*" >> "$D/calls"
case "$1 $2" in
  "admin box") case "$3" in
                 # CREATE_FAIL: the client fails (a timeout) but the server made the box anyway; CREATE_NOTHING: no box
                 create) [ -n "${CREATE_NOTHING:-}" ] && exit 1; touch "$D/made"; [ -n "${CREATE_FAIL:-}" ] && { echo "create refused" >&2; exit 1; }; echo '{"id": "sbx_dns"}';;
                 update) [ -n "${UPDATE_FAIL:-}" ] && exit 1; :;; esac;;
  "shell sbx_dns") shift 3; exec "$@";;
  "rm sbx_dns") [ -n "${RM_STICKS:-}" ] || touch "$D/archived";;
  "ls -o") other='{"id": "sbx_other", "runtime": {"state": "running"}}'   # another job's box, live throughout
           if [ ! -e "$D/made" ]; then echo "{\"sandboxes\": [$other]}"; exit 0; fi
           if [ -e "$D/archived" ]; then s=archived; else s=running; fi
           echo "{\"sandboxes\": [$other, {\"id\": \"sbx_dns\", \"runtime\": {\"state\": \"$s\"}}]}";;
esac
'''


def _box(tmp_path, curl_body='printf 200\n', **env):
    b = tmp_path / 'bin'
    b.mkdir()
    (b / 'discobox').write_text(FAKE_DISCOBOX)
    (b / 'sleep').write_text('#!/bin/sh\nexit 0\n')   # the settle, gap and archive waits, instantly
    for f in ('discobox', 'sleep'):
        (b / f).chmod(0o755)
    _fake_curl(b, curl_body)
    w = tmp_path / 'w'
    w.mkdir()
    r = subprocess.run(['bash', '-c', f'. {LIB}; pool_dns_box dnscheck {w}'], capture_output=True, text=True, timeout=60,
                       env=dict(os.environ, PATH=f'{b}:/usr/bin:/bin', HOME=str(tmp_path), D=str(tmp_path), **env))
    calls = (tmp_path / 'calls').read_text().splitlines() if (tmp_path / 'calls').exists() else []
    return r, calls


def test_the_box_resolves_and_is_archived(tmp_path):
    r, calls = _box(tmp_path)
    assert r.returncode == 0 and '200' in r.stdout, r.stdout + r.stderr
    create = next(c for c in calls if c.startswith('admin box create'))
    assert '--harness shell' in create and '--egress-deny-by-default' in create
    assert [c for c in calls if '--egress-allow' in c] == ['admin box update sbx_dns --egress-allow example.com']
    assert 'rm sbx_dns' in calls and not (tmp_path / 'scratch' / '_probes' / 'sbx_dns').exists()


def test_a_pool_that_does_not_resolve_returns_1_and_the_box_is_still_archived(tmp_path):
    r, calls = _box(tmp_path, 'printf 502\n')
    assert r.returncode == 1 and '502' in r.stdout, r.stdout + r.stderr
    assert 'rm sbx_dns' in calls and not (tmp_path / 'scratch' / '_probes' / 'sbx_dns').exists()


def test_a_failed_create_is_swept_by_the_check_itself_and_never_another_box(tmp_path):
    # the client failed but the server made the box (a create cut short): the check records what appeared since its own
    # listing under the caller's lock and archives it after releasing the lock, so no caller has to sweep (stack_test's
    # sweep could outlive the lock)
    r, calls = _box(tmp_path, CREATE_FAIL='1')
    assert r.returncode == 2 and 'create refused' in r.stdout, r.stdout + r.stderr
    assert 'rm sbx_dns' in calls and 'rm sbx_other' not in calls
    assert not (tmp_path / 'scratch' / '_probes' / 'sbx_dns').exists()
    (tmp_path / 'y').mkdir()
    r, calls = _box(tmp_path / 'y', CREATE_NOTHING='1')
    assert r.returncode == 2 and not [c for c in calls if c.startswith('rm ')], r.stdout + r.stderr


def test_a_box_whose_shell_fails_during_the_fetch_returns_2(tmp_path):
    r, calls = _box(tmp_path, 'exit 1\n')   # the fake runs curl inside "shell": a curl that prints nothing = shell failed
    assert r.returncode == 2 and 'rm sbx_dns' in calls, r.stdout + r.stderr


def test_box_trouble_returns_2(tmp_path):
    r, calls = _box(tmp_path, UPDATE_FAIL='1')
    assert r.returncode == 2 and 'rm sbx_dns' in calls, r.stdout + r.stderr   # a box it made is archived on every path


def test_a_box_that_will_not_archive_stays_recorded_as_a_leak(tmp_path):
    r, calls = _box(tmp_path, RM_STICKS='1')
    assert r.returncode == 2 and 'LEAK' in r.stdout
    assert (tmp_path / 'scratch' / '_probes' / 'sbx_dns').exists()   # for job_sweep's probe pass


def test_a_dead_pool_is_still_reported_as_such_when_its_box_also_leaks(tmp_path):
    r, calls = _box(tmp_path, 'printf 502\n', RM_STICKS='1')
    assert r.returncode == 1 and 'LEAK' in r.stdout and '502' in r.stdout, r.stdout + r.stderr


def test_the_box_is_recorded_before_the_create_lock_is_released():
    s = _src('scripts', 'lid', 'stack_lib.sh')
    f = s[s.index('pool_dns_box(){'):]
    assert 'probe_reg "$id"; flock -u 9' in f   # the box it made: recorded, then the lock released
    cut = f[f.index('if made=$(new_boxes "$before")'):]
    assert cut.index('probe_reg "$id"') < cut.index('flock -u 9')   # a cut-short create's box: recorded under the lock
    # ...and archived after it is released: a slow archive (6 tries of up to 15 min) never holds other jobs' creates
    assert cut.index('flock -u 9') < cut.index('_pdb_archive "$id"')


# -- its callers --------------------------------------------------------------------------------------------------------

def test_stack_test_runs_the_check_under_the_lock_after_archiving_its_first_box():
    s = _src('scripts', 'lid', 'stack_test.sh')
    l = s[s.index('# (l)'):s.index('cleanup\n[ "$fails"')]
    assert 'admin box create' not in l and '--egress-allow' not in l   # one implementation: stack_lib's pool_dns_box
    call = l.index('$(pool_dns_box "')
    assert l.rfind('flock -w 1800 9', 0, call) != -1 and 'box_room' in l[:call]
    assert l.index('rm_box "$id"') < call
    assert 'creating' not in l   # the check sweeps its own failed create; a caller's sweep could outlive the lock
    assert 'flock -u 9' in l[call:]


def _worker():
    s = _src('scripts', 'monitor', 'disco_job.sh')
    return s[s.index("cat > \"$T/worker.sh\" <<'WORKER'"):s.index('\nWORKER\n')]


def test_a_job_refuses_with_exit_12_when_the_pool_does_not_resolve_before_its_box_is_made():
    w = _worker()
    call = w.index('$(pool_dns_box "')
    assert call < w.index('new --from-json')                     # before the job's own box
    assert w.rfind('flock -w 1800 9', 0, call) != -1                # under the box-cap lock, counted against the cap
    assert re.search(r'\[ "\$dnsrc" = 1 \] && die 12 "pool DNS is not resolving; restart the pool by the boot path; see '
                     r'stack/GAPS.md G16"', w)
    assert '[ "$dnsrc" = 0 ] || die 7 ' in w                       # the check's own box failing is a box failure
    assert w.index('die 12') < w.index('[ "$dnsrc" = 0 ] || die 7 ')
    assert '. "$J/stack_lib.sh"' in w


def test_the_job_ships_stack_lib_with_its_worker():
    s = _src('scripts', 'monitor', 'disco_job.sh')
    tar = next(l for l in s.splitlines() if l.startswith('B=$(cd "$T" && tar -czf - '))
    assert ' stack_lib.sh ' in tar and 'cp "$D/../lid/stack_lib.sh" "$T/stack_lib.sh"' in s


def test_the_readme_documents_exit_12_and_every_code_the_worker_writes():
    r = _src('README.md')
    assert re.search(r'\*\*12\*\*.*pool', r)
    w = _worker()
    # the worker's own: every die, the signal trap's 130, finish's 98 and its 3 (a violation or leak on a passing job), and
    # job_sweep's 99 (the agent's in-box script has exit codes of its own; they are not the job's)
    codes = set(re.findall(r'\bdie (\d+) ', w)) | {c for c in ('130', '98') if f'exit {c}' in w} | ({'3'} if 'rc=3' in w else set())
    codes |= {'99'} if 'exit 99' in _src('scripts', 'lid', 'job_sweep.py') else set()
    assert {'4', '12', '130', '98', '3', '99'} <= codes, codes
    for c in sorted(codes):
        assert f'**{c}**' in r, c


# the dns stage makes a box of its own, so it counts against the box cap under the lock as the box stage does.
@pytest.mark.parametrize('live, refused', [(6, True), (5, False)])
def test_the_dns_stage_refuses_at_the_box_cap_before_making_its_box(tmp_path, live, refused):
    w = _worker()
    stage = w[w.index('stage clone dns\n') + len('stage clone dns\n'):w.index('stage dns box')]
    r = subprocess.run(['bash', '-c', f'die(){{ echo "DIED $1 $2"; exit "$1"; }}; log(){{ :; }}; flock(){{ :; }}; '
                        f'live_boxes(){{ echo {live}; }}; pool_dns_box(){{ echo MADE >&2; echo fine; }}; MAXBOX=6; JOB=j; '
                        f'W={tmp_path}\n{stage}\necho went-on'], capture_output=True, text=True, timeout=30)
    if refused:
        assert r.returncode == 5 and 'boxes already live' in r.stdout and 'MADE' not in r.stderr, r.stdout + r.stderr
    else:
        assert r.returncode == 0 and 'went-on' in r.stdout and 'MADE' in r.stderr, r.stdout + r.stderr
