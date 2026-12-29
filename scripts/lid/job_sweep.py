"""Close jobs whose worker died without writing `== done` (a host reboot, an OOM kill, a SIGKILL), on the build box.

A job is ~/scratch/<job>/ with job/worker.sh and logs/run.log (disco_job.sh and disco_fan.sh both lay it out so). It is an
orphan when its log has no `== done` line, no running process has its job/worker.sh on the command line, and the log has
not been written for MIN_AGE_S (a job just launched may not have its worker yet). For each orphan this:
  - stops what runs in each live box, then audits it into out/audit.txt: with the job's own audit.py (Claude jobs), or for a
    fan job by requiring every exchange to have been refused (fan_audit_lines); an audit that cannot be read, or that
    cannot be judged in full, is logged as a VIOLATION (as the worker itself does), as is a box of a job of neither kind;
  - archives each live box and confirms it (RM_TRIES tries); a box that will not archive is logged as LEAK;
  - closes the log: `== <stage> exit 99 (worker gone ...)`, then `== done FAILED at <stage> (worker gone) HH:MM:SS`
    (Claude jobs) or `== done FAIL (worker gone)` (fan jobs), the forms boxwatch and the soak read.
A job that wrote `== done` but still owns a live box (its own cleanup failed) has the box archived and a LEAK line added.
It never closes a log on a guess: if the box listing cannot be read (or has no sandboxes list), it stops before touching
anything. A failure while closing one job (an rm timeout) is logged in that job, its unconfirmed boxes as LEAK, and the
sweep goes on to the next.
A second, independent pass (sweep_probes) archives boxes that lid's check scripts recorded in ~/scratch/_probes and whose
script is gone; a third (sweep_decoys) stops a dead decoy_proof.sh's host sink and deletes its temporary firewall rule.
No pass failing skips another, and the run exits 1.
Run by job-sweep.timer (a user unit of the box user) at boot and every 5 minutes; stack_up.sh installs it.
"""
import json
import os
import re
import signal
import subprocess
import sys
import time

MIN_AGE_S = 120
RM_TRIES = 6
DONE = re.compile(r'^== done', re.M)
LOG_BOX = re.compile(r'^-- (?:shard \d+ )?box (sbx_\w+)', re.M)
STAGE = re.compile(r'^== (\w+) \d\d:\d\d:\d\d$', re.M)
GONE = ('archived', 'deleted', 'gone')


def processes(proc='/proc'):
    out = []
    for p in sorted(os.listdir(proc)):
        if not p.isdigit():
            continue
        try:
            raw = open(os.path.join(proc, p, 'cmdline'), 'rb').read()
        except OSError:
            continue
        if raw:
            out.append(raw.replace(b'\0', b' ').decode('utf-8', 'replace').strip())
    return out


def orphans(scratch, procs, now, unreadable=None):
    found = []
    for name in sorted(os.listdir(scratch)):
        d = os.path.join(scratch, name)
        worker, log = os.path.join(d, 'job', 'worker.sh'), os.path.join(d, 'logs', 'run.log')
        if not (os.path.isfile(worker) and os.path.isfile(log)):
            continue
        try:
            if DONE.search(open(log, errors='replace').read()):
                continue
        except OSError:
            if unreadable is not None:
                unreadable.append(name)   # never closed on a guess, but reported every sweep
            continue
        if now - os.path.getmtime(log) < MIN_AGE_S:
            continue
        if any(worker in p.split() for p in procs):
            continue
        found.append(name)
    return found


def _state(b):
    return (b.get('runtime') or {}).get('state')


def fan_box(job, name):
    """A fan box is named exactly <job>-<HHMMSS>-<6 hex>-<shard> (disco_fan_lib/worker.sh); a prefix match would also
    claim the boxes of a job whose name starts with this one's (`mut` and `mut-2`)."""
    return re.fullmatch(re.escape(job) + r'-\d{6}-[0-9a-f]{6}-\d+', name or '') is not None


def boxes_of(job, jobdir, log, listing):
    boxes = listing.get('sandboxes') or []
    state = {b.get('id'): _state(b) for b in boxes}
    ids = {i for i in LOG_BOX.findall(log) if state.get(i) not in GONE}
    for b in boxes:
        if _state(b) in GONE:
            continue
        ld = (((b.get('config') or {}).get('source') or {}).get('localDirectory') or '')
        if ld.startswith(jobdir + '/') or fan_box(job, b.get('displayName') or b.get('name')):
            ids.add(b.get('id'))
    return sorted(ids)


def close_lines(log, fan, leaked, t):
    starts = STAGE.findall(log)
    stage = starts[-1] if starts else 'unknown'
    lines = [f'-- box {i} NOT removed: LEAK' for i in leaked]
    lines.append(f'== {stage} exit 99 (worker gone: host restart or kill; closed by job_sweep)')
    lines.append('== done FAIL (worker gone)' if fan else f'== done FAILED at {stage} (worker gone) {t}')
    return lines


def _violations(i, text):
    """Carry each VIOLATION line of the audit into the job's log (a truncated audit also exits 1: Discobox.audit returns its
    text then, so the real cause is the one recorded)."""
    return [f'VIOLATION in the audit of {i} (job_sweep): {l[len("VIOLATION"):].strip()}'
            for l in (text or '').splitlines() if l.startswith('VIOLATION')]


AUDIT_LIMIT = 1000000
INTERNAL = '.discobox.internal'


def audit_incomplete(a):
    """Why a Discobox audit listing cannot be judged in full (no exchanges list, truncated, pools unavailable), or None."""
    ex = a.get('exchanges') if isinstance(a, dict) else None
    if not isinstance(ex, list):
        return 'no exchanges list'
    if len(ex) >= AUDIT_LIMIT:
        return f'truncated at {AUDIT_LIMIT} exchanges'
    if a.get('unavailablePools'):
        return f"unavailable pools {a['unavailablePools']}"
    return None


def fan_audit_lines(i, a):
    """A fan box's audit, judged without the worker's cutoff (the worker died before it could judge): every exchange must
    have been refused, except Discobox's own pool services, so a box whose deny-by-default failed is a VIOLATION. A
    listing that cannot be judged in full is a VIOLATION too, never a clean audit."""
    why = audit_incomplete(a)
    if why:
        return f'VIOLATION audit of {i} INCOMPLETE ({why})\n'
    ex = a['exchanges']
    open_ =[e for e in ex if not (isinstance(e, dict) and e.get('blocked') is True)
             and not (isinstance(e, dict) and str(e.get('host', '')).split(':')[0].endswith(INTERNAL))]
    if open_:
        seen = [' '.join(str(e.get(k)) if isinstance(e, dict) else repr(e) for k in ('method', 'host', 'status'))
                for e in open_[:5]]
        return f'VIOLATION {len(open_)} exchange(s) NOT refused (deny-by-default broken): {seen}\n'
    return f'-- audit {i}: clean ({len(ex)} exchanges, every one refused or Discobox-internal; judged by job_sweep)\n'


def _audit_box(jobdir, i, db):
    """Stop what runs in the box, then audit it: a Claude job with its own audit.py, a fan job (job.conf SHARDS=) with
    fan_audit. Returns the VIOLATION notes for the job's log; an audit that cannot be read is one."""
    claude = os.path.isfile(os.path.join(jobdir, 'job', 'audit.py'))
    if not (claude or _is_fan(jobdir)):
        return [f'VIOLATION {i} not audited (job type unknown: no audit.py, no SHARDS=)']
    try:
        (db.stop_agent if claude else db.stop_shard)(i)
    except Exception:
        pass
    try:
        return _violations(i, (db.audit if claude else db.fan_audit)(jobdir, i))
    except Exception:
        return [f'VIOLATION audit of {i} could not be read (job_sweep)']


def _is_fan(jobdir):
    try:
        return 'SHARDS=' in open(os.path.join(jobdir, 'job', 'job.conf'), errors='replace').read()
    except OSError:
        return False


def _listing(db):
    d = db.ls()
    if not (isinstance(d, dict) and 'sandboxes' in d and isinstance(d['sandboxes'], (list, type(None)))):
        raise RuntimeError('the box listing has no sandboxes list')
    return d


def _archived(db, i):
    st = next((_state(b) for b in _listing(db).get('sandboxes') or [] if b.get('id') == i), 'gone')
    return st in GONE


def _close(scratch, job, listing, db, sleep, t):
    jobdir = os.path.join(scratch, job)
    logp = os.path.join(jobdir, 'logs', 'run.log')
    try:
        log = open(logp, errors='replace').read()
    except OSError:
        return {'boxes': [], 'leaked': [], 'error': 'run.log unreadable: not closed and not checked'}
    conf = os.path.join(jobdir, 'job', 'job.conf')
    try:
        fan = os.path.isfile(conf) and 'SHARDS=' in open(conf, errors='replace').read()
    except OSError:
        return {'boxes': [], 'leaked': [], 'error': 'job.conf unreadable: not closed'}
    boxes, leaked, notes, error, handled = boxes_of(job, jobdir, log, listing), [], [], None, []
    try:
        for i in boxes:
            notes += _audit_box(jobdir, i, db)
            for _ in range(RM_TRIES):
                db.rm(i)
                sleep(5)
                if _archived(db, i):
                    break
            else:
                leaked.append(i)
            handled.append(i)
    except Exception as e:
        error = str(e) or type(e).__name__
        notes.append(f'-- sweep: {error}')
        leaked += [b for b in boxes if b not in handled and b not in leaked]
    try:
        with open(logp, 'a') as f:
            f.write(''.join(l + '\n' for l in notes + close_lines(log, fan, leaked, t)))
    except OSError as e:
        error = error or f'the log could not be written: {e}'
    out = {'boxes': boxes, 'leaked': leaked}
    if error:
        out['error'] = error
    viol = [n for n in notes if n.startswith('VIOLATION')]
    if viol:
        out['violations'] = viol
    return out


def closed_with_live_boxes(scratch, db, unreadable=None):
    """Jobs whose log has `== done` but that still own a live box: their cleanup failed to archive it, which is a leak.
    The logs are read FIRST and the listing taken after: both drivers archive before writing `== done`, so a box still live
    in a listing taken after the done line was read is really live (a listing from before would race a clean finish)."""
    done = {}
    for name in sorted(os.listdir(scratch)):
        d = os.path.join(scratch, name)
        log = os.path.join(d, 'logs', 'run.log')
        if not (os.path.isfile(os.path.join(d, 'job', 'worker.sh')) and os.path.isfile(log)):
            continue
        try:
            text = open(log, errors='replace').read()
        except OSError:
            if unreadable is not None:
                unreadable.append(name)
            continue
        if DONE.search(text):
            done[name] = (d, set(LOG_BOX.findall(text)))
    if not done:
        return {}
    listing = _listing(db)
    found = {}
    for name, (d, ids) in done.items():
        live = sorted(b.get('id') for b in listing.get('sandboxes') or [] if _state(b) not in GONE and (
            b.get('id') in ids or (((b.get('config') or {}).get('source') or {}).get('localDirectory') or '').startswith(d + '/')
            or fan_box(name, b.get('displayName') or b.get('name'))))
        if live:
            found[name] = live
    return found


def _archive_late(scratch, job, boxes, db, sleep):
    jobdir = os.path.join(scratch, job)
    leaked, notes, error, handled = [], [], None, []
    try:
        for i in boxes:
            notes += _audit_box(jobdir, i, db)
            for _ in range(RM_TRIES):
                db.rm(i)
                sleep(5)
                if _archived(db, i):
                    break
            else:
                leaked.append(i)
            handled.append(i)
    except Exception as e:
        error = str(e) or type(e).__name__
        notes.append(f'-- sweep: {error}')
        leaked += [b for b in boxes if b not in handled and b not in leaked]
    try:
        with open(os.path.join(jobdir, 'logs', 'run.log'), 'a') as f:
            f.write(''.join(l + '\n' for l in notes))
            for i in boxes:
                f.write(f"-- box {i} was still live after == done: LEAK ({'NOT removed' if i in leaked else 'archived by job_sweep'})\n")
    except OSError as e:
        error = error or f'the log could not be written: {e}'
    out = {'boxes': boxes, 'leaked': leaked, 'after_done': True}
    if error:
        out['error'] = error
    viol = [n for n in notes if n.startswith('VIOLATION')]
    if viol:
        out['violations'] = viol
    return out


def _pid_alive(pid):
    return os.path.exists(f'/proc/{pid}') or _kill0(pid)


def _kill0(pid):
    try:
        os.kill(pid, 0)
        return True
    except (OSError, ValueError, OverflowError):
        return False


def _same_process(pid, start):
    """The recorded script still runs: its pid is live and, when the record has one, with the same start time (a record
    outlives a reboot, after which another process can hold the pid)."""
    if start is None:
        return _pid_alive(pid)
    try:
        return open(f'/proc/{pid}/stat').read().rsplit(')', 1)[1].split()[19] == start
    except (OSError, IndexError):
        return False


def sweep_probes(scratch, db, sleep=time.sleep):
    """Archive boxes recorded by check scripts (scratch/_probes/<id>: "<pid> <script> <start time>") whose script is gone. Each box's
    audit is saved to _probes/<id>.audit.json first; an audit that fails, or cannot be judged in full, is reported unaudited
    (the box is archived all the same); a box that will not archive stays recorded and is logged as LEAK."""
    d = os.path.join(scratch, '_probes')
    out = {'archived': [], 'leaked': [], 'dropped': [], 'unaudited': []}
    if not os.path.isdir(d):
        return out
    names = sorted(n for n in os.listdir(d) if re.fullmatch(r'sbx_\w+', n))
    if not names:
        return out
    listing = _listing(db)
    live = {b.get('id') for b in listing.get('sandboxes') or [] if _state(b) not in GONE}
    lines = []
    for i in names:
        try:
            rec = open(os.path.join(d, i)).read().split()
            pid, start = int(rec[0]), (rec[2] if len(rec) > 2 else None)
        except (OSError, ValueError, IndexError):
            pid, start = 0, None
        if pid and _same_process(pid, start):
            continue
        try:   # one box's failure (a listing that breaks mid-confirmation) never skips the others or the log
            if i not in live:
                out['dropped'].append(i)
                os.remove(os.path.join(d, i))
                continue
            saved = os.path.join(d, i + '.audit.json')
            try:
                db.save_audit(saved, i)
                with open(saved) as f:
                    why = audit_incomplete(json.load(f))
            except Exception as e:
                why = f'could not be read ({str(e) or type(e).__name__})'
            if why:
                out['unaudited'].append(i)
                lines.append(f'-- probe box {i}: audit {why}: UNAUDITED (job_sweep)')
            for _ in range(RM_TRIES):
                try:
                    db.rm(i)
                except Exception:
                    pass
                sleep(5)
                if _archived(db, i):
                    out['archived'].append(i)
                    lines.append(f"-- probe box {i}: its script is gone; {'archived UNAUDITED' if why else 'audited and archived'} (job_sweep)")
                    os.remove(os.path.join(d, i))
                    break
            else:
                out['leaked'].append(i)
                lines.append(f'-- probe box {i}: its script is gone and it will not archive: LEAK (job_sweep)')
        except Exception as e:
            err = str(e) or type(e).__name__
            if i in out['archived'] or i in out['dropped']:
                lines.append(f'-- probe box {i}: its record could not be removed ({err}); the next sweep drops it (job_sweep)')
            else:
                out['leaked'].append(i)
                lines.append(f'-- probe box {i}: not confirmed archived ({err}): LEAK, left recorded (job_sweep)')
    if lines:
        with open(os.path.join(d, 'sweep.log'), 'a') as f:
            f.write(''.join(time.strftime('%FT%TZ ', time.gmtime()) + l + '\n' for l in lines))
    return out


# decoy_proof.sh's temporary rule, as the script inserts it and `iptables -S` lists it.
DECOY_RULE = 'EPI_STACK_OUTPUT -d {ip}/32 -p tcp -m owner --uid-owner {uid} -m tcp --dport {port} -j RETURN'


def sweep_decoys(scratch, run=subprocess.run, kill=os.kill, proc='/proc'):
    """Remove what a dead decoy_proof.sh left on the host. It records, in _probes/decoy_<pid>, "<pid> <script> <start time>",
    then "dir <its run dir>" and "rule <ip> <uid> <port>", before it starts its sink (on the host address) or inserts its
    temporary firewall rule; its own cleanup drops the record. Once the script is gone, its sink (python3 <dir>/sink.py) is
    stopped and every copy of the rule deleted, confirmed from the chain's listing; a record whose rule cannot be confirmed
    gone, or that cannot be read, stays and is reported as left."""
    d = os.path.join(scratch, '_probes')
    out = {'cleared': [], 'left': []}
    if not os.path.isdir(d):
        return out
    lines = []
    for n in sorted(x for x in os.listdir(d) if re.fullmatch(r'decoy_\d+', x)):
        p = os.path.join(d, n)
        try:
            rec = open(p).read().splitlines()
            head = rec[0].split()
            pid, start = int(head[0]), (head[2] if len(head) > 2 else None)
            if _same_process(pid, start):
                continue
            f = dict(l.split(' ', 1) for l in rec[1:] if ' ' in l)
            why = None
            if 'dir' in f:
                sink = os.path.join(f['dir'], 'sink.py').encode()
                for q in (x for x in os.listdir(proc) if x.isdigit()):
                    try:
                        argv = open(os.path.join(proc, q, 'cmdline'), 'rb').read().split(b'\0')
                    except OSError:
                        continue
                    if len(argv) > 1 and argv[1] == sink:
                        try:
                            kill(int(q), signal.SIGTERM)
                        except ProcessLookupError:
                            pass
            if 'rule' in f:
                m = re.fullmatch(r'(\d{1,3}(?:\.\d{1,3}){3}) (\d+) (\d+)', f['rule'].strip())
                if not m:
                    why = 'its rule line is not an address, a uid and a port'
                else:
                    spec = DECOY_RULE.format(ip=m[1], uid=m[2], port=m[3])
                    for _ in range(RM_TRIES):
                        ls = run(['sudo', '-n', 'iptables', '-w', '-S', 'EPI_STACK_OUTPUT'], capture_output=True, text=True, timeout=60)
                        if ls.returncode != 0:
                            why = 'the firewall chain could not be listed'
                            break
                        if '-A ' + spec not in ls.stdout.splitlines():
                            break
                        run(['sudo', '-n', 'iptables', '-w', '-D', *spec.split()], capture_output=True, text=True, timeout=60)
                    else:
                        why = 'its temporary rule will not delete'
        except Exception as e:
            why = f'its record could not be handled ({str(e) or type(e).__name__})'
        if why:
            out['left'].append(n)
            lines.append(f'-- {n}: its script is gone; {why}: left recorded (job_sweep)')
        else:
            os.remove(p)
            out['cleared'].append(n)
            lines.append(f'-- {n}: its script is gone; its sink sent TERM and its temporary rule removed (job_sweep)')
    if lines:
        with open(os.path.join(d, 'sweep.log'), 'a') as fh:
            fh.write(''.join(time.strftime('%FT%TZ ', time.gmtime()) + l + '\n' for l in lines))
    return out


def sweep(scratch, procs, now, db, sleep=time.sleep, t=None):
    t = t or time.strftime('%H:%M:%S', time.gmtime())
    listing = _listing(db)
    unreadable = []
    out = {job: _close(scratch, job, listing, db, sleep, t) for job in orphans(scratch, procs, now, unreadable)}
    try:
        for job, boxes in closed_with_live_boxes(scratch, db, unreadable).items():
            if job not in out:
                out[job] = _archive_late(scratch, job, boxes, db, sleep)
    except Exception as e:
        out['_late'] = {'error': str(e) or type(e).__name__}
    for name in unreadable:
        out.setdefault(name, {'boxes': [], 'leaked': [], 'error': 'run.log unreadable: not closed and not checked'})
    return out


class Discobox:
    def __init__(self, exe):
        self.exe = exe

    def _run(self, args, timeout):
        return subprocess.run([self.exe, '--auto-start-server=false', *args], capture_output=True, text=True, timeout=timeout)

    def ls(self):
        r = self._run(['ls', '-o', 'json'], 300)
        if r.returncode != 0:
            raise RuntimeError('discobox ls failed: ' + r.stderr.strip()[:200])
        return json.loads(r.stdout)

    def rm(self, i):
        self._run(['rm', i], 600)

    def stop_agent(self, i):
        self._run(['shell', i, '--', 'sudo', '-n', 'systemctl', 'stop', 'job-agent'], 60)

    def save_audit(self, path, i):
        r = self._run(['admin', 'audit', 'http', '--discobox', i, '--limit', str(AUDIT_LIMIT), '-o', 'json'], 600)
        if r.returncode != 0:
            raise RuntimeError('discobox audit failed')
        with open(path, 'w') as f:
            f.write(r.stdout)

    def stop_shard(self, i):
        self._run(['shell', i, '--', 'systemctl', 'stop', 'fan-shard'], 60)

    def fan_audit(self, jobdir, i):
        r = self._run(['admin', 'audit', 'http', '--discobox', i, '--limit', str(AUDIT_LIMIT), '-o', 'json'], 600)
        if r.returncode != 0:
            raise RuntimeError('discobox audit failed')
        text = fan_audit_lines(i, json.loads(r.stdout))
        with open(os.path.join(jobdir, 'out', 'audit.txt'), 'a') as f:
            f.write(f'box {i} (audited by job_sweep)\n' + text)
        return text

    def audit(self, jobdir, i):
        r = subprocess.run([sys.executable, '-I', os.path.join(jobdir, 'job', 'audit.py'), i, os.path.join(jobdir, 'out')],
                           capture_output=True, text=True, timeout=600)
        with open(os.path.join(jobdir, 'out', 'audit.txt'), 'a') as f:
            f.write(f'box {i} (audited by job_sweep)\n' + r.stdout)
        if r.returncode != 0 and not any(l.startswith('VIOLATION') for l in r.stdout.splitlines()):
            raise RuntimeError('audit failed')
        if r.returncode != 0:   # it printed its VIOLATION(s), then failed: both are recorded, never a finished audit
            return r.stdout + f'\nVIOLATION audit exited {r.returncode}\n'
        return r.stdout


def main():
    home = os.path.expanduser('~')
    scratch = os.path.join(home, 'scratch')
    if not os.path.isdir(scratch):
        return 0
    db = Discobox(os.path.join(home, '.local', 'bin', 'discobox'))
    stopped = False   # the job pass and the probe pass are independent: one failing never skips the other
    try:
        done = sweep(scratch, processes(), time.time(), db)
    except Exception as e:
        print(f'job_sweep: stopped before closing anything: {e}')
        done, stopped = {}, True
    try:
        probes = sweep_probes(scratch, db)
    except Exception as e:
        probes = {'archived': [], 'leaked': [], 'dropped': [], 'unaudited': [], 'error': str(e) or type(e).__name__}
    try:
        decoys = sweep_decoys(scratch)
    except Exception as e:
        decoys = {'cleared': [], 'left': [], 'error': str(e) or type(e).__name__}
    for k in ('archived', 'leaked', 'unaudited'):
        if probes.get(k):
            print(f"job_sweep: probe boxes {k}: {probes[k]}")
    if probes.get('error'):
        print(f"job_sweep: probe-box check stopped: {probes['error']}")
    for k in ('cleared', 'left'):
        if decoys.get(k):
            print(f"job_sweep: decoy leftovers {k}: {decoys[k]}")
    if decoys.get('error'):
        print(f"job_sweep: decoy-leftover check stopped: {decoys['error']}")
    for job, r in done.items():
        if job == '_late':
            print(f"job_sweep: late-leak check stopped: {r['error']}")
            continue
        if 'not closed' in (r.get('error') or ''):
            print(f"job_sweep: {job}: {r['error']}")
            continue
        print(f"job_sweep: closed {job}: boxes {r['boxes']} leaked {r['leaked']}" + (f" error {r['error']}" if r.get('error') else ''))
        for v in r.get('violations') or []:
            print(f'job_sweep: {job}: {v}')
    return 1 if stopped or decoys.get('left') or decoys.get('error') or probes.get('leaked') or probes.get('unaudited') or probes.get('error') or any(
        r.get('leaked') or r.get('error') or r.get('violations') for r in done.values()) else 0


if __name__ == '__main__':
    sys.exit(main())
