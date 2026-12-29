"""disco_job.sh run from the desk against a stand-in lid_run.sh: what it would ship to the build box, and the agent script
the worker writes into the box, run against a stand-in `claude` that records its arguments."""
import base64
import io
import json
import os
import re
import shutil
import subprocess
import tarfile

import pytest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))
JOB = os.path.join(ROOT, 'scripts', 'monitor', 'disco_job.sh')


def _launch(tmp_path, prompt_text='do the task\n', *args, env=None):
    """Run disco_job.sh in a copy of the tree whose lid_run.sh only records its command; return (process, shipped job dir)."""
    r = tmp_path / 'repo'
    shutil.copytree(os.path.join(ROOT, 'scripts'), r / 'scripts', ignore=shutil.ignore_patterns('__pycache__'))
    (r / 'stack').mkdir()
    shutil.copy(os.path.join(ROOT, 'stack', 'stack.yaml'), r / 'stack' / 'stack.yaml')
    shutil.copy(os.path.join(ROOT, 'stack', 'site.example.yaml'), r / 'stack' / 'site.yaml')
    (r / 'scripts' / 'lid_run.sh').write_text(f'printf %s "$1" > {tmp_path}/cmd\necho started\n')
    (tmp_path / 'prompt.md').write_text(prompt_text)
    p = subprocess.run(['bash', str(r / 'scripts' / 'monitor' / 'disco_job.sh'), 'j1', 'https://example.com/x.git', 'main',
                        str(tmp_path / 'prompt.md'), *args], capture_output=True, text=True, timeout=120,
                       env=dict(os.environ, **(env or {})))
    job = tmp_path / 'shipped'
    if (tmp_path / 'cmd').exists():
        b = re.search(r'echo (\S+) \| base64 -d', (tmp_path / 'cmd').read_text()).group(1)
        job.mkdir()
        with tarfile.open(fileobj=io.BytesIO(base64.b64decode(b))) as t:
            t.extractall(job, filter='data')
    return p, job


def _request(job, tmp_path):
    """The box request the worker's req.py would send (it runs from the job's source tree)."""
    src = tmp_path / 'src'
    src.mkdir(exist_ok=True)
    r = subprocess.run(['python3', '-I', str(job / 'req.py')], cwd=src, capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)


def _agent_sh():
    s = open(JOB).read()
    a = s[s.index("cat > /tmp/job/agent.sh <<'A'\n") + len("cat > /tmp/job/agent.sh <<'A'\n"):]
    return a[:a.index('\nA\n') + 1]


def _run_agent(tmp_path, env_lines, done_on_first=True, inline=''):
    """Run the in-box agent script with /tmp/job moved under tmp_path, a stand-in claude and an instant sleep. `inline` is
    the agent script's second argument, as the worker passes --inline-prompt."""
    jd = tmp_path / 'job'
    jd.mkdir()
    (jd / 'PROMPT.md').write_text('line one\n$(touch /nope) "quoted" `x`\n\nlast line\n')
    (jd / 'env.sh').write_text(env_lines)
    (jd / 'agent.sh').write_text(_agent_sh().replace('/tmp/job', str(jd)))
    b = tmp_path / 'bin'
    b.mkdir()
    # Each call's argv, NUL-separated, one file per call; the first call writes DONE (or not, to reach the nudge).
    (b / 'claude').write_text('#!/bin/bash\nn=$(ls %s/call.* 2>/dev/null | wc -l)\nprintf "%%s\\0" "$@" > %s/call.$n\n%s'
                              % (jd, jd, f'touch {jd}/DONE\n' if done_on_first else ''))
    (b / 'sleep').write_text('#!/bin/sh\n:\n')
    for f in ('claude', 'sleep'):
        (b / f).chmod(0o755)
    (tmp_path / 'home').mkdir()
    r = subprocess.run(['bash', str(jd / 'agent.sh'), str(tmp_path), inline], capture_output=True, text=True, timeout=60,
                       env=dict(os.environ, PATH=f'{b}:/usr/bin:/bin', HOME=str(tmp_path / 'home')))
    calls = sorted(jd.glob('call.*'))
    return r, [c.read_bytes().decode().split('\0')[:-1] for c in calls]


# --inline-prompt: a headless job whose request must carry the prompt text itself (a plugin that accepts its owner's
# acknowledgment only in the request) runs its first pass with the whole PROMPT.md as the request.
def test_inline_prompt_is_off_by_default(tmp_path):
    r, calls = _run_agent(tmp_path, '')
    assert r.returncode == 0, r.stderr
    assert calls[0][:2] == ['-p', 'Read /tmp/job/PROMPT.md and follow it exactly.'.replace('/tmp/job', str(tmp_path / 'job'))]


def test_inline_prompt_sends_the_prompt_text_as_the_request(tmp_path):
    r, calls = _run_agent(tmp_path, '', done_on_first=False, inline='1')
    assert r.returncode == 0, r.stderr
    assert calls[0][:2] == ['-p', 'line one\n$(touch /nope) "quoted" `x`\n\nlast line']   # verbatim, never expanded
    assert not os.path.exists('/nope')
    # the --continue nudge is unchanged
    assert calls[1][:3] == ['-p', '--continue', 'You stopped before finishing. Complete the task in '
                            f'{tmp_path / "job"}/PROMPT.md, including REPORT.md and DONE.']


# Inline mode skips the launch checks on the prompt only when the flag set it: an EPI_INLINE_PROMPT in the box's env
# (once the flag's carrier, reachable by --env) no longer turns it on.
def test_the_box_env_does_not_turn_inline_mode_on(tmp_path):
    r, calls = _run_agent(tmp_path, 'declare -x EPI_INLINE_PROMPT="1"\n')
    assert r.returncode == 0, r.stderr
    assert calls[0][:2] == ['-p', f'Read {tmp_path / "job"}/PROMPT.md and follow it exactly.']


def test_the_inline_prompt_flag_goes_in_job_conf_not_the_box_env(tmp_path):
    p, job = _launch(tmp_path, 'x\n', '--inline-prompt')
    assert p.returncode == 0, p.stderr
    assert 'INLINE=1\n' in (job / 'job.conf').read_text()
    assert not any(e.startswith('EPI_') for e in _request(job, tmp_path)['env'])
    off = tmp_path / 'off'
    off.mkdir()
    p, job = _launch(off, 'x\n')
    assert p.returncode == 0, p.stderr
    assert "INLINE=''\n" in (job / 'job.conf').read_text()
    # the worker hands the flag to the agent script as its second argument
    s = open(JOB).read()
    assert 'inbox bash -s "$INLINE" <<\'RUN\'' in s and '/tmp/job/agent.sh "$PWD" "$1"' in s


# --env EPI_INLINE_PROMPT=1 turned inline mode on with none of the launch checks on the prompt. EPI_* names are lid's own
# switches: --env takes only EPI_PLUGIN_DIR of them.
@pytest.mark.parametrize('name', ['EPI_INLINE_PROMPT', 'epi_inline_prompt', 'EPI_OTHER'])
def test_env_refuses_lids_own_switches(tmp_path, name):
    p, _ = _launch(tmp_path, 'x\n', '--env', f'{name}=1')
    assert p.returncode == 2 and name in p.stderr and not (tmp_path / 'cmd').exists(), p.stderr


def test_env_takes_the_plugin_dir(tmp_path):
    p, job = _launch(tmp_path, 'x\n', '--env', 'EPI_PLUGIN_DIR=plugins/x')
    assert p.returncode == 0, p.stderr
    assert 'EPI_PLUGIN_DIR=plugins/x' in _request(job, tmp_path)['env']


@pytest.mark.parametrize('size, refused', [(100 * 1024, False), (100 * 1024 + 1, True)])
def test_an_inline_prompt_over_100_kb_is_refused_before_anything_is_shipped(tmp_path, size, refused):
    p, job = _launch(tmp_path, 'x' * size, '--inline-prompt')
    if refused:
        assert p.returncode == 2 and '100 KB' in p.stderr and not (tmp_path / 'cmd').exists(), p.stderr
    else:
        assert p.returncode == 0, p.stderr


# Desk review of 3156b26..61fc8d2: an inline prompt starting with '-' (front matter, a list item) would reach claude's
# option parser as a flag, not as the request.
@pytest.mark.parametrize('text, refused', [('---\ntitle: x\n', True), ('- do X\n', True), ('do X - now\n', False)])
def test_an_inline_prompt_starting_with_a_dash_is_refused_at_launch(tmp_path, text, refused):
    p, _ = _launch(tmp_path, text, '--inline-prompt')
    if refused:
        assert p.returncode == 2 and "starts with '-'" in p.stderr and not (tmp_path / 'cmd').exists(), p.stderr
    else:
        assert p.returncode == 0, p.stderr
    off = tmp_path / 'off'
    off.mkdir()
    assert _launch(off, text)[0].returncode == 0   # without the flag the text is only read from the file


# A NUL first byte got past the leading-'-' check: $(head -c 1) and "$(cat PROMPT.md)" both drop NULs, so "\0--x" reached
# claude as "--x". A NUL has no place in a request: an inline prompt with one anywhere is refused.
@pytest.mark.parametrize('text', ['\0--help\n', 'do X\0 then Y\n', 'do X\n\0'])
def test_an_inline_prompt_with_a_nul_is_refused_at_launch(tmp_path, text):
    p, _ = _launch(tmp_path, text, '--inline-prompt')
    assert p.returncode == 2 and 'NUL' in p.stderr and not (tmp_path / 'cmd').exists(), p.stderr


# A leading zero made bash read --timeout-min as octal: 090 gave no limit at all (an arithmetic error), 0180 gave 120.
# Minutes are 1-9999 with no leading zero, as disco_fan.sh takes them.
@pytest.mark.parametrize('m, ok', [('90', True), ('1', True), ('9999', True), ('090', False), ('0180', False), ('0', False),
                                   ('10000', False), ('', False), ('1e3', False)])
def test_timeout_minutes_are_decimal(tmp_path, m, ok):
    p, job = _launch(tmp_path, 'x\n', '--timeout-min', m)
    if ok:
        assert p.returncode == 0 and f'TMIN={m}\n' in (job / 'job.conf').read_text(), p.stderr
    else:
        assert p.returncode == 2 and '--timeout-min' in p.stderr and not (tmp_path / 'cmd').exists(), p.stderr


# Whole-tree review of 68e7c96: job.conf carried --env values through `printf %q`, which writes $'...' for non-ASCII text
# (in a C locale) that req.py's shlex.split cannot read: the value was mangled or the request failed.
@pytest.mark.parametrize('locale', ['C', 'C.UTF-8'])
@pytest.mark.parametrize('value', ['café', 'a b "c" $(x) `y`', "it's naïve", '', 'tab\\t, not a tab'])
def test_an_env_value_reaches_the_box_request_unchanged(tmp_path, value, locale):
    p, job = _launch(tmp_path, 'x\n', '--env', f'NOTE={value}', '--env', 'OTHER=2', env={'LC_ALL': locale})
    assert p.returncode == 0, p.stderr
    env = _request(job, tmp_path)['env']
    assert env[-2:] == [f'NOTE={value}', 'OTHER=2'], env


def test_the_worker_refuses_when_the_box_request_cannot_be_built():
    s = open(JOB).read()
    assert 'python3 "$J/req.py" > "$W/req.json" || die 7 "the box request could not be built' in s
