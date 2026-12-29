"""Row a of the gate: each critical guard, removed, must turn its test RED.

For every mutation: copy the tree to a temp dir, apply the one change (the pattern must be found exactly once), run the
named tests, and expect FAILURE. The unmutated tree must PASS the same tests first. Prints one line per check and exits
non-zero if any guard's removal goes unnoticed. Usage: python3 tests/red/red_checks.py (from the repo root).
"""
import os
import shutil
import subprocess
import sys
import tempfile

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..'))
RL = 'scripts/lid/route_lock.py'
SU = 'scripts/monitor/disco_fan_lib/safe_untar.py'
LC = 'scripts/monitor/disco_fan_lib/lockcheck.py'
WK = 'scripts/monitor/disco_fan_lib/worker.sh'
T_RL, T_SU, T_FAN, T_RM, T_IP = 'tests/test_route_lock.py', 'tests/test_safe_untar.py', 'scripts/lid/fan_tests/test_fan_lib.py', 'tests/test_rm_box.py', 'tests/test_inprocess.py'
JS, T_PB, T_PP, T_CM = 'scripts/lid/job_sweep.py', 'tests/test_probe_boxes.py', 'tests/test_probe_sweep_property.py', 'tests/test_claude_credential_mode.py'
T_DL = 'tests/test_decoy_leftovers.py'

MUTATIONS = [  # (id, file, old, new, tests that must go red)
    ('route-host-exact', RL, "if sorted(r.get('hosts') or []) != EXACT:", "if False:", [T_RL]),
    ('route-needs-binding', RL, "    if not mine:\n        return 'the secret has no binding'\n", "", [T_RL]),
    ('route-blocked-is-not-open', RL, "opened = [r for r in routes if not r.get('blocked')]", "opened = list(routes)", [T_RL]),
    ('route-binding-checked', RL, "        p = route_problem(b.get('routes'), f'binding {b.get(\"id\")}')\n", "        p = None\n", [T_RL]),
    ('untar-type', SU, ' or not (m.isreg() or m.isdir())', '', [T_SU, T_FAN, T_IP]),
    ('untar-dotdot', SU, '".." in parts or ', '', [T_SU, T_FAN, T_IP]),
    ('untar-absolute', SU, 'm.name.startswith("/") or ', '', [T_SU, T_IP]),
    ('untar-pax', SU, 'if self.type in PAX_TYPES:', 'if False:', [T_SU, T_IP]),
    ('untar-gnu-sparse', SU, 'if self.type == tarfile.GNUTYPE_SPARSE:', 'if False:', [T_SU, T_IP]),
    ('untar-xhdr-cap', SU, 'if not 0 <= self.size <= MAX_XHDR:', 'if False:', [T_SU, T_IP]),
    ('untar-xhdr-chain', SU, 'if depth >= 2:', 'if False:', [T_IP]),
    ('untar-members-clear', SU, 't.members.clear()', 'pass', [T_IP]),
    # whole-tree review 8: the orphaned-job sweep audits fan boxes too, and every exchange there must have been refused
    ('sweep-fan-audit', 'scripts/lid/job_sweep.py', 'if not (claude or _is_fan(jobdir)):', 'if not claude:', ['tests/test_job_sweep.py']),
    ('sweep-fan-open', 'scripts/lid/job_sweep.py', '    if open_:\n', '    if False:\n', ['tests/test_job_sweep.py']),
    ('sweep-unknown-type', 'scripts/lid/job_sweep.py', "        return [f'VIOLATION {i} not audited (job type unknown: no audit.py, no SHARDS=)']", '        return []', ['tests/test_job_sweep.py']),
    # 11/21: no lid call may start a second Discobox server; only discobox_ensure.sh starts one, and only when none runs
    ('no-autostart-poll', 'scripts/monitor/disco_job.sh', 'quick(){ timeout -k 10 60 discobox --auto-start-server=false shell', 'quick(){ timeout -k 10 60 discobox shell', ['tests/test_no_autostart.py']),
    ('ensure-skips-running', 'scripts/lid/discobox_ensure.sh', " | grep -qv -- ' __pool-vm-launcher' && exit 0\n", "\n", ['tests/test_no_autostart.py']),
    ('ship-tracked-only', 'scripts/lid/stack_lib.sh', 'git -C "$STACK_REPO" ls-files', 'printf "%s\\n"', ['tests/test_no_autostart.py']),
    ('cleanup-waits-job', 'scripts/monitor/disco_job.sh', '  server_wait || {', '  true || {', ['tests/test_no_autostart.py']),
    ('cleanup-waits-fan', WK, '  server_wait || {', '  true || {', ['tests/test_no_autostart.py']),
    ('ensure-killmode', 'scripts/lid/discobox-ensure.service', 'KillMode=process\n', '', ['tests/test_no_autostart.py']),
    ('fan-audit-retry', WK, 'audit(){ local o; o=$(audit_try "$@") && { echo "$o" >> "$L"; return 0; }; case "$o" in *": FAIL "*) echo "$o" >> "$L"; FAILS="$FAILS audit-$1"; return 1;; esac; server_wait || true; ', 'audit(){ local o; ', ['tests/test_no_autostart.py']),
    ('fan-audit-fail-not-retried', WK, 'case "$o" in *": FAIL "*) echo "$o" >> "$L"; FAILS="$FAILS audit-$1"; return 1;; esac; ', '', ['tests/test_no_autostart.py']),
    ('probe-sweep', 'scripts/lid/job_sweep.py', "        if pid and _same_process(pid, start):\n            continue\n", "        continue\n", ['tests/test_probe_boxes.py']),
    ('claude-audit-unavailable', 'scripts/monitor/disco_job.sh', "if a.get('unavailablePools'):", "if False:", ['tests/test_probe_boxes.py']),
    # r2: a probe box is never dropped unreported (recorded before any archive, unaudited reported, one box never stops
    # the pass, both passes always run)
    ('probe-reg-cut-short-decoy', 'scripts/lid/decoy_proof.sh', 'for b in $made; do probe_reg "$b"; ', 'for b in $made; do ', [T_PB]),
    ('probe-reg-cut-short-canary', 'scripts/lid/claude_canary.sh', 'for b in $made; do probe_reg "$b"; ', 'for b in $made; do ', [T_PB]),
    ('probe-reg-cut-short-stack-test', 'scripts/lid/stack_test.sh', 'for b in $made; do probe_reg "$b"; ', 'for b in $made; do ', [T_PB]),
    ('probe-audit-failed-unaudited', JS, "            why = f'could not be read ({str(e) or type(e).__name__})'", '            why = None', [T_PB, T_PP]),
    ('probe-audit-incomplete-unaudited', JS, 'why = audit_incomplete(json.load(f))', 'why = None', [T_PB, T_PP]),
    ('probe-box-isolated', JS, "        except Exception as e:\n            err = str(e)", "        except ZeroDivisionError as e:\n            err = str(e)", [T_PB, T_PP]),
    ('probe-pass-after-job-pass-stops', JS, '        done, stopped = {}, True', '        return 1', [T_PB]),
    ('probe-unaudited-fails-run', JS, " or probes.get('unaudited')", '', [T_PB]),
    # 4e5af4a: step 0g follows the site's credential mode and never points the subscription secret at the WIF mint
    ('cred-subscription-script', 'scripts/lid/claude_cred.sh', 'subscription) SCRIPT=sub_token.sh;', 'subscription) SCRIPT=wif_token.sh;', [T_CM]),
    ('cred-mode-validated', 'scripts/lid/stack_site.py', "'claude_credential': r'(wif|subscription)'", "'claude_credential': r'.*'", [T_CM]),
    ('cred-one-oauth-binding', 'scripts/lid/discobox_up.sh', '[ -z "$other" ] || die ', 'true || die ', [T_CM]),
    ('cred-oauth-binding-found', 'scripts/lid/discobox_up.sh', 'if b.get("envVar")=="CLAUDE_CODE_OAUTH_TOKEN" and', 'if False and', [T_CM]),
    ('cred-other-mode-refused', 'scripts/lid/claude_cred.sh', "printf 'MODE=%s\\nSCRIPT=%s\\nOTHER=%s\\n", "printf 'MODE=%s\\nSCRIPT=%s\\nOTHER=x%s\\n", [T_CM]),
    ('cred-cross-mode-die', 'scripts/lid/discobox_up.sh', 'case "$rc_now" in *"$OTHER"*) die ', 'case "$rc_now" in *"$OTHER"*) true ', [T_CM]),
    ('cred-sudo-mode-only', 'scripts/lid/discobox_up.sh', 'NOPASSWD: $TOKEN \\"\\""', 'NOPASSWD: $MINT \\"\\", $SUB \\"\\""', [T_CM]),
    ('sub-token-private-config', 'scripts/lid/sub_token.sh', 'CLOUDSDK_CONFIG=$(mktemp -d)', 'CLOUDSDK_CONFIG=/tmp/epi-wif-gcloud', [T_CM]),
    ('probe-reg-start-time', 'scripts/lid/stack_lib.sh', "printf '%s %s %s\\n'", "printf '%s %s\\n'", [T_PB]),
    ('probe-reg-before-guard-stack-test', 'scripts/lid/stack_test.sh', '"$W/box.json"); probe_reg "$id"; creating=; flock -u 9', '"$W/box.json"); creating=; flock -u 9; probe_reg "$id"', [T_PB]),
    ('pool-dns-needs-an-answer', 'scripts/lid/stack_lib.sh', 'case "${code: -3}" in 200)', 'case "${code: -3}" in *)', ['tests/test_pool_dns.py']),
    ('pool-dns-box-records-before-release', 'scripts/lid/stack_lib.sh', 'probe_reg "$id"; flock -u 9', 'flock -u 9; probe_reg "$id"', ['tests/test_pool_dns.py']),
    ('pool-dns-allow-only-the-name', 'scripts/lid/stack_lib.sh', '--egress-allow example.com > /dev/null', '--egress-allow api.anthropic.com > /dev/null', ['tests/test_pool_dns.py']),
    ('pool-dns-box-archives-on-fail', 'scripts/lid/stack_lib.sh', 'v=$(pool_dns timeout -k 10 120 discobox --auto-start-server=false shell "$id" --) && rc=0 || rc=$?', 'v=$(pool_dns timeout -k 10 120 discobox --auto-start-server=false shell "$id" --) && rc=0 || return 1', ['tests/test_pool_dns.py']),
    ('pool-dns-box-sweeps-a-failed-create', 'scripts/lid/stack_lib.sh', 'for id in $made; do v="$v; $(_pdb_archive "$id"', 'for id in; do v="$v; $(_pdb_archive "$id"', ['tests/test_pool_dns.py']),
    ('pool-dns-box-records-a-cut-short-box', 'scripts/lid/stack_lib.sh', 'for id in $made; do probe_reg "$id"; done;', 'for id in $made; do :; done;', ['tests/test_pool_dns.py']),
    ('job-refuses-dead-pool-dns', 'scripts/monitor/disco_job.sh', '[ "$dnsrc" = 1 ] && die 12 ', '[ "$dnsrc" = 1 ] && true ', ['tests/test_pool_dns.py']),
    ('pool-dns-no-code-is-box-trouble', 'scripts/lid/stack_lib.sh', '[ -n "$code" ] || { echo', '[ -z "$code" ] || { echo', ['tests/test_pool_dns.py']),
    ('pool-dns-twice', 'scripts/lid/stack_lib.sh', 'for n in 1 2; do', 'for n in 1; do', ['tests/test_pool_dns.py']),
    # no site value in the repo: a real-shaped id, an unrendered token script that would still run, an unvalidated ref
    ('no-site-id-in-the-tree', 'stack/site.example.yaml', 'claude_secret: sec_xxxxxxxxxxxxxxxx', 'claude_secret: sec_' + 'k7abcdefghijklmn', ['tests/test_site_values.py']),
    ('sub-token-refuses-unrendered', 'scripts/lid/sub_token.sh', 'case "$PROJECT$SECRET" in *@*)', 'case "x" in *@*)', [T_CM]),
    ('subscription-needs-its-ref', 'scripts/lid/discobox_up.sh', '|| die "subscription mode needs', '|| true "subscription mode needs', [T_CM]),
    ('subscription-needs-both-ref-values', 'scripts/lid/discobox_up.sh', '{ [ -n "$SUBP" ] && [ -n "$SUBS" ]; } || die', '{ [ -n "$SUBP" ] || [ -n "$SUBS" ]; } || die', [T_CM]),
    ('subscription-ref-rendered', 'scripts/lid/discobox_up.sh', 's/@SUB_PROJECT@/${SUBP:-@SUB_PROJECT@}/', 's/@SUB_PROJECT@/@SUB_PROJECT@/', [T_CM]),
    ('subscription-ref-validated', 'scripts/lid/stack_site.py', "'secret': r'[A-Za-z0-9_-]{1,255}'", "'secret': r'.*'", [T_CM]),
    ('probe-pid-reuse', JS, 'if pid and _same_process(pid, start):', 'if pid and _pid_alive(pid):', [T_PB, T_PP]),
    ('job-err-capped', 'scripts/monitor/disco_job.sh', 'capped(){ head -c "$ERR_CAP" > "$1"; cat > /dev/null; }', 'capped(){ cat > "$1"; }', ['tests/test_caps_and_audits.py']),
    ('untar-bad-header', SU, 'except (tarfile.InvalidHeaderError, tarfile.TruncatedHeaderError) as e:', 'except ZeroDivisionError as e:', [T_IP]),
    ('untar-oserror-clean', SU, 'RecursionError, OSError)', 'RecursionError)', [T_SU]),
    # Only tarfile builds with the 2025 security patches call _frombuf (the gate's Debian 3.13 does; upstream 3.11.0 and
    # 3.13.5 do not), so this row goes red on the gate and would pass on an unpatched Python.
    ('untar-bad-header-patched', SU, '    @classmethod\n    def _frombuf(cls, *args, **kwargs):\n        return cls._refuse_bad_header(super()._frombuf, *args, **kwargs)\n', '', [T_IP]),
    # untar-negative-size is not here: the gate's sandboxes run Debian's 3.13, whose tarfile refuses a base-256 negative
    # size itself ("invalid offset", seen in gate run u2 on c1f96c1), so the guard's removal is invisible there. The guard
    # matters on the lid host's 3.11.2; tests/test_inprocess.py goes red without it on 3.11.0 and 3.13.5.
    ('untar-excl', SU, 'os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW', 'os.O_WRONLY | os.O_CREAT | os.O_TRUNC', [T_FAN, T_IP]),
    ('lock-hash-subset', LC, 'bad = sorted(k for k, h in tgt.items() if not h <= lock[k])', 'bad = []', [T_FAN]),
    ('lock-extra-pins', LC, 'extra = sorted(set(tgt) - set(lock))', 'extra = []', [T_FAN]),
    ('fan-leak-fails-job', WK, 'FAILS="$FAILS leak-$1"; return 1; }', 'return 0; }', [T_RM]),
    ('fan-leak-confirms', WK, 'case "$st" in archived|deleted|gone)', 'case "$st" in *)', [T_RM]),
    # --inline-prompt: the first pass sends the prompt text itself, and only when the flag is set
    ('inline-prompt-branch', 'scripts/monitor/disco_job.sh', 'then run "$(cat /tmp/job/PROMPT.md)"; else', 'then run "Read /tmp/job/PROMPT.md and follow it exactly."; else', ['tests/test_disco_job_launch.py']),
    ('inline-prompt-no-leading-dash', 'scripts/monitor/disco_job.sh', '[ "$(head -c 1 "$PROMPT")" != - ]', 'true', ['tests/test_disco_job_launch.py']),
    ('inline-prompt-size-cap', 'scripts/monitor/disco_job.sh', '[ "$(wc -c < "$PROMPT")" -le 102400 ]', 'true', ['tests/test_disco_job_launch.py']),
    ('job-timeout-decimal', 'scripts/monitor/disco_job.sh', '[[ $TMIN =~ ^[1-9][0-9]{0,3}$ ]]', '[[ $TMIN =~ ^[0-9]+$ ]]', ['tests/test_disco_job_launch.py']),
    ('inline-prompt-no-nul', 'scripts/monitor/disco_job.sh', '| wc -c)" -eq "$(wc -c < "$PROMPT")" ]', '| wc -c)" -ge 0 ]', ['tests/test_disco_job_launch.py']),
    # test gaps found by an economy-lens probe of 192aba3..68e7c96 (each was green on the tests before)
    ('cred-ttl-per-mode', 'scripts/lid/discobox_up.sh', 'TTL=1h; fi', 'TTL=5m; fi', [T_CM]),
    ('cred-subscription-secret-name', 'scripts/lid/discobox_up.sh', 'else SN="Claude subscription (setup-token)";', 'else SN=$(get claude_secret_name);', [T_CM]),
    ('cred-wif-ids-only-in-wif-mode', 'scripts/lid/discobox_up.sh', '[ "$MODE" = wif ] &&{ [ -s', '{ [ -s', [T_CM]),
    ('cred-token-shape-refused', 'scripts/lid/discobox_up.sh', '|| die "the subscription token could not be read', '|| true "the subscription token could not be read', [T_CM]),
    ('cred-token-shape-length', 'scripts/lid/discobox_up.sh', '[A-Za-z0-9_-]{60,}', '[A-Za-z0-9_-]{0,}', [T_CM]),
    ('sub-token-config-removed', 'scripts/lid/sub_token.sh', 'trap \'rm -rf "$CLOUDSDK_CONFIG"\' EXIT\n', '', [T_CM]),
    ('probe-records-only', JS, "re.fullmatch(r'sbx_\\w+', n)", "n.startswith('sbx_')", [T_PB]),
    ('probe-leak-fails-run', JS, "probes.get('leaked') or ", '', [T_PB]),
    ('probe-error-fails-run', JS, " or probes.get('error') or any(", ' or any(', [T_PB]),
    ('probe-dropped-record-not-a-leak', JS, "if i in out['archived'] or i in out['dropped']:", "if i in out['archived']:", [T_PB]),
    ('job-dns-stage-box-cap', 'scripts/monitor/disco_job.sh', '[ "$live" -ge "$MAXBOX" ] && die 5 "$MAXBOX boxes already live"\ndv=', 'dv=', ['tests/test_pool_dns.py']),
    # whole-tree review of 68e7c96: step 0g rewrites only a refresh command that already runs this mode's script
    ('cred-refresh-allowlist', 'scripts/lid/discobox_up.sh', 'case "$rc_now" in *"$SCRIPT"*) ;; *) die ', 'case "$rc_now" in *"$SCRIPT"*) ;; *) true ', [T_CM]),
    # whole-tree review of 68e7c96: stack_test (e) and the decoy verdict never take an incomplete audit as clean
    ('stack-test-e-incomplete', 'scripts/lid/stack_test.sh', "if why: sys.exit(f'audit incomplete: {why}')", 'pass', ['tests/test_caps_and_audits.py']),
    ('decoy-verdict-incomplete', 'scripts/lid/decoy_proof.sh', "if why:\n    sys.exit(f'audit incomplete ({why}): not clean')", 'if False:\n    pass', ['tests/test_caps_and_audits.py']),
    # whole-tree review of 68e7c96: --env values reach the box request unchanged, and a request that fails is refused
    ('job-envs-as-json', 'scripts/monitor/disco_job.sh', "print(json.dumps(sys.argv[1:]))' ", "print(json.dumps(sys.argv[2:]))' ", ['tests/test_disco_job_launch.py']),
    ('job-req-checked', 'scripts/monitor/disco_job.sh', ' > "$W/req.json" || die 7 "the box request could not be built (req.py)"', ' > "$W/req.json"', ['tests/test_disco_job_launch.py']),
    # whole-tree review of 68e7c96: a SIGKILLed decoy's sink and temporary rule are removed by job_sweep, and a listener on
    # the host address other than the gateway is refused at preflight
    ('decoy-sweep-deletes-rule', JS, "                        run(['sudo', '-n', 'iptables', '-w', '-D', *spec.split()], capture_output=True, text=True, timeout=60)\n", '                        pass\n', [T_DL]),
    ('decoy-sweep-stops-sink', JS, 'kill(int(q), signal.SIGTERM)', 'pass', [T_DL]),
    ('decoy-sweep-confirms-from-listing', JS, '                        if ls.returncode != 0:\n', '                        if False:\n', [T_DL]),
    ('decoy-leftover-fails-run', JS, "decoys.get('left') or ", '', [T_DL]),
    ('decoy-records-its-leftovers', 'scripts/lid/decoy_proof.sh', 'probe_reg "decoy_$$" && printf', 'true && printf', [T_DL]),
    ('listener-host-address', 'scripts/lid/loopback_listeners.py', "if host_ip and host.split('%')[0] == host_ip and port != gateway_port:", 'if False:', [T_DL]),
    ('listener-host-address-job', 'scripts/monitor/disco_job.sh', 'loopback_listeners.py" "$HIP" "$HGWP" <', 'loopback_listeners.py" <', [T_DL]),
    ('route-other-secrets', RL, "    if others:\n        return 'another secret is bound to the claude-code harness: ' + ', '.join(map(str, others))\n", '', ['tests/test_regressions.py::test_lock_refuses_other_secrets_on_the_harness']),
    # --env cannot turn on a lid switch: EPI_* refused but EPI_PLUGIN_DIR, and inline mode comes only from the flag
    ('job-env-refuses-epi', 'scripts/monitor/disco_job.sh', '[Ee][Pp][Ii]_*) echo "refuse:', '[Ee][Pp][Ii]_NEVER) echo "refuse:', ['tests/test_disco_job_launch.py']),
    ('inline-from-the-flag-only', 'scripts/monitor/disco_job.sh', 'INLINE=${2:-}', 'INLINE=${2:-${EPI_INLINE_PROMPT:-}}', ['tests/test_disco_job_launch.py']),
    ('inline-flag-reaches-the-agent', 'scripts/monitor/disco_job.sh', '--collect /tmp/job/agent.sh "$PWD" "$1"', '--collect /tmp/job/agent.sh "$PWD"', ['tests/test_disco_job_launch.py']),
]


def pytest(tree, tests):
    env = dict(os.environ, HYPOTHESIS_PROFILE='red', PYTHONDONTWRITEBYTECODE='1')
    r = subprocess.run([sys.executable, '-m', 'pytest', '-q', '-x', '-p', 'no:cacheprovider', *tests], cwd=tree,
                       capture_output=True, text=True, env=env)
    return r.returncode, (r.stdout + r.stderr).strip().splitlines()[-1:] or ['']


def main():
    rc, tail = pytest(ROOT, sorted({t for m in MUTATIONS for t in m[4]}))
    print(f'baseline (unmutated) {"PASS" if rc == 0 else "FAIL"}: {tail[0]}')
    if rc != 0:
        return 2
    missed = []
    for mid, path, old, new, tests in MUTATIONS:
        with tempfile.TemporaryDirectory() as d:
            tree = os.path.join(d, 't')
            shutil.copytree(ROOT, tree, ignore=shutil.ignore_patterns('.git', '__pycache__', '.hypothesis'))
            p = os.path.join(tree, path)
            s = open(p).read()
            if s.count(old) != 1:
                print(f'{mid}: PATTERN NOT FOUND ONCE ({s.count(old)}) in {path}')
                missed.append(mid)
                continue
            open(p, 'w').write(s.replace(old, new))
            rc, tail = pytest(tree, tests)
            red = rc != 0
            print(f'{mid}: {"RED (guard is tested)" if red else "GREEN - GUARD NOT TESTED"}: {tail[0][:100]}')
            if not red:
                missed.append(mid)
    print('RESULT', 'PASS' if not missed else f'FAIL {missed}')
    return 1 if missed else 0


if __name__ == '__main__':
    sys.exit(main())
