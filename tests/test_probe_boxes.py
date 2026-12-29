"""Boxes made by lid's own check scripts (the decoy proof, the Claude canary, stack_test) are archived from their EXIT
trap only. Whole-tree review of bb9e26b: a SIGKILL, or a server restart during that cleanup, left such a box live for
good, since the orphaned-job sweep looks only at job directories. Each script now records its box in
~/scratch/_probes/<id> with its own pid, and drops the record once the box is archived; the sweep archives a recorded
box whose script is gone, saving its audit first. Also: a Claude job's audit that names unavailable pools is incomplete."""
import json
import os
import re
import subprocess
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))
from scripts.lid import job_sweep as js  # noqa: E402

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))
PROBES = ('scripts/lid/decoy_proof.sh', 'scripts/lid/claude_canary.sh', 'scripts/lid/stack_test.sh')


def _src(p):
    return open(os.path.join(ROOT, p)).read()


def test_each_probe_script_records_its_box_and_drops_the_record_once_archived():
    lib = _src('scripts/lid/stack_lib.sh')
    assert re.search(r'^probe_reg\(\)\{.*_probes.*\$\$.*\}$', lib, re.M) and re.search(r'^probe_unreg\(\)\{.*\}$', lib, re.M)
    for p in PROBES:
        s = _src(p)
        rm = re.search(r'^rm_box\(\)\{.*?\n  done;', s, re.M | re.S).group(0)
        assert 'probe_unreg "$1"; return 0' in rm, p
        create = s.index('--auto-start-server=false new') if 'new --from-json' in s else s.index('admin box create')
        reg = s.index('probe_reg "$id"')
        assert create < reg, p


def _probe_env(tmp_path):
    lib = _src('scripts/lid/stack_lib.sh')
    fns = '\n'.join(re.search(r'^' + n + r'\(\)\{.*\}$', lib, re.M).group(0) for n in ('probe_reg', 'probe_unreg'))
    return fns, dict(os.environ, HOME=str(tmp_path))


def test_probe_reg_and_unreg(tmp_path):
    fns, env = _probe_env(tmp_path)
    r = subprocess.run(['bash', '-c', f'{fns}\nprobe_reg sbx_a; echo "pid=$$"; cat "$HOME/scratch/_probes/sbx_a"'],
                       capture_output=True, text=True, env=env, timeout=30)
    pid = re.search(r'pid=(\d+)', r.stdout).group(1)
    assert r.stdout.splitlines()[-1].split()[0] == pid
    subprocess.run(['bash', '-c', f'{fns}\nprobe_unreg sbx_a'], env=env, check=True, timeout=30)
    assert not (tmp_path / 'scratch' / '_probes' / 'sbx_a').exists()


class DB:
    def __init__(self, live):
        self.live, self.removed, self.audits, self.calls = set(live), [], [], []

    def ls(self):
        return {'sandboxes': [{'id': i, 'displayName': 'x', 'runtime': {'state': 'archived' if i in self.removed else 'running'}}
                              for i in sorted(self.live)]}

    def rm(self, i):
        self.calls.append(('rm', i))
        self.removed.append(i)

    def save_audit(self, path, i):
        self.calls.append(('audit', i))
        self.audits.append(i)
        open(path, 'w').write('{"exchanges": []}')


def _probe(scratch, box, pid, name='decoy_proof.sh'):
    d = scratch / '_probes'
    d.mkdir(parents=True, exist_ok=True)
    (d / box).write_text(f'{pid} {name}\n')


def test_the_sweep_archives_a_probe_box_whose_script_is_gone(tmp_path):
    scratch = tmp_path / 'scratch'
    _probe(scratch, 'sbx_dead', 999999999)
    _probe(scratch, 'sbx_alive', os.getpid())
    _probe(scratch, 'sbx_gone', 999999998)
    db = DB(live={'sbx_dead', 'sbx_alive'})
    out = js.sweep_probes(str(scratch), db, sleep=lambda s: None)
    assert out == {'archived': ['sbx_dead'], 'leaked': [], 'dropped': ['sbx_gone'], 'unaudited': []}
    assert db.calls.index(('audit', 'sbx_dead')) < db.calls.index(('rm', 'sbx_dead'))
    assert (scratch / '_probes' / 'sbx_dead.audit.json').exists()
    assert sorted(os.listdir(scratch / '_probes')) == ['sbx_alive', 'sbx_dead.audit.json', 'sweep.log']
    assert 'sbx_dead' in (scratch / '_probes' / 'sweep.log').read_text()


def test_a_probe_box_that_will_not_archive_is_a_leak_and_stays_recorded(tmp_path):
    scratch = tmp_path / 'scratch'
    _probe(scratch, 'sbx_stuck', 999999999)

    class Stuck(DB):
        def rm(self, i):
            self.calls.append(('rm', i))
    db = Stuck(live={'sbx_stuck'})
    out = js.sweep_probes(str(scratch), db, sleep=lambda s: None)
    assert out['leaked'] == ['sbx_stuck'] and (scratch / '_probes' / 'sbx_stuck').exists()
    assert 'LEAK' in (scratch / '_probes' / 'sweep.log').read_text()


def test_an_unreadable_listing_touches_nothing(tmp_path):
    scratch = tmp_path / 'scratch'
    _probe(scratch, 'sbx_dead', 999999999)

    class Broken(DB):
        def ls(self):
            return {}
    import pytest
    with pytest.raises(RuntimeError):
        js.sweep_probes(str(scratch), Broken(live=set()), sleep=lambda s: None)
    assert (scratch / '_probes' / 'sbx_dead').exists()


def test_the_sweep_runs_the_probe_pass():
    s = _src('scripts/lid/job_sweep.py')
    main = s[s.index('def main():'):]
    assert 'sweep_probes(' in main


def test_a_claude_audit_naming_unavailable_pools_is_a_violation(tmp_path):
    job = _src('scripts/monitor/disco_job.sh')
    a = job[job.index('cat > "$T/audit.py" <<\'PY\'\n') + len('cat > "$T/audit.py" <<\'PY\'\n'):]
    a = a[:a.index('\nPY\n')]
    (tmp_path / 'audit.py').write_text(a)
    b = tmp_path / 'bin'
    b.mkdir()
    (b / 'discobox').write_text('#!/bin/sh\necho \'{"exchanges": [], "unavailablePools": [{"poolId": "p", "reason": "down"}]}\'\n')
    (b / 'discobox').chmod(0o755)
    (tmp_path / 'out').mkdir()
    r = subprocess.run([sys.executable, str(tmp_path / 'audit.py'), 'sbx_a', str(tmp_path / 'out')], capture_output=True,
                       text=True, env=dict(os.environ, PATH=f'{b}:/usr/bin:/bin'), timeout=60)
    assert r.returncode != 0 and 'VIOLATION audit incomplete' in r.stdout, r.stdout + r.stderr


# -- a probe box is never dropped unreported: every failure path ends archived, LEAK or unaudited, and is printed --

def test_a_box_found_after_a_cut_short_create_is_recorded_before_its_archive():
    for p in PROBES:
        s = _src(p)
        loop = re.search(r'for b in \$made; do (.*?)rm_box "\$b"', s).group(1)
        assert 'probe_reg "$b"' in loop, p


def test_a_created_box_is_recorded_before_the_create_guard_is_dropped():
    # once creating= is cleared, the cleanup no longer looks for new boxes: the record must already exist
    for p in PROBES:
        s = _src(p)
        creates = [m.start() for m in re.finditer(r'^(?!\s*#).*(admin box create|new --from-json)', s, re.M)]
        assert creates, p
        for c in creates:   # after each create, its record comes before the guard is cleared
            assert s.index('probe_reg "$id"', c) < s.index('creating=;', c), p


def _start_time(pid):
    return open(f'/proc/{pid}/stat').read().rsplit(')', 1)[1].split()[19]


def test_probe_reg_records_the_scripts_start_time(tmp_path):
    fns, env = _probe_env(tmp_path)
    r = subprocess.run(['bash', '-c', f'{fns}\nprobe_reg sbx_a; echo "start=$(cut -d" " -f22 /proc/$$/stat)"; '
                        'cat "$HOME/scratch/_probes/sbx_a"'], capture_output=True, text=True, env=env, timeout=30)
    start = re.search(r'start=(\d+)', r.stdout).group(1)
    assert r.stdout.splitlines()[-1].split()[2] == start, r.stdout


def test_a_reused_pid_does_not_hide_a_dead_scripts_box(tmp_path):
    # after a reboot (records live in ~/scratch) an unrelated process can hold the recorded pid
    scratch = tmp_path / 'scratch'
    mine = str(int(_start_time(os.getpid())) + 1)
    (scratch / '_probes').mkdir(parents=True)
    (scratch / '_probes' / 'sbx_dead').write_text(f'{os.getpid()} decoy_proof.sh {mine}\n')
    (scratch / '_probes' / 'sbx_live').write_text(f'{os.getpid()} decoy_proof.sh {_start_time(os.getpid())}\n')
    (scratch / '_probes' / 'sbx_old').write_text(f'{os.getpid()} decoy_proof.sh\n')   # a record from before start times
    out = js.sweep_probes(str(scratch), DB(live={'sbx_dead', 'sbx_live', 'sbx_old'}), sleep=lambda s: None)
    assert out['archived'] == ['sbx_dead']


def test_a_probe_box_whose_audit_fails_is_archived_and_reported_unaudited(tmp_path):
    scratch = tmp_path / 'scratch'
    _probe(scratch, 'sbx_dead', 999999999)

    class NoAudit(DB):
        def save_audit(self, path, i):
            self.calls.append(('audit', i))
            raise RuntimeError('audit failed')
    db = NoAudit(live={'sbx_dead'})
    out = js.sweep_probes(str(scratch), db, sleep=lambda s: None)
    assert out['archived'] == ['sbx_dead'] and out['unaudited'] == ['sbx_dead']


def test_an_incomplete_saved_audit_is_unaudited(tmp_path):
    scratch = tmp_path / 'scratch'
    _probe(scratch, 'sbx_dead', 999999999)

    class Partial(DB):
        def save_audit(self, path, i):
            open(path, 'w').write('{"exchanges": [], "unavailablePools": [{"poolId": "p"}]}')
    out = js.sweep_probes(str(scratch), Partial(live={'sbx_dead'}), sleep=lambda s: None)
    assert out['unaudited'] == ['sbx_dead']


def test_one_probe_box_failing_does_not_stop_the_others_or_the_log(tmp_path):
    scratch = tmp_path / 'scratch'
    _probe(scratch, 'sbx_a', 999999999)
    _probe(scratch, 'sbx_b', 999999998)

    class Flaky(DB):   # the listing breaks while sbx_a's archive is being confirmed (a failing rm alone is already retried)
        def ls(self):
            if self.calls and self.calls[-1] == ('rm', 'sbx_a'):
                raise RuntimeError('discobox ls failed')
            return super().ls()
    out = js.sweep_probes(str(scratch), Flaky(live={'sbx_a', 'sbx_b'}), sleep=lambda s: None)
    assert 'sbx_b' in out['archived'] and 'sbx_a' in out['leaked']
    assert (scratch / '_probes' / 'sbx_a').exists()   # unconfirmed: it stays recorded for the next sweep
    log = (scratch / '_probes' / 'sweep.log').read_text()
    assert 'sbx_a' in log and 'sbx_b' in log


def test_saved_audits_survive_a_sweep_and_only_records_are_dropped(tmp_path):
    scratch = tmp_path / 'scratch'
    _probe(scratch, 'sbx_dead', 999999999)
    for a in ('sbx_old.audit.json', 'sbx_dead.audit.json'):   # audits a sweep saved before
        (scratch / '_probes' / a).write_text('{"exchanges": []}')
    out = js.sweep_probes(str(scratch), DB(live={'sbx_dead'}), sleep=lambda s: None)
    assert (scratch / '_probes' / 'sbx_old.audit.json').exists()
    assert set(out['dropped']) | set(out['archived']) <= {'sbx_dead'}, out


def test_a_dropped_record_that_cannot_be_removed_is_not_a_leak(tmp_path):
    scratch = tmp_path / 'scratch'
    (scratch / '_probes' / 'sbx_gone').mkdir(parents=True)   # its removal fails (a directory, not a file)
    out = js.sweep_probes(str(scratch), DB(live=set()), sleep=lambda s: None)
    assert out['dropped'] == ['sbx_gone'] and out['leaked'] == [], out
    assert 'could not be removed' in (scratch / '_probes' / 'sweep.log').read_text()


def test_main_fails_the_run_on_a_leaked_probe_box_or_a_probe_pass_that_stopped(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv('HOME', str(tmp_path))
    (tmp_path / 'scratch').mkdir()
    monkeypatch.setattr(js, 'sweep', lambda *a, **k: {})
    monkeypatch.setattr(js, 'sweep_probes', lambda scratch, db, **k: {'archived': [], 'leaked': ['sbx_x'], 'dropped': [], 'unaudited': []})
    assert js.main() == 1

    def boom(*a, **k):
        raise RuntimeError('listing unreadable')
    monkeypatch.setattr(js, 'sweep_probes', boom)
    assert js.main() == 1 and 'probe-box check stopped: listing unreadable' in capsys.readouterr().out


def test_main_runs_the_probe_pass_even_when_the_job_pass_fails_and_reports_it(tmp_path, monkeypatch):
    monkeypatch.setenv('HOME', str(tmp_path))
    (tmp_path / 'scratch').mkdir()
    seen = []

    def boom(*a, **k):
        raise RuntimeError('listing unreadable')
    monkeypatch.setattr(js, 'sweep', boom)
    monkeypatch.setattr(js, 'sweep_probes', lambda scratch, db, **k: seen.append(scratch) or
                        {'archived': [], 'leaked': [], 'dropped': [], 'unaudited': ['sbx_x']})
    assert js.main() == 1 and seen
    monkeypatch.setattr(js, 'sweep', lambda *a, **k: {})
    assert js.main() == 1   # an unaudited probe box fails the run
    monkeypatch.setattr(js, 'sweep_probes', lambda scratch, db, **k: {'archived': ['sbx_y'], 'leaked': [], 'dropped': [], 'unaudited': []})
    assert js.main() == 0
