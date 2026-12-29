"""decoy_proof.sh leaves two things on the host while it runs: a sink listening on the host address and a temporary
firewall rule that lets the box user reach it. Whole-tree review of 68e7c96: only its EXIT trap removed them, so a SIGKILLed
run (the r2 live run was one) left the rule, and the sink if it had started, and no job preflight could see either. The
script now records both in ~/scratch/_probes/decoy_<pid> before making them, job_sweep removes them once the script is
gone, and the listener check flags any listener on the host address but the gateway's."""
import os
import re
import signal
import subprocess
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))
from scripts.lid import job_sweep as js  # noqa: E402
from scripts.lid import loopback_listeners as ll  # noqa: E402

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))
DECOY = open(os.path.join(ROOT, 'scripts', 'lid', 'decoy_proof.sh')).read()
SPEC = 'EPI_STACK_OUTPUT -d 10.0.0.5/32 -p tcp -m owner --uid-owner 1000 -m tcp --dport 18777 -j RETURN'


class Iptables:
    """A stand-in for `sudo -n iptables -w -S|-D EPI_STACK_OUTPUT`: the chain's rules, and whether -D sticks."""
    def __init__(self, rules, deletes=True, lists=True):
        self.rules, self.deletes, self.lists, self.calls = list(rules), deletes, lists, []

    def __call__(self, argv, **k):
        self.calls.append(argv)
        assert argv[:4] == ['sudo', '-n', 'iptables', '-w'], argv
        if argv[4] == '-S':
            out = '-N EPI_STACK_OUTPUT\n' + ''.join('-A ' + r + '\n' for r in self.rules)
            return subprocess.CompletedProcess(argv, 0 if self.lists else 1, out if self.lists else '', '')
        assert argv[4] == '-D'
        r = ' '.join(argv[5:])
        if self.deletes and r in self.rules:
            self.rules.remove(r)
        return subprocess.CompletedProcess(argv, 0, '', '')


def _record(scratch, pid, start=None, extra='dir /h/scratch/decoy-1\nrule 10.0.0.5 1000 18777\n'):
    d = scratch / '_probes'
    d.mkdir(parents=True, exist_ok=True)
    (d / f'decoy_{pid}').write_text(f'{pid} decoy_proof.sh' + (f' {start}' if start else '') + '\n' + extra)
    return d / f'decoy_{pid}'


def _proc(tmp_path, procs):
    p = tmp_path / 'proc'
    p.mkdir()
    for pid, argv in procs.items():
        (p / str(pid)).mkdir(parents=True)
        (p / str(pid) / 'cmdline').write_bytes(b'\0'.join(a.encode() for a in argv) + b'\0')
    return p


def _sweep(tmp_path, ipt, procs=None):
    killed = []
    out = js.sweep_decoys(str(tmp_path / 'scratch'), run=ipt, kill=lambda pid, sig: killed.append((pid, sig)),
                          proc=str(_proc(tmp_path, procs or {})))
    return out, killed


def test_a_dead_decoys_sink_is_stopped_and_its_rule_deleted(tmp_path):
    rec = _record(tmp_path / 'scratch', 999999999)
    ipt = Iptables(['EPI_STACK_OUTPUT -m conntrack --ctstate RELATED,ESTABLISHED -j RETURN', SPEC, SPEC])
    out, killed = _sweep(tmp_path, ipt, {41: ['python3', '/h/scratch/decoy-1/sink.py', 'o', '10.0.0.5', '18777'],
                                         42: ['python3', '/h/scratch/decoy-2/sink.py'], 43: ['bash', 'x']})
    assert out == {'cleared': ['decoy_999999999'], 'left': []}
    assert killed == [(41, signal.SIGTERM)]
    assert SPEC not in ipt.rules and len(ipt.rules) == 1   # both copies deleted, nothing else touched
    assert not rec.exists()
    assert 'decoy_999999999' in (tmp_path / 'scratch' / '_probes' / 'sweep.log').read_text()


def test_a_running_decoy_is_left_alone(tmp_path):
    rec = _record(tmp_path / 'scratch', os.getpid())
    ipt = Iptables([SPEC])
    out, killed = _sweep(tmp_path, ipt)
    assert out == {'cleared': [], 'left': []} and not killed and ipt.calls == [] and rec.exists()


@pytest.mark.parametrize('how', [{'deletes': False}, {'lists': False}])
def test_a_rule_that_cannot_be_confirmed_gone_stays_recorded_and_is_reported(tmp_path, how):
    rec = _record(tmp_path / 'scratch', 999999999)
    out, _ = _sweep(tmp_path, Iptables([SPEC], **how))
    assert out['left'] == ['decoy_999999999'] and rec.exists(), out
    assert 'left recorded' in (tmp_path / 'scratch' / '_probes' / 'sweep.log').read_text()


def test_a_malformed_rule_line_is_never_run_and_is_reported(tmp_path):
    rec = _record(tmp_path / 'scratch', 999999999, extra='rule 10.0.0.5 1000 18777 -j ACCEPT\n')
    ipt = Iptables([SPEC])
    out, _ = _sweep(tmp_path, ipt)
    assert out['left'] == ['decoy_999999999'] and rec.exists() and ipt.calls == []


def test_main_reports_and_fails_on_a_decoy_leftover(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv('HOME', str(tmp_path))
    (tmp_path / 'scratch').mkdir()
    monkeypatch.setattr(js, 'sweep', lambda *a, **k: {})
    monkeypatch.setattr(js, 'sweep_probes', lambda *a, **k: {'archived': [], 'leaked': [], 'dropped': [], 'unaudited': []})
    monkeypatch.setattr(js, 'sweep_decoys', lambda *a, **k: {'cleared': [], 'left': ['decoy_7']})
    assert js.main() == 1 and 'decoy_7' in capsys.readouterr().out
    monkeypatch.setattr(js, 'sweep_decoys', lambda *a, **k: {'cleared': ['decoy_7'], 'left': []})
    assert js.main() == 0


def test_the_decoy_records_its_leftovers_before_making_them_and_drops_the_record_only_once_they_are_gone():
    rule = re.search(r'^RULE=\((.*)\)$', DECOY, re.M).group(1)
    assert rule.replace('$IP', '10.0.0.5').replace('$(id -u)', '1000').replace('$PORT', '18777') == SPEC == \
        js.DECOY_RULE.format(ip='10.0.0.5', uid='1000', port='18777')   # one rule, as the sweep rebuilds it
    rec = DECOY.index('probe_reg "decoy_$$"')
    assert re.search(r"printf 'dir %s\\nrule %s %s %s\\n' \"\$W\" \"\$IP\" \"\$\(id -u\)\" \"\$PORT\"", DECOY[rec:])
    assert rec < DECOY.index('python3 $W/sink.py') and rec < DECOY.index('sudo iptables -w -I EPI_STACK_OUTPUT')
    cleanup = DECOY[DECOY.index('cleanup(){'):DECOY.index('trap cleanup EXIT')]
    assert cleanup.index('kill "$sink"') < cleanup.index('probe_unreg "decoy_$$"')
    assert re.search(r'iptables -w -C "\$\{RULE\[@\]\}" 2>/dev/null; then [^\n]*STILL PRESENT[^\n]*; else [^\n]*probe_unreg "decoy_\$\$"', cleanup)


# the listener check: any listener on the host address but the gateway's port is flagged, whoever owns it
def test_a_listener_on_the_host_address_other_than_the_gateway_is_flagged():
    gw = 'LISTEN 0 4096 10.0.0.5:18800 0.0.0.0:* users:(("agentgateway",pid=9,fd=9))\n'
    sink = 'LISTEN 0 5 10.0.0.5:18777 0.0.0.0:* users:(("python3",pid=2,fd=3))\n'
    low = 'LISTEN 0 5 10.0.0.5:80 0.0.0.0:* users:(("thv",pid=2,fd=3))\n'
    assert ll.odd(gw, '10.0.0.5', '18800') == []
    assert ll.odd(gw + sink, '10.0.0.5', '18800') == ['10.0.0.5:18777 python3 (on the host address)']
    assert ll.odd(low, '10.0.0.5', '18800')
    assert ll.odd(gw, '10.0.0.5', '') == ['10.0.0.5:18800 agentgateway (on the host address)']   # no gateway: none allowed
    assert ll.odd(sink) == []   # without the host address, as before


def test_every_listener_check_passes_the_host_address_and_the_gateway_port():
    src = lambda *p: open(os.path.join(ROOT, *p)).read()
    assert 'loopback_listeners.py" "$HIP" "$HGWP" < "$W/listeners.txt")' in src('scripts', 'monitor', 'disco_job.sh')
    assert 'loopback_listeners.py" "$HIP" "$HGWP" < "$W/listeners.txt")' in src('scripts', 'monitor', 'disco_fan_lib', 'worker.sh')
    assert 'loopback_listeners.py" "$IP" "$GWP")' in src('scripts', 'lid', 'stack_test.sh')
