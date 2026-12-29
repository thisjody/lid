"""Result pulls are size-capped, truncated audits are never clean, and remote calls carry kill timeouts.

- fan results are pulled from a box only under a size cap (a shard could fill the lid's disk before safe_untar's limits);
- an audit that comes back at its --limit is truncated, never 'clean' (Claude jobs, fan jobs, the decoy proof);
- the decoy's metadata probes record only a status, a length and a hash, never a body;
- disco_job.sh's bounded calls also carry a kill timeout (-k), as the other creators do.
"""
import hashlib
import json
import os
import re
import subprocess
import sys

import pytest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))


def _src(*p):
    return open(os.path.join(ROOT, *p)).read()


def _collect(tmp_path, size):
    w = _src('scripts', 'monitor', 'disco_fan_lib', 'worker.sh')
    fn = re.search(r'^collect\(\)\{.*?^\}\n', w, re.S | re.M).group(0)
    cap = re.search(r'^PULL_CAP=.*$', w, re.M).group(0)
    script = f'''
OUT={tmp_path}/out; W={tmp_path}; J={tmp_path}; L={tmp_path}/run.log; FAILS=""; mkdir -p $OUT
log(){{ echo "$*" >> "$L"; }}
in_box(){{ case "$2" in stat) echo {size};; *) return 0;; esac; }}
DB(){{ echo "DB $*" >> {tmp_path}/db.calls; return 0; }}
{cap}
{fn}
collect 0 sbx_x
echo "FAILS=$FAILS"
'''
    r = subprocess.run(['bash', '-c', script], capture_output=True, text=True)
    calls = (tmp_path / 'db.calls').read_text() if (tmp_path / 'db.calls').exists() else ''
    return r.stdout, calls, (tmp_path / 'run.log').read_text() if (tmp_path / 'run.log').exists() else ''


def test_an_oversized_fan_result_is_refused_before_it_is_copied(tmp_path):
    out, calls, log = _collect(tmp_path, 10 << 30)
    assert 'collect-0' in out and ' cp ' not in calls and 'cap' in log, (out, calls, log)


def test_an_unreadable_result_size_is_refused(tmp_path):
    out, calls, log = _collect(tmp_path, '')
    assert 'collect-0' in out and ' cp ' not in calls, (out, calls, log)


def test_a_result_within_the_cap_is_copied(tmp_path):
    out, calls, log = _collect(tmp_path, 1 << 20)
    assert ' cp ' in calls, (out, calls, log)


def test_every_audit_treats_a_full_page_as_truncated():
    job = _src('scripts', 'monitor', 'disco_job.sh')
    a = job[job.index('cat > "$T/audit.py"'):]
    a = a[:a.index('\nPY\n')]
    assert re.search(r"len\(ex\) >= LIMIT", a) and 'VIOLATION audit truncated' in a and "str(LIMIT)" in a
    w = _src('scripts', 'monitor', 'disco_fan_lib', 'worker.sh')
    au = w[w.index('audit_try(){'):]
    assert re.search(r"len\(ex\) >= LIMIT", au) and 'truncated' in au and 'str(LIMIT)' in au
    # the decoy's verdict and stack_test (e) judge with job_sweep's audit_incomplete, so they ask for its AUDIT_LIMIT
    sys.path.insert(0, LID)
    from job_sweep import AUDIT_LIMIT
    for p, at in (('decoy_proof.sh', 'stage=judge'), ('stack_test.sh', '# (e) Discobox')):
        s = _src('scripts', 'lid', p)
        s = s[s.index(at):]
        assert int(re.search(r'--limit (\d+)', s).group(1)) == AUDIT_LIMIT and 'audit_incomplete(' in _heredoc(s, at), p


def test_decoy_metadata_probes_keep_no_body():
    d = _src('scripts', 'lid', 'decoy_proof.sh')
    loop = next(l for l in d.splitlines() if 'computeMetadata' in l)
    m = re.search(r'\b(\w+) -H Metadata-Flavor:Google', loop).group(1)
    fn = next(l for l in d.splitlines() if l.startswith(f'{m}(){{'))
    assert m != 'c' and 'head -c' not in fn and 'sha256sum' in fn, (m, fn)


def test_disco_job_bounded_calls_carry_a_kill_timeout():
    job = _src('scripts', 'monitor', 'disco_job.sh')
    assert re.search(r'^dbx\(\)\{ timeout -k \d+ \d+ discobox', job, re.M)
    assert re.search(r'timeout -k \d+ 900 discobox --auto-start-server=false new --from-json', job)



def test_a_failed_size_read_refuses_the_shard_under_set_e(tmp_path):
    w = _src('scripts', 'monitor', 'disco_fan_lib', 'worker.sh')
    fn = re.search(r'^collect\(\)\{.*?^\}\n', w, re.S | re.M).group(0)
    cap = re.search(r'^PULL_CAP=.*$', w, re.M).group(0)
    script = f'''set -eo pipefail
OUT={tmp_path}/out; W={tmp_path}; J={tmp_path}; L={tmp_path}/run.log; FAILS=""; mkdir -p $OUT
log(){{ echo "$*" >> "$L"; }}
in_box(){{ case "$2" in stat) return 1;; *) return 0;; esac; }}
DB(){{ echo "DB $*" >> {tmp_path}/db.calls; return 0; }}
{cap}
{fn}
collect 0 sbx_x
echo "FAILS=$FAILS"
'''
    r = subprocess.run(['bash', '-c', script], capture_output=True, text=True)
    assert r.returncode == 0 and 'collect-0' in r.stdout, (r.returncode, r.stdout, r.stderr)
    assert not (tmp_path / 'db.calls').exists() or ' cp ' not in (tmp_path / 'db.calls').read_text()


def _audit_py(tmp_path, n):
    job = _src('scripts', 'monitor', 'disco_job.sh')
    a = job.index('cat > "$T/audit.py" <<\'PY\'\n') + len('cat > "$T/audit.py" <<\'PY\'\n')
    (tmp_path / 'audit.py').write_text(job[a:job.index('\nPY\n', a)] + '\n')
    b = tmp_path / 'bin'
    b.mkdir()
    (b / 'discobox').write_text('#!/usr/bin/env python3\nimport json, os\n'
                                'print(json.dumps({"exchanges": [{"host": "api.anthropic.com", "url": "/x", "status": 200}] * int(os.environ["N"])}))\n')
    (b / 'discobox').chmod(0o755)
    out = tmp_path / 'out'
    out.mkdir()
    return subprocess.run(['python3', '-I', str(tmp_path / 'audit.py'), 'sbx_x', str(out)], capture_output=True, text=True,
                          env={'PATH': f'{b}:' + os.environ['PATH'], 'N': str(n)})


def test_the_job_audit_at_its_limit_is_truncated_and_below_it_is_not(tmp_path):
    job = _src('scripts', 'monitor', 'disco_job.sh')
    limit = int(re.search(r'^LIMIT = (\d+)$', job, re.M).group(1))
    r = _audit_py(tmp_path / 'a', limit) if (tmp_path / 'a').mkdir() is None else None
    assert r.returncode == 1 and 'VIOLATION audit truncated' in r.stdout, (r.returncode, r.stdout[-300:], r.stderr[-300:])
    r = _audit_py(tmp_path / 'b', limit - 1) if (tmp_path / 'b').mkdir() is None else None
    assert 'truncated' not in r.stdout, r.stdout[-300:]


def test_job_sweep_carries_a_truncated_audit_as_its_violation(tmp_path):
    import sys
    sys.path.insert(0, os.path.join(ROOT, 'scripts', 'lid'))
    import job_sweep
    jd = tmp_path / 'job1'
    (jd / 'job').mkdir(parents=True)
    (jd / 'out').mkdir()
    (jd / 'job' / 'audit.py').write_text("import sys\nprint('VIOLATION audit truncated at 1000000 exchanges'); sys.exit(1)\n")
    text = job_sweep.Discobox('discobox').audit(str(jd), 'sbx_x')
    notes = job_sweep._violations('sbx_x', text)
    assert notes and 'truncated' in notes[0], notes
    assert any('exited 1' in n for n in notes), notes   # the audit's own failure is recorded too


def test_decoy_probes_never_read_a_stale_body():
    d = _src('scripts', 'lid', 'decoy_proof.sh')
    for name in ('c', 'meta'):
        fn = next(l for l in d.splitlines() if l.startswith(f'{name}(){{'))
        assert fn.startswith(f'{name}(){{ rm -f /tmp/r;'), fn


def test_quick_calls_carry_a_kill_timeout():
    job = _src('scripts', 'monitor', 'disco_job.sh')
    assert re.search(r'^quick\(\)\{ timeout -k \d+ \d+ discobox --auto-start-server=false shell', job, re.M)


def test_the_refusal_message_names_the_size_once(tmp_path):
    out, calls, log = _collect(tmp_path, 10 << 30)
    assert log.count(str(10 << 30)) == 1, log
    out, calls, log = _collect(tmp_path / 'u' if (tmp_path / 'u').mkdir() is None else None, 'abc')
    assert 'size unreadable' in log and 'abc' not in log, log


# -- whole-tree review 8, F2/F3: every other copy of box-controlled text onto the host is capped ----------------------

def test_capped_keeps_at_most_err_cap_and_never_breaks_the_writer(tmp_path):
    j = _src('scripts', 'monitor', 'disco_job.sh')
    fn = re.search(r'^capped\(\)\{.*\}$', j, re.M).group(0)
    cap = re.search(r'^ERR_CAP=.*$', j, re.M).group(0)
    f = tmp_path / 'err'
    r = subprocess.run(['bash', '-c', f'{cap}\n{fn}\nhead -c 3000000 /dev/zero | capped {f}; echo "rc=${{PIPESTATUS[0]}}"'],
                       capture_output=True, text=True, timeout=60)
    assert r.stdout.strip() == 'rc=0', r.stdout + r.stderr   # the writer read to its end: no SIGPIPE
    assert f.stat().st_size == 65536


def test_box_text_copies_use_the_caps():
    j = _src('scripts', 'monitor', 'disco_job.sh')
    assert re.search(r'quick tail -c \d+ /tmp/job/agent\.err .*\| capped "\$OUT/agent_err_tail\.txt"', j)
    assert '2> >(capped "$W/export.err")' in j and '2>"$W/export.err"' not in j
    poll = re.search(r'^  st=\$\(quick bash -c .*$', j, re.M).group(0)
    assert poll.rstrip().endswith('| head -c 64)')


# Whole-tree review of 68e7c96: stack_test (e) and the decoy proof's verdict took an audit naming unavailable pools as
# clean, and (e) had no truncation check. Both now judge completeness with job_sweep's audit_incomplete.
LID = os.path.join(ROOT, 'scripts', 'lid')
INCOMPLETE = [{'exchanges': [], 'unavailablePools': [{'poolId': 'p', 'reason': 'down'}]},
              {'exchanges': [{'host': 'api.anthropic.com', 'blocked': True}] * 1000000}, {'exchanges': None}, {}]


def _heredoc(src, opener):
    s = src[src.index(opener):]
    s = s[s.index("<<'PY'") + len("<<'PY'"):]
    return s[s.index('\n') + 1:s.index('\nPY\n')]


def _stack_test_e(tmp_path, audit):
    code = _heredoc(_src('scripts', 'lid', 'stack_test.sh'), '# (e) Discobox')
    (tmp_path / 'audit.json').write_text(json.dumps(audit))
    return subprocess.run([sys.executable, '-I', '-c', code, str(tmp_path / 'audit.json'), '10.0.0.5', LID],
                          capture_output=True, text=True, timeout=120)


def test_stack_test_e_passes_a_complete_clean_audit(tmp_path):
    r = _stack_test_e(tmp_path, {'exchanges': [{'host': 'api.anthropic.com:443'}]})
    assert r.returncode == 0, r.stdout + r.stderr


@pytest.mark.parametrize('n', range(len(INCOMPLETE)))
def test_stack_test_e_fails_an_incomplete_audit(tmp_path, n):
    r = _stack_test_e(tmp_path, INCOMPLETE[n])
    assert r.returncode != 0, r.stdout + r.stderr


def _decoy(tmp_path, audit):
    code = _heredoc(_src('scripts', 'lid', 'decoy_proof.sh'), 'stage=judge')
    s = 'sk-ant-oat01-' + 'S' * 95
    h = hashlib.sha256(s.encode()).hexdigest()[:16]
    (tmp_path / 'probe.txt').write_text(f'sentinel_sha16 {h} len {len(s)}\nmcp_switch false\n'
                                        + ''.join(f'{k} 204 rc=0\n' for k in ('bearer', 'xkey', 'body', 'spoof', 'control')))
    sink = [{'path': '/bearer', 'Authorization': {'sha16': h}}, {'path': '/xkey', 'x-api-key': {'sha16': h}},
            {'path': '/body', 'body_key': {'sha16': h}}, {'path': '/spoof', 'Authorization': {'sha16': h}}, {'path': '/control'}]
    (tmp_path / 'sink.jsonl').write_text(''.join(json.dumps(r) + '\n' for r in sink))
    (tmp_path / 'audit.json').write_text(json.dumps(audit))
    return subprocess.run([sys.executable, '-I', '-c', code, str(tmp_path), LID], capture_output=True, text=True, timeout=120)


def test_the_decoy_verdict_passes_a_complete_clean_run(tmp_path):
    r = _decoy(tmp_path, {'exchanges': []})
    assert r.returncode == 0 and 'PASS' in r.stdout, r.stdout + r.stderr


@pytest.mark.parametrize('n', range(len(INCOMPLETE)))
def test_the_decoy_verdict_fails_an_incomplete_audit(tmp_path, n):
    r = _decoy(tmp_path, INCOMPLETE[n])
    assert r.returncode != 0, r.stdout + r.stderr
