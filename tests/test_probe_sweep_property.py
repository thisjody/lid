"""Stateful property test of the probe-box sweep's core invariant: every recorded probe box whose script is gone ends
archived (record dropped) or recorded as LEAK (record kept); a live box never loses its record; nothing is dropped
silently. Check scripts create boxes and die; the server's rm sticks or not; the listing fails at an arbitrary call;
audits fail or come back incomplete. Across any run of sweeps the invariant holds, and a box whose audit was not usable
is reported unaudited."""
import os
import shutil
import sys
import tempfile

from hypothesis import strategies as st
from hypothesis.stateful import RuleBasedStateMachine, initialize, invariant, rule

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))
from scripts.lid import job_sweep as js  # noqa: E402

_START = open(f'/proc/{os.getpid()}/stat').read().rsplit(')', 1)[1].split()[19]
ALIVE = f'{os.getpid()} decoy_proof.sh {_START}'   # this process: a script still running
DEAD = '999999999 decoy_proof.sh 1'
REUSED = f'{os.getpid()} decoy_proof.sh 1'          # the pid is live again, but in another process (start time differs)
AUDITS = ('ok', 'fails', 'incomplete')


class Server:
    """A Discobox fake: boxes live or archived; rm may not stick; the listing raises on its n-th call (n from 1)."""
    def __init__(self):
        self.state, self.stuck, self.audit, self.ls_fail_at, self.ls_calls = {}, set(), {}, None, 0

    def ls(self):
        self.ls_calls += 1
        if self.ls_calls == self.ls_fail_at:
            raise RuntimeError('discobox ls failed')
        return {'sandboxes': [{'id': i, 'runtime': {'state': s}} for i, s in sorted(self.state.items())]}

    def rm(self, i):
        if i not in self.stuck:
            self.state[i] = 'archived'

    def save_audit(self, path, i):
        mode = self.audit.get(i, 'ok')
        if mode == 'fails':
            raise RuntimeError('discobox audit failed')
        with open(path, 'w') as f:
            f.write('{"exchanges": []}' if mode == 'ok' else '{"exchanges": [], "unavailablePools": [{"poolId": "p"}]}')


class ProbeSweep(RuleBasedStateMachine):
    @initialize()
    def setup(self):
        self.root = tempfile.mkdtemp()
        self.d = os.path.join(self.root, '_probes')
        os.makedirs(self.d)
        self.db, self.n = Server(), 0

    def teardown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def _rec(self, i):
        return os.path.join(self.d, i)

    def _pid(self, i):   # the record's whole line
        return open(self._rec(i)).read().strip()

    @rule(alive=st.booleans(), stuck=st.booleans(), audit=st.sampled_from(AUDITS))
    def a_check_script_makes_a_box(self, alive, stuck, audit):
        self.n += 1
        i = f'sbx_{self.n:04d}'
        self.db.state[i] = 'running'
        self.db.audit[i] = audit
        if stuck:
            self.db.stuck.add(i)
        with open(self._rec(i), 'w') as f:
            f.write((ALIVE if alive else DEAD) + '\n')

    @rule(data=st.data(), reused=st.booleans())
    def its_script_is_killed(self, data, reused):
        """The script dies; after a reboot its pid may belong to another process (REUSED)."""
        alive = sorted(i for i in os.listdir(self.d) if i.startswith('sbx_') and '.' not in i and self._pid(i) == ALIVE)
        if alive:
            i = data.draw(st.sampled_from(alive))
            with open(self._rec(i), 'w') as f:
                f.write((REUSED if reused else DEAD) + '\n')

    @rule(data=st.data())
    def the_server_unsticks_a_box(self, data):
        if self.db.stuck:
            self.db.stuck.discard(data.draw(st.sampled_from(sorted(self.db.stuck))))

    @rule(fail_at=st.one_of(st.none(), st.integers(1, 12)))
    def sweep(self, fail_at):
        recs = {i: self._pid(i) for i in os.listdir(self.d) if i.startswith('sbx_') and '.' not in i}
        before = dict(self.db.state)
        self.db.ls_calls, self.db.ls_fail_at = 0, fail_at
        try:
            out = js.sweep_probes(self.root, self.db, sleep=lambda s: None)
        except RuntimeError:
            assert fail_at == 1   # only the first listing may stop the pass, and then it touches nothing
            assert {i: self._pid(i) for i in os.listdir(self.d) if i.startswith('sbx_') and '.' not in i} == recs
            assert self.db.state == before
            return
        finally:
            self.db.ls_fail_at = None
        seen = out['archived'] + out['leaked'] + out['dropped']
        assert len(seen) == len(set(seen)), out                             # each box ends in one place
        for i, pid in recs.items():
            if pid == ALIVE:   # a REUSED pid is a dead script
                assert i not in seen and os.path.exists(self._rec(i)), i   # a running script's box is never touched
                continue
            assert i in seen, (i, out)                                     # never skipped
            if i in out['archived']:
                assert self.db.state[i] == 'archived' and not os.path.exists(self._rec(i))
            elif i in out['leaked']:
                assert os.path.exists(self._rec(i))                        # LEAK stays recorded for the next sweep
            else:
                assert before[i] != 'running' and not os.path.exists(self._rec(i))   # dropped only when not live
        for i in out['archived'] + out['leaked']:
            if self.db.audit[i] != 'ok':
                assert i in out['unaudited'], (i, out)
        assert set(out['unaudited']) <= set(out['archived'] + out['leaked'])
        if out['archived'] or out['leaked'] or out['unaudited']:
            log = open(os.path.join(self.d, 'sweep.log')).read()
            assert all(i in log for i in out['archived'] + out['leaked'] + out['unaudited'])

    @invariant()
    def a_live_box_never_loses_its_record(self):
        if not hasattr(self, 'db'):
            return
        for i, s in self.db.state.items():
            if s == 'running':
                assert os.path.exists(self._rec(i)), i


TestProbeSweep = ProbeSweep.TestCase
