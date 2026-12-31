# How lid is tested

What has been checked, how, and what has not. The raw run logs stay on the operator's machine (they carry site values);
the numbers below come from them. Commits named here that are not in this repository's history (`ada41e5`, `bb9e26b`,
`ed729f7`, `68e7c96`) are in the private pre-publication history. The published release (`7dc8e3a`, `192aba3`) had `scripts/` and
`stack/` byte-identical to `bb9e26b` and `ed729f7`; r2 (below) changes them, and the sections after it describe the
release unless they say otherwise.

## Checks

| check | how | result |
|---|---|---|
| Unit, regression and property tests | `tests/gate/suite.sh` in a Discobox box (run it where no Discobox server is running, as the gate does: on a host with a live server, two process-table tests and `red.sh` fail): every script through `bash -n`, every Python file compiled, the route lock's self-test, and the full pytest suite with Hypothesis at its gate profile (at least 2,000 generated cases per property) | pass |
| Tests that can fail | `tests/red/red_checks.py`: each critical guard (the credential route lock, the safe unpacker, the lock check, the leak check, the egress pins) is removed or inverted in turn, and its test must go red | pass: 33 of 33 |
| Mutation testing | mutmut 3 over the guard modules, the soak verdict and the orphaned-job sweep: 2,779 mutants, 2,565 caught, 210 survived, 4 with no test; the survivors are listed below by class | done |
| Install from nothing (release `bb9e26b`; not rerun on r2, see below) | a new Debian 12 VM, a fresh clone and a site file: `stack_up` installs and configures everything, and a second run changes nothing; `stack_test` passes (a)-(k); the decoy proof passes; a real Claude job and a fan-out job pass; no box is left running | pass on `bb9e26b` |
| Load | 1, 2, 4 and 6 parallel Claude jobs; a 7th refused by the cap; a backlog of 12 fed 6 at a time by the load harness (lid itself does not queue); a fan-out at the pool's box ceiling (8) | pass, figures below |
| Chaos soak | 3 hours of continuous Claude and fan-out jobs while the Discobox server is killed, the GitHub tool server restarted, the gateway killed, the host rebooted and the ssh tunnel dropped mid-launch | **not complete on the final code**: 1.5 hours, 4 of 5 faults, no unexcused failure; stopped when the test account ran out of credit (details below) |
| Code review | repeated blind reviews of the whole tree by a fresh reviewer against the invariants below, and of every fix; the last whole-tree review is described below | findings fixed or listed under *Known limits* |
| README walkthrough | a clean clone: every path the README names exists, every script parses, the example site file loads, the route-lock self-test passes | pass |
| Security scan (claude-security) | the claude-security plugin (0.12.0), whole repository, medium effort: an inventory and threat model, 14 researchers by component and vulnerability class, then a three-voter panel on every candidate. Run first at `ada41e5`, then again on the final code at `ed729f7` | first run: 1 finding, LOW, fixed (see *The security finding*). Final run: 0 findings; all 96 files accounted for, 14 of 14 researchers returned, the one candidate rejected 0 to 3 (see *The final scan*) |

The invariants every check is aimed at: no credential inside a sandbox; the Claude credential is routed only to
`api.anthropic.com`; command boxes are deny-by-default; every box is archived on every path, and audited except the DNS-check and canary boxes (see Known limits); the box caps
hold under concurrency; the box never powers itself off under a running job it can see (see Known limits for the gap before power-off).

The table above is the release at `bb9e26b`. The changes since then (r2) were checked by a smaller set, below.

## r2: changes since `bb9e26b` and how far they are checked

What changed:
- **Check scripts' own boxes are swept.** `decoy_proof.sh`, `claude_canary.sh` and `stack_test.sh` archived their box
  only from their EXIT trap, so a SIGKILL, or a server restart during that cleanup, left it live for good. Each now records
  every box it makes in `~/scratch/_probes/<id>` with its own pid (including a box found after a create that was cut
  short) and drops the record once the box is archived. `job_sweep.py` runs a second, independent pass over those
  records: a box whose script is gone has its audit saved to `_probes/<id>.audit.json` and is archived. The audit is
  saved, not judged: the pass checks only that it is complete, never what its exchanges were (its log line "audited and
  archived" means that). An audit that fails or is incomplete (no exchanges list, truncated, unavailable pools) is
  reported **unaudited**; a box
  that will not archive stays recorded and is reported as **LEAK**; one box failing never skips the others or the
  `_probes/sweep.log` line. Either pass failing never skips the other, and any leak, unaudited box or stopped pass makes
  the sweep exit 1.
- **A Claude job's audit that names unavailable pools is a violation** (it was read as complete).
- **`disco_job.sh`'s launch checks.** `--inline-prompt` sends the prompt file's text as the agent's first request (one
  argument to `claude -p`), refused at launch over 100 KB, starting with `-`, or holding a NUL byte (the shell drops
  NULs, so `\0--x` reached claude as an option). The flag reaches the agent script from `job.conf`, never the box's
  env, and `--env` refuses `EPI_*` names but `EPI_PLUGIN_DIR` (`--env EPI_INLINE_PROMPT=1` turned inline mode on with
  none of those checks). `--timeout-min` takes 1 to 9999 with no leading zero (bash read `090` as octal: no limit).
  Sending the prompt on stdin instead would remove the option channel and the size limit; it was not done, as it would
  need its own live check of how `claude -p` reads stdin.
- **The Claude credential follows the site's mode.** `site.yaml components.discobox.claude_credential` is `wif` (the
  default) or `subscription` (ADR 26-11-02-001, amendment 2026-11-22). `discobox_up.sh` step 0g used to rewrite any
  bound secret's refresh command to the WIF mint; it now uses the mode's script, checks only the subscription token's
  shape (never printing it), and, before changing anything, refuses a secret whose refresh command is the other mode's
  script and a second secret bound as `CLAUDE_CODE_OAUTH_TOKEN`. That refusal reads only bindings with that variable: a
  second secret bound as another variable (`ANTHROPIC_API_KEY`), project-wide, or to a pool or a box is not refused by
  step 0g, and is caught by the route lock only after the step's changes (`stack_up`'s check and every job's preflight
  then fail). The sudo rule names only the mode's script.
  `sub_token.sh` keeps gcloud's config in a fresh private directory (a fixed `/tmp` path could be planted by the box
  user). Where the setup-token lives is a site value (`components.discobox.subscription_secret_ref`: project and
  secret, validated like every site key); step 0g renders it into the root-owned copy of `sub_token.sh` (not writable
  by the box user without sudo, which it has on GCE) and, before its own first change, refuses subscription mode without
  it. The tree holds no site value: `tests/test_site_values.py` fails on a Discobox id of the real shape or a
  `/Users/<name>` path anywhere in the tree, and, where a site file exists, on any of its identifying values (names,
  project, address, commit identity, secret and pool ids, the secret ref). The gate runs in a box with no site file, so
  there only the shape half runs: in a clean clone the lint checks only for a `sec_`/`pool_`/`prov_` id of 16
  characters and a `/Users/<name>` path. The value half ran against the build box's own site file and passed.

- **The pool's DNS is checked, by `stack_test` and before every Claude job.** `stack_lib.sh`'s `pool_dns_box` fetches a
  public name through the proxy of a box of its own, allowed only that name, twice, a minute apart (`stack/GAPS.md`
  G16). `stack_test (l)` runs it, and so does a Claude job after its clone and before its own box: a job refuses with
  exit 12 when either fetch gets anything but a 200, so exit 12 means pool DNS or egress refusal (a failed lookup's 502,
  the proxy's own 403 or 407, or no answer). This adds a box create and about 1.5 to 2 minutes to every Claude job, and
  the check's box counts against the 6-box cap while it lives. The capacity figures below (6 in parallel, a backlog of
  12) were measured on `bb9e26b`, before this box existed, and were not measured again; the DNS check's boxes and
  fan-out boxes count against the same limits. The rule for host services (no TCP port while jobs run) is in the
  README and G17; the preflight that enforces it is unchanged.

How r2 was checked (all on the build box; nothing on the desk). r2 was built on the release, rebased onto `192aba3`,
and published as one squash commit; the r2 shas named below are from the private build history and are not in this
repository's history (`192aba3` and the release shas before it are). The published code in `scripts/` and `stack/` and the
tests are byte-identical to `4521eaf` (the code installed), and to `2d31b49` (the code tested) apart from one red-check
log; only docs differ.

| check | result |
|---|---|
| Failing tests first | every fix round's tests were committed and run red before the fix: `tests/red/r2-probe-review.log` (5 review tests, of which one was green before any fix and was retargeted; then the blind-review, desk-review and DNS rounds) and `tests/red/claude_credential_mode.log` |
| Suite, in a Discobox box (`tests/gate/suite.sh`) | `080ef6e`: 529 passed; `61328fb` and `62e8bcd`: 545 passed, 0 failed (with `bash -n` on every script, every Python file compiled, the route lock's self-test 11/11); `f446521` (the last code before the rebase): 554 passed, 0 failed. The rebased, frozen head: in the note after this table |
| Suite on the build box's host (Python 3.13, gate profile) | `62e8bcd`: 543 passed, 2 failed; `f446521`: 552 passed, 2 failed. The 2 failures are `test_no_autostart`'s two `discobox_ensure` tests, which assume no real `discobox-server` runs under the test's user; on the host one does, so the script exits early. In a box they pass. The "19 failures on the desk" in `4e5af4a`'s note were the laptop; on the build box `4e5af4a` gives the same 2 host-only failures, 521 passed |
| Tests that can fail (`tests/red/red_checks.py`, in a box) | `080ef6e`: 45 of 46 red; the miss (`cred-one-oauth-binding`, pinned by text only) was fixed with a test that runs the selector. `61328fb` and `62e8bcd`: 57 of 57 red; `f446521`: 62 of 62 red (the unmutated baseline 213 passed). The rebased head: in the note after this table |
| Stateful property test (`tests/test_probe_sweep_property.py`, Hypothesis, gate profile) | check scripts make boxes and die (or their pid is reused), rm does not stick, the listing fails at any call, audits fail or are incomplete: every recorded box ends archived or recorded as LEAK, never silently dropped, and an unusable audit is reported. Red on the sweep before the fixes, green after |
| Blind review | a fresh reviewer on `7dc8e3a..080ef6e` (7 findings: 4 fixed, 1 not a bug, 2 docs fixed), then one on each fix diff (`080ef6e..c5952e0`: 1 finding, fixed; `c5952e0..4bc2f27`: none; `4bc2f27..560ddec` (the DNS check): 3 fixed (a red row matched twice, a proxy's own 403 passed, a failed allow update ended the run with no verdict), 1 docs, 1 by design; `560ddec..61328fb`: 1 test strengthened, the rest below 60; `62e8bcd..37d6e6d` (comments, docs, one red row): comment-only confirmed; a test tightened (exactly one egress allow in (l)) and two wordings fixed in `64636d0`; `64636d0..fe78e35` (the check as a job preflight): 2 fixed (stack_test's sweep could outlive the lock and archive another job's box; the worker had no sweep of a failed create), README exit codes completed, a dead pool kept as exit 12 when its box also leaks; `fe78e35..602f6b6`: the cut-short box archived after the lock is released (a slow archive held other jobs' creates), the rest documented below; `602f6b6..dc3b310`: a red row added, two comments fixed; then, after the rebase, the whole of `192aba3..d5f1cf9`: 1 fixed (a fetch the box could not run read as a dead pool, exit 12 instead of 7), 4 documented here, 1 by design (this table's frozen-head note is filled in a docs-only commit after the rows run)) |
| Desk review (code-review flow, scored; no CLAUDE.md, no pull requests, so those lenses had nothing to read) | `7dc8e3a..c5952e0`: two findings scored 80 or more, both fixed (the refusals ran after the sudo rule changed; a red row's pattern no longer matched). `c5952e0..62e8bcd`: none at 80 or more; the wording findings were fixed anyway (comments only) and a red row added |
| Security scan (claude-security) | the plugin (0.12.0), changes `192aba3..beadb88` (62 commits, 27 files, 1,565 lines), high effort: 0 findings, verification verified, 9 of 9 researchers returned (4 lenses on each of 2 groups, plus one working outward from the changed lines). Run from a desk session on a clean clone pinned at `beadb88`. One deviation: the scan's git preflight ran without the prefix that hides the user's global git configuration (a local hook blocks it), so that configuration was readable to those git calls |
| Live runs (r2 installed on the build box from `cc8899a`, 12/28) | `stack_up` converged (changed only the rendered `sub_token.sh` and its sudo rule); SIGKILLed `decoy_proof.sh` after its box was recorded: the next `job-sweep` saved the audit, archived the box and dropped the record; the Claude secret binding and the secret list were identical before and after `stack_up`; `stack_test` (a)-(j) and (l) passed, (k) did not (below); a Claude job through `disco_job.sh` passed its `dns` stage and finished with a clean audit |

`b78b5e6` (on `192aba3`, frozen before the site-values round): the suite in a Discobox box 559 passed, 0 failed
(`bash -n` clean, the route lock's self-test 11/11); the red checks 63 of 63 red (the unmutated baseline 216 passed);
the suite on the host 557 passed, 2 failed (the two host-only tests above); the README walkthrough on a clean export
(every path it names exists apart from the per-install `stack/site.yaml`, every script parses, the example site file
loads, the route lock's self-test passes).

The frozen head after the site-values round, `beadb88`: the suite on the host 572 passed, 2 failed (the two host-only
tests above); `tests/test_site_values.py` passed against the build box's own site file; the red checks 69 of 69 red.

The last code, `2d31b49` (a fix round after the live runs below: `--env` refuses `EPI_*` names, `--inline-prompt`
refuses a NUL byte, `--timeout-min` refuses a leading zero, plus review follow-ups): the suite in a Discobox box 652
passed, 0 failed (the route lock's self-test 11/11); the red checks 100 of 100 red (the unmutated baseline 309 passed).
Everything after `2d31b49` changes only docs and a red-check log; the published tree is that code. That code was
installed on the build box from `4521eaf` on 12/29: `stack_up` converged changing nothing beyond the shipped files, the
route lock held (one Claude binding, to `api.anthropic.com` only), a Claude job with `--inline-prompt` ran end to end,
and `--env EPI_INLINE_PROMPT=...`, a `--timeout-min` of `090` and a prompt with a NUL byte were each refused. A
claude-security scan of `beadb88` to the final tree (21 files, 1,039 lines, high effort) found nothing: 0 findings,
verification verified, 5 of 5 researchers returned.

Not covered for r2, and not to be read as covered:
- **Live runs, 12/28, on the build box with r2 installed (from `cc8899a`, whose scripts are `beadb88`'s).** The red
  checks' rows on `beadb88` were read first: 69 of 69 red, none stayed green. Then:
  - `stack_up` in subscription mode, with `subscription_secret_ref` added to the site file, converged; it changed only
    the rendered `sub_token.sh` (root-owned, mode 750) and its sudo rule, which now names only that script.
  - `decoy_proof.sh` was SIGKILLed after its box was recorded in `~/scratch/_probes`; the next `job-sweep` run logged
    "its script is gone; audited and archived", saved the box's audit beside the record (saved, not judged) and dropped
    the record.
  - `discobox secret bound --harness claude-code` and the secret list were identical before and after `stack_up`. A
    second binding being refused was **not** run live (it would change a binding on the shared box); it is covered by
    the step's tests only.
  - `stack_test`: (a)-(j) and (l) passed ((l): http 200 on both fetches, 60 s apart). **(k) failed**: the canary's
    Claude box was still provisioning (about 200 fetches, all answered) when its wait of about 10 minutes ran out; this
    was the first Claude box after a fresh boot, with a cold cache. The canary rerun alone passed in 10 s. r2 does not
    change the canary's wait. Recorded as a known limit (G18), with no code change in this release.
  - A Claude job through `disco_job.sh` passed every stage, `dns` included (about 90 s: two fetches 60 s apart); its
    audit: 22 requests, none blocked, only the expected hosts.
  - Not run live: `stack_test` and a Claude job on a pool whose DNS is down or whose proxy refuses (the refusal path,
    exit 12); that path is tested against a fake Discobox and a fake resolver only.
  - The fix round after these runs was checked by the suite and the red checks in a box, the security scan and a live
    install (above).
- (l) fetches plain http only and reads only the status: a pool that broke https tunnels but still answered plain http
  would pass it (on 12/27 both failed together), and a 200 from something other than example.com would too.
- Step 0g's mode handling is tested through `claude_cred.sh` and `stack_site.py`, which run; the step itself in
  `discobox_up.sh` is pinned by tests that read its text, not by running it.
- No soak, load test, install from nothing or mutation testing ran on r2; the figures in the sections below are from
  `bb9e26b` and earlier.
- A probe record names the script's pid and its start time, so a reused pid is not taken for the script. A record
  written before this change (no start time) falls back to the pid alone. `probe_reg` truncates the record before it
  writes it; a sweep that reads it in that instant takes the script for dead and archives a running check's box, which
  fails that check (no box is left live). A box is recorded only once its create returns an id: a SIGKILL between the
  create and the record (or during a create cut short) leaves that box unrecorded, for the orphaned-box listing by hand:
  a SIGKILL, an OOM kill or a reboot in that window means the box is not swept.
- A signal sent to the whole process group (not just the script or worker) while the pool DNS check's box is being
  created can leave that box unrecorded: the check runs in a subshell, which takes the signal's default action before it
  records or sweeps, and nothing else finds a box named `<job>-dns` or `stack-dns-*`. A signal to the script alone is
  fine (it waits for the check, which archives its box). The check's sweep of a cut-short create also assumes Discobox
  lists a box as soon as the create starts; that was not verified.
- The probe pass archives a box whose audit failed or came back incomplete rather than retrying it on a later sweep: the
  box is reported unaudited and the sweep exits 1, but that box's audit is lost (for example to a server restart in
  that minute). The check scripts' own runs report their audits separately.
- The site-value lint matches identifying values (and `refuse_patterns` entries) as substrings, with no length floor: a
  site whose name or secret is a very short or common word would fail it on ordinary text. It does not look for
  `/home/<name>` paths (the tests use generic ones), the box user's name, or anything in git history: r2's own history before this round named site values, so it was published as one squash commit
  (`9643e99`), and `git log -S` finds none of those values in this repository's history. Step 0g's error for an unreadable setup-token prints the site's project and
  secret; a pasted log would carry them. A failed render can leave its 0600 temp file in `/tmp`.
- `wif-refresh.timer` refreshes the site's `claude_secret` in either mode; a refresh of the subscription secret through
  `sub_token.sh` is not tested here. The worker's preflight messages and comments still speak of WIF only ("WIF token
  refresh failed", a 10-minute token); in subscription mode the same checks run against a 1-hour token.
- The pool DNS check's own box (a credential-free shell box, deny-by-default apart from `example.com`) is archived
  without an audit, so "every box is audited and archived on every path" does not hold for it; job_sweep audits it only
  if the script or worker died first. The canary's box is likewise not audited, as before r2.
- The canary, `stack_test` and the decoy proof still archive a cut-short create's box while holding the box-cap lock
  (as before r2; only `pool_dns_box` now archives after releasing it), so on a slow server their cleanup can hold other
  jobs' creates for a long time.

## The soak

**The soak of the final code is not complete.** It ran 1.5 of its 3 hours on `bb9e26b`, on a box stood up from a
blank VM with the pass criteria hashed before the first job, and was stopped when the Claude account behind the test
credential ran out of credit (the API began refusing every Claude job; nothing in lid caused it). Up to that point:

- 95 jobs ran: 91 passed, 3 were still running when it stopped, and the 1 that failed was a fan-out worker cut off by
  the reboot and closed after boot by the orphaned-job sweep (inside that fault's window, as the criteria allow).
- Four of the five faults were proven to have happened, each with a Claude job and a fan-out job passing after it:
  the Discobox server killed, the GitHub tool server restarted, the gateway killed and the host rebooted. The fifth, an
  ssh tunnel dropped mid-launch, had not yet run.
- All 47 passing Claude jobs exchanged the credential, and only with `api.anthropic.com`.
- The decoy proof passed twice out of twice.
- The boxes still live when it stopped belonged to the jobs still running, and the orphaned-job sweep archived them.

The two soaks before it, on the commits that first made every call refuse to start a server, failed: with no client
restarting a killed server, cleanups in the minute before it came back recorded leaks and unreadable audits that were
not real, and the first version of the restart timer killed the server it had just started. Those are fixed (see *The
server that replaced itself*), and on `bb9e26b` the server kill produced no failure at all.

An earlier full soak, on a commit before the unpacker fix and the later changes, ran 241 jobs over 3.03 hours with every
fault proven, the same credential and decoy results, and no box outliving its job.

## The security finding

The scan found one thing, confirmed by all three voters: the unpacker that brings a sandbox's results onto the host
(`scripts/monitor/disco_fan_lib/safe_untar.py`) let Python's tar reader load an archive's extended headers in full
before lid's own limits applied. A sandbox's agent is root inside its box and controls those bytes, so a few MB of
archive could push the shared host out of memory. Nothing could be read or changed; the harm was downtime.

The fix went through five rounds of blind review. Each found something the last fix missed:
- **1:** limiting each header's size was not enough. The reader also loaded sparse-file maps, copied global headers into
  every later entry and kept every entry, and a negative size slipped past the byte limit.
- **2:** on Python 3.11, the reader's own pax parser could take about 1 GiB of memory, or 13 s of CPU, per small header,
  before any check saw what it had parsed.
- **3:** 64 KB long names cost minutes of CPU over a large archive, and a corrupt header part-way through ended the
  archive with success.
- **4 and 5:** the corrupt-header check never ran on patched Python builds, the host's among them, which read headers by
  another path. The box's own gate run showed it; tests on the laptop could not. The fifth review then found that
  nothing would notice if that path's check were removed, so a red check now covers it.

The unpacker now refuses, before Python parses them: every pax header (plain `tar` never writes one), sparse files, long
name headers over 4097 bytes, more than two long-name headers in a row, negative sizes, and corrupt or truncated headers.
It no longer keeps entries it has finished with. The reviewers built 38 test archives; replayed on the host's own Python,
each of the 31 hostile ones is refused in under 0.1 s, the 7 benign ones unpack, and memory never went above 32 MB. Archives from the real producer still
unpack: GNU tar 1.35 in a sandbox wrote a 376-character path, a live Claude job exported its commit, and a 140,000-file
archive unpacked (20 s of CPU). The suite, the red checks and mutation testing ran on the final commit.

The two rejected candidates: the agent runs without permission prompts, which is by design in a sandbox with no
credential in it; and the credential route is locked by host alone, which would matter only if Discobox swapped the
credential into a field the API echoes back, which nobody showed.

## The final scan

The scan was rerun on the final code (`ed729f7`, the fixed unpacker included) on 2026-11-23: the whole repository,
96 files in four groups (the box scripts, the fan-out and job workers, the stack and docs, the tests), every top-level
directory accounted for, all 14 researchers returned. Nothing survived the panel. Its one candidate was that a job
run with the gateway's GitHub tools could read issue or PR text written by anyone; all three voters rejected it, because
the tools are opt-in, a job already clones a public third-party repo, the box's egress is open by design, and the
GitHub token is read-only on public repos, so the path gives an attacker nothing they lacked. The scan reads code; it
runs nothing. The researchers did not read the Discobox CLI (not in this repo) and took the host firewall rules from the
design docs.

## The last whole-tree review

A fresh reviewer read the whole tree after the unpacker fix. It found one break of an invariant: when a fan-out job's
worker was killed or the host rebooted mid-job, the orphaned-job sweep archived that job's boxes without auditing them,
because only Claude jobs carried an audit script. A deny-by-default failure in such a run would have gone unrecorded (the
job was still marked failed). The sweep now stops the shard and audits each fan-out box: every exchange must have been
refused, apart from Discobox's own pool services, and an audit it cannot read or judge in full is a violation, as is a box
of a job of neither kind. The same review found box-controlled text copied to the host without a cap (the agent's stderr
tail, the export's stderr, the status poll); those are now capped at 64 KB, 64 KB and 64 bytes. Both fixes went through
failing tests first, four new red checks and a blind review of the fix, whose two small findings were fixed too.

The final code (`ed729f7`) had one more fresh whole-tree review on 2026-11-23, by a reviewer told only the invariants.
It approved: no defect at medium or above, no lock left held, no box left running on any exit path, no way for a
credential to reach a sandbox. Its four low findings were three docs that overstated (the backlog line and the idle
window, corrected here; `stack/DESIGN.md`'s Discobox row and invariant range, corrected in r2) and the fan-out preflight gap listed under
*Known limits*.

## The server that replaced itself

While a second project ran six Claude jobs on the build box, the Discobox server slowed down (database queries of up to
a second). One of lid's own `discobox` calls took it for dead and, as the client does by default, launched a new server;
the new server's first act was to shut the running one down, and every live box's agent died with it. Only the fan-out
worker and the idle check passed `--auto-start-server=false`. Now every lid call does, and a test fails on any call
that does not. One small script, run at boot and every 15 seconds by a user timer, starts a server only when no server
process runs (its pool VM launcher, which shares the name and outlives a killed server, does not count), one run at a
time. Cleanup now waits for a server that answers before it audits or archives, and takes an audit, an archive or a
listing that failed once more after the server is back; a real audit failure is never retried. The fix went through
four blind reviews and three soaks: the reviews found that the first check matched the launcher and that its tests read
the script's text instead of running it, and the soaks found that cleanups racing the restart recorded leaks that were
not real and that the timer's own unit killed the server it had started. All are fixed, with tests that run real
processes.

## Load

On the default pool (6 vCPU, 20 GiB, on an n1-standard-8 host), with the final code:

| step | result | box create p50 / p99 | live boxes at most |
|---|---|---|---|
| 1, 2, 4 jobs | all pass | 6 / 6 s, 6 / 6 s, 10 / 11 s | 1, 2, 4 |
| 6 jobs (the Claude cap) | all pass | 12 / 24 s | 6 |
| 7 jobs | 6 pass, 1 refused by the cap before its box was made (exit 5) | 13 / 24 s | 6 |
| backlog of 12 | all pass, 6 at a time | 11 / 25 s | 6 |
| fan-out, 8 shards (the box ceiling) | pass | 40 s | 8 |

Host memory in use peaked at 19.3 of 30 GB (the pool VM's memory included). Earlier runs on code before the last
reviews passed the same steps (box creation p50/p99 between 12 / 26 s and 16 / 29 s at 6 jobs). The pool starts 8 boxes
and the 9th dies before its sandbox agent is healthy, so the manifest records `pool.max_boxes: 8` and every box creator counts against it.

## Found by running it

- **A fresh pool can provision a broken Claude Code.** Discobox installs the agent once per pool and reuses it; on one new
  pool npm silently skipped the native optional dependency, and every new box got a placeholder `claude`. Clearing the
  pool's cache made it provision again. `scripts/lid/claude_canary.sh` checks a fresh Claude box: `stack_up` repairs
  (one cache clear, only with no other box live), `stack_test (k)` checks, and a Claude job fails at preflight when its
  agent does not run.
- **The pool's box ceiling is 8** (see *Load*).

## Mutation survivors

None changes a pass/fail decision:
- message text, which the tests match by substring;
- default arguments the tests always override;
- subprocess timeouts and output-capture variants that only matter for a hung process;
- `.get(key, default)` defaults for fields that are always written;
- `split(':', 1)` against other splits on `/proc/meminfo` lines, which carry one colon;
- a redundant check repeated by a later, more general one;
- `fan_cap < 1` against `<= 1`, which differs only for a pool that runs one box;
- in `route_lock.py`, mutants inside `self_test()`, which is itself a test;
- in the orphaned-job sweep: the missing-host default in the fan-out audit (no default can end in the internal domain),
  the encoding-error mode for `job.conf`, an unreadable `job.conf` read as a fan-out job (it is then audited as one), and
  the result keys of an unreadable log, which only the sweep's own summary prints. Its audit wrapper's survivors all end
  in a VIOLATION by another path;
- in the unpacker, the public `frombuf` hook (4 with no test) and the negative-size message: the gate's patched Python
  never reaches them. Both are checked on unpatched 3.11 and 3.13 by `tests/test_inprocess.py`.

Two unpacker survivors are real gaps in the tests, not in the code: opening the archive without `r:gz` (which would also
accept plain, bzip2 or xz tars) and reading a member in one call instead of in 1 MB chunks both pass the tests.

## A second look (12/27)

On the published code (`scripts/` and `stack/` byte-identical to `7dc8e3a`):

- **Code that could go.** One read for code that could be removed without a change in behaviour found about 178 of
  roughly 3,347 lines in `scripts/` and `stack/` (5.3%). About two thirds of it is repeated box create, audit and
  remove code, most of that copied across five scripts. None of it was taken.
- **16 hand-planted mutants** on the route lock, the unpacker, the lock check, the idle shutdown, the site file, the
  orphaned-job sweep, the loopback listener check and the job's credential filter, each against the whole gate suite.
  The suite ran on the host, where the two process-table tests in `tests/test_no_autostart.py` fail with a live Discobox
  server (as the Checks table says). The baseline and the first nine mutants ran with those two failing, and a mutant
  counted as caught only on a failure elsewhere; the rest ran with the two left out. 13 mutants were caught. Three
  were not, and each now has a test that fails on it and passes on the published code:
  - the lock check accepting a pin when any one of its hashes is in the lock, rather than all of them
    (`tests/test_inprocess.py`);
  - the idle shutdown powering off after 10 idle minutes instead of 20 (`tests/test_regressions.py`);
  - the idle shutdown counting a box that is waiting for its source, with its runtime stopped, as dead
    (`tests/test_regressions.py`).
- **The suite with those tests**, `tests/gate/suite.sh` in a Discobox box at `4e6ccbb`: 511 passed, no egress.


## Known limits

- `--src-tar` commits the unpacked tree with `git add -A`, which honours the tree's own `.gitignore` files and the box
  user's global ignore file, and the box is built from that commit: a tracked file a `.gitignore` matches never reaches
  the box, and nothing reports it. A caller that needs such files ships them some other way and checks the tree in
  `--setup`.
- When an agent job ends (done, failed or timed out), the work-in-progress export and the copy of the agent's log run
  before the agent's unit is stopped, each bounded only by an hour's timeout; until then the agent keeps running, with
  internet and its token swap.
- A job's exit code is the first failure it hit: a job that ended with 10, 124 or 130 and also had an audit violation or
  a leaked box keeps that code, and the violation shows only in its log (exit 3 is set only on an otherwise passing job).
- `--timeout-min` bounds the agent's run only, not the job: lock waits, the DNS-check box, box creation, setup and
  cleanup are outside it.
- The git ref is passed to `git checkout` without a check that it does not start with `-`; the operator supplies it.
- The audit's check for answers from the cloud metadata server parses an IPv4 host only; an IPv6 literal would not be
  matched (the firewall refuses the box user either way, and the build box has no IPv6 route to it).
- `lid_run.sh`'s `host.refuse_patterns` is matched only against the literal command text it sends. A repo URL, `--allow`
  hosts, and the contents of a prompt, setup or fan-out command file travel inside an encoded archive or on stdin and
  are not checked.
- Two `stack_up` runs at once are not locked against each other: step 0g could create and bind two Claude secrets, and
  the route lock reports that only afterwards (every job then refuses until one is unbound by hand). Run one at a time.
- The host-listener check runs once, at a job's preflight (and in `stack_test` (j)); it covers TCP only, and matches a
  listener to Discobox, passt or ToolHive by process name. A listener opened after the preflight, a UDP one, or one
  whose process takes an expected name is not caught.
- The listener check and the IPv4 firewall cover loopback, wildcards and the host's own address. A listener on another
  local IPv4 address (a docker bridge or a VPN interface, which a stock single-NIC build box doesn't have) is neither
  refused at preflight nor firewalled from the box user; the IPv6 chain has a catch-all for local addresses, the IPv4
  chain does not.
- Setup's credential step (0g) refuses, before it changes anything, a second secret bound as `CLAUDE_CODE_OAUTH_TOKEN`.
  A second secret bound any other way (as another variable, project-wide, or to a pool or a box) is not refused there.
  The route lock catches it only after setup's earlier steps (packages, Discobox, the pool) have run: `stack_up`'s check
  and every job's preflight then fail on it, so no job runs with it.
- When step 0g refuses, `stack_up` does not stop: it installs the rest, runs the Claude canary (`claude --version` in a
  fresh box, with the bindings as they are) and reports the failed route lock at its end.
- `--env` refuses credential-looking names, `CLAUDE_*`/`EPI_*` names, `BASH_ENV` and `ENV`, but not the other names
  bash reads at startup (`SHELLOPTS`, `BASHOPTS`, `PS4` and the like). Such a name changes the worker's shell commands inside the box (for
  example, it could fake the job's DONE poll); the box already runs at the agent's trust, and the operator chooses the
  names.

- A fan-out job's preflight refuses a secret binding on the `shell` harness or project-wide, but not one scoped to a
  pool or a box; the Claude jobs' route lock refuses those. A sandbox still holds only the placeholder, egress is
  deny-by-default and the audit fails the job on any exchange.
- `--tools gateway` on a Claude job does not force the agent to use the gateway.
- Sandboxes reach host loopback ports above 1023 through passt (Discobox needs it for source delivery); `stack_test (j)`
  checks that every such listener belongs to Discobox, passt or ToolHive, and the firewall refuses the ToolHive proxies.
- The box user has passwordless sudo on GCE; the network boundary is by uid.
- DNS lookups from a sandbox are not in the egress audit.
- The idle shutdown checks ssh sessions and job workers first, then lists Discobox boxes (up to 20 s), and powers off
  without checking again. A launch that connects in that gap, on the 4th idle run, is cut off; a job whose worker had started is closed as failed
  after the next boot (exit 98, then the orphaned-job sweep); a launch cut before its worker started leaves no run log, and
  only the desk's launch output (no `started` line) shows it.
- **Every Claude box can reach the tools gateway, not only `--tools` jobs.** A Claude job launched without `--tools`
  on the installed r2 got HTTP 406 from the gateway's `/mcp` (12/29): the firewall admits the gateway port from the
  host's own address, every box's traffic leaves through Discobox's proxy from that address, and Claude boxes run on
  Discobox's default egress. Any Claude job could therefore call the gateway's read tools with the site's GitHub token
  (the token itself stays in ToolHive's container). The gateway's log back to its first start shows no tool call
  other than `stack_test`'s. On the build box the gateway unit is stopped and disabled until the fix (deny the host
  address on the Claude harness, allow it per job with `--tools`, red test first); `stack_test` (b) and (d) fail while
  it is off.
- Claude jobs run on Discobox's default egress. lid adds no rule for private address ranges, and the Claude-job audit
  fails a job only on tool-connector traffic or a metadata-server answer, so a request from a box to another private
  address would be logged as allowed. Whether such a route exists depends on Discobox's defaults and the site's network
  firewall, which this repository doesn't set.
- A command job's audit passes refused requests and let-through requests to Discobox's own pool services
  (`*.discobox.internal`) before its command starts; the orphaned-job sweep accepts let-through requests to those pool
  services at any time.
- IPv6 is absent on the test hosts; the IPv6 rules are written but not exercised by real traffic.
- Whether Discobox's own loopback listeners require authentication is not verified.
- The Claude Code version and ToolHive's isolation images float (`stack/GAPS.md` G10, G14); every job records what ran.
- The box ceiling (8) was measured with fan-out boxes; a mix of Claude and fan-out boxes at 8 was not measured, and why the
  9th box fails inside the pool VM is not identified.
- Right after a host boot, Discobox's listing can briefly report archived boxes as live. Jobs started in that minute are
  refused by the cap, and the orphaned-job sweep can record a false late LEAK against finished jobs whose boxes were
  already archived (seen across many old jobs after one boot; the boxes were not live).
- A worker killed without a host reboot leaves its job open until the next sweep (at most about 7 minutes).
- Very large prompts can hit the shell's argument limit on the ssh command line. `stack_ship` sends the shipped tree (the
  git-tracked files and the site file) as one ssh argument, about 82 KB against Linux's 128 KB limit for one argument;
  a much larger `scripts/lid` would hit it.
- `lid_run.sh` sets no connect timeout; wrap long runs in `timeout`.
- The unpacker's CPU grows with the archive: up to 200,000 entries with 4 KB names cost about 26 s, and a million empty
  gzip members about 5 s. The 512 MB compressed cap on a box's export bounds it.
- The unpacker stops at the first all-zero block, as GNU tar does, so anything after one is ignored. A path over about
  1,500 directories deep is refused (Python's recursion limit); the producer never writes one.
- The sweep judges a fan-out box it audits after a killed worker more leniently than the worker would: every exchange
  must have been refused, but refused attempts after the job started do not fail it (the worker's own cut-off time is not
  carried to the sweep). It reads the box's whole audit into memory, as the worker does.
- A Claude agent is root in its box; the sweep and the worker stop its unit before the audit, but a process it started
  outside that unit could still send between the audit and the archive. The credential route lock still holds then.
- A host shutdown is read from `/run/nologin` or the system state; a job that finishes during a scheduled shutdown that
  is later cancelled is left for the sweep, which closes it as failed.
- If the decoy proof is SIGKILLed, its sink on the host address and its temporary firewall rule (the sandbox user to that
  one port) stay until the next `job-sweep` run (within 5 minutes), which stops the sink and deletes the rule from the
  record the script wrote before making either; a rule it cannot confirm gone stays recorded and fails the sweep. The
  sink is sent TERM and not waited for. In that window, and for the whole of any decoy proof run, a job's preflight
  and `stack_test` (j) refuse, since the sink is a listener on the host address (by design: the rule opens that port
  to the box user).
- Whole-tree review of `68e7c96`, recorded and not changed:
  - Finding a box by its source path (a create cut short) compares the job's logical path with what Discobox records;
    they differ only if `~/scratch` is a symlink, which it is not on the build box.
  - A box missing from a listing is taken as archived (a probe record is then dropped). Right after a boot, a listing
    that leaves out an unavailable pool's boxes could drop the record of a box that is still live.
  - Two `stack_ship` runs at once race on `~/stack/repo.new`; one desk ships at a time.
  - Smaller: `disco_job.sh` caps itself at 6 live boxes (a constant), not at `pool.max_boxes` as the other creators do;
    `job_sweep` tells a fan job by the substring `SHARDS=` in its `job.conf`; the workers set `XDG_RUNTIME_DIR` to
    `/run/user/1000` (the box user's uid on the build box); deadlines are wall-clock times, so a clock stepped back
    lengthens them.
- If the IPv6 firewall cannot load, `stack_up` stops at that step without saying so (jobs refuse to start, because the
  firewall is inactive).
- A Claude job whose box will not archive after a successful export reports the leak as `export exit 3 (unexpected)`;
  the export's files are complete. Seen on the build box after a server restart.
- After the Discobox server restarts, a cleanup waits for it to answer a listing, not for it to have re-read every pool;
  an audit that still comes back incomplete on its second try is recorded as a violation (it fails safe).
- A server that dies and stays down for the whole of a cleanup's 3-minute wait leaves that job's boxes for the
  orphaned-job sweep, recorded as leaks.
- Smaller items from the reviews: an unreadable status poll is excused by a fault window by its start time only; a box
  create the client timed out may still finish on the server after the cleanup's listing; the canary's failed-create
  cleanup removes any box that appeared under the lock, including one made by hand in that window; `stack_test` waits for
  its foreground command before acting on TERM.
