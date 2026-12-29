# lid

lid runs AI coding agents on your code, unattended, without giving them your keys. It is assembled from
[Discobox](https://github.com/discobox-ai/discobox), [agentgateway](https://github.com/agentgateway/agentgateway) and
[ToolHive](https://github.com/stacklok/toolhive) under a pinned manifest; what was built is the part between them: the
route lock, the decoy proof (a test that the real key never reaches anything but Anthropic), the manifest and `stack_up`, and the job drivers. Each job gets a throwaway sandbox with
no credentials in it. The one key the agent needs, for Claude's API, is added outside the sandbox on the way out, and only
on requests to Anthropic. Every web request a sandbox makes is logged, and the machine turns itself off when nothing is
running.

## The problem

An agent working on its own needs a key to call its model, and often access to tools such as GitHub. If those keys sit
inside the agent's environment, anything the agent runs can read them and send them anywhere: a bad dependency, an
instruction hidden in an issue it reads, or a plain mistake. lid keeps the keys out of the agent's reach instead of
trusting the agent with them.

## How it works

```
your machine ──ssh──▶ build box (a cloud VM, off when idle)
                        │
                        ├─ sandbox, one per agent job: the agent and your code, with a placeholder for the key
                        │     │  every request leaves through
                        │     ▼
                        │  Discobox's proxy ── placeholder swapped for the real token ──▶ api.anthropic.com only
                        │     │  (anything else goes out with no token, and is logged)
                        │     ▼
                        └─ gateway (read-only tools) ──▶ ToolHive tool servers, which hold the GitHub token
```

The Claude token is swapped in at Discobox's proxy, outside the sandbox, and only on requests to `api.anthropic.com`;
the one other credential, a read-only GitHub token, lives with its tool server in ToolHive and is reached only through
agentgateway, so the agent gets an address, never a key. Another model provider's key could be swapped the same way, but
the route lock covers only the Claude token and only `api.anthropic.com`, and fails if any other secret is bound to the
agent, so adding a provider means changing the lock itself.

- **Sandbox.** Each agent job runs in its own throwaway sandbox made by [Discobox](https://github.com/discobox-ai/discobox): an
  isolated container inside a small virtual machine that Discobox runs for all jobs. It is created for the job and
  archived when the job ends.
- **Placeholder and swap.** Where the agent expects its Claude token, the sandbox holds a placeholder (Discobox calls it a
  sentinel). Discobox's proxy, outside the sandbox, replaces it with the real token as a request leaves. The real token
  never enters the sandbox.
- **Route lock.** The token has a list of places it may be sent, and that list is exactly `api.anthropic.com`. It is set
  on the secret and on its link to the agent, and a job refuses to start if either says anything else. Sent anywhere
  else, the placeholder is refused or arrives as itself; the real token goes only to `api.anthropic.com`.
- **No stored key on the box.** By default the Claude token comes from workload identity federation: the build box's own
  cloud identity is exchanged for a short-lived token, refreshed on a timer, and no long-lived API key exists anywhere
  (ADR 26-11-02-001). A site can instead set `components.discobox.claude_credential: subscription`: the token is then a
  Claude subscription setup-token kept in Secret Manager and read by a separate system user on each refresh; lid's
  scripts never write it to disk (Discobox keeps the current token to swap it in, as it does in either mode). Either
  way the route lock above is the same. Before its own credential step (0g) changes anything, setup refuses a second secret bound as
  `CLAUDE_CODE_OAUTH_TOKEN`; a second secret bound any other way (as another variable, project-wide, or to a pool or a
  box) is not refused there, and is caught by the route lock only after setup's changes, when `stack_up`'s check and
  every job's preflight fail on it. The earlier setup steps (packages, Discobox, the pool) have run by then, and `stack_up`
  carries on after the refusal and reports the failed route lock at its end.
- **Tools through one gateway.** Agents call tools over MCP (Model Context Protocol, the standard way an agent talks to a
  tool). A job that asks for tools is given one address, [agentgateway](https://github.com/agentgateway/agentgateway), which
  refuses write tools and logs every call. Behind it, [ToolHive](https://github.com/stacklok/toolhive) runs each tool
  server in its own container ([Podman](https://github.com/podman-container-tools/podman), rootless) and keeps that
  tool's credential there, so the job gets an address, never a token. A Claude job that did not ask for tools can
  reach that address too (see Known limits in VERIFICATION.md); on our build box the gateway is off until that is fixed.
- **Checks before a job starts.** An agent job also refuses to start unless the host firewall is up (the cloud
  metadata server refuses the box user, which Discobox's proxy runs as), no unexpected TCP listener is open on loopback,
  a wildcard or the host's own address (checked once, at launch, by process name; other local addresses are not checked),
  and the token refresh timer is running.
- **Audit.** Every web request a sandbox makes through Discobox's proxy is logged (DNS lookups are not, nor a box's
  direct reach to host loopback ports above 1023 through passt, which the listener check keeps closed while jobs run). A job fails if the log
  shows traffic it should not have: for an agent job, any tool-connector traffic or any answer from the cloud
  metadata server; for a command job, any request once its command starts (before then, refused requests and Discobox's own pool services pass). A log that cannot
  be read counts as a failure.
- **Upkeep on the box.** Three things run on their own. `idle_shutdown.sh` (root cron, every 5 minutes) powers the
  box off after 15 to 20 minutes with no ssh session, job, live sandbox or load. `discobox-ensure.timer` starts the
  Discobox server at boot and checks every 15 seconds; nothing else may start one, because a second server shuts
  the first down and kills every running job. `job-sweep.timer` (every 5 minutes) audits, archives and closes a job
  whose worker died, and archives a check script's box whose script died, saving its audit without judging it (the
  saved audit is checked only for being complete). A box made between a create and its record (a SIGKILL, an OOM kill or
  a reboot mid-create) is still found if it is an agent job's (by its source path) or a fan-out box (by name); a
  DNS-check, canary or probe box made that way is not swept.

What leaves the box: never the token. It is added outside the sandbox, on the way out, and goes only to
`api.anthropic.com`. A job's code and output could leave, though: an agent sandbox can reach the internet while the agent
runs (Discobox's default, which lets a box install what it needs at boot).

## Two kinds of job

- **Agent jobs** (`scripts/monitor/disco_job.sh`): give it a public repo URL (or a tarball), a git ref and a prompt file.
  It clones the code, runs Claude Code headless in a sandbox, exports the agent's commits as patches, saves the audit
  summary and archives the sandbox. It refuses to start while 6 or more boxes of any kind are live (fan-out, DNS-check and probe boxes count); fan-out
  jobs alone can fill the pool to its ceiling of 8. Its options are in the script's header (`--env`, `--allow`,
  `--setup`, `--timeout-min` (1 to 9999), `--tools gateway`, `--src-tar`). `--env` refuses credential-looking names and
  values, and any `EPI_*` name but `EPI_PLUGIN_DIR`. `--inline-prompt` (off by default) sends the prompt file's text
  itself as the agent's first request, as one argument to `claude -p` (at most 100 KB, not starting with `-`, with no
  NUL byte), for a plugin that accepts its owner's acknowledgment only in the request and never from a file.
- **Command jobs** (`scripts/monitor/disco_fan.sh`): no agent, no credential and no internet. A command such as a test
  suite is split across up to 8 sandboxes, and the results come back as an archive that is unpacked strictly.

An agent job's result is the last `== <stage> exit N (why)` line of its `logs/run.log`. The codes:
- **3**: the job itself finished, but its audit shows a violation, or its sandbox would not archive (a leak).
- **4**: refused at preflight: the credential's route lock, the host firewall, a host listener a sandbox could reach,
  the token refresh, or the `--tools` gateway.
- **5**: no room: the box-cap lock was not free in 30 minutes, the box listing could not be read, or 6 boxes are live.
- **6**: the clone, the ref or the `--src-tar` unpack failed.
- **7**: the sandbox failed: it could not be made or reached, Claude Code does not run in it, or the pool DNS check's
  own sandbox (or the listing it takes first) failed.
- **8**: the setup script failed, or the sandbox went away under the agent.
- **9**: the prompt, the tool config or the agent launch could not be put in the sandbox.
- **10**: the agent ended without writing DONE.
- **11**: the export of the agent's commits failed or was refused.
- **12**: pool DNS or egress refusal (stack/GAPS.md G16). Before the job's sandbox is made, a sandbox of the check's
  own fetches a public name through the pool twice, a minute apart; any answer but a 200 gives 12: a failed lookup (502),
  the proxy refusing by policy (403, 407) or no answer at all. For a dead DNS the fix is to restart the pool by the boot
  path. This path has been run only against a fake Discobox and a fake resolver.
- **124**: the agent's time limit ran out (`--timeout-min` times the agent's run only, from its launch; the waits,
  checks, box creation, setup and cleanup around it are not counted). **130**: the worker got a signal (INT, TERM or HUP). **98**: the host was
  shutting down; **99**: the worker died and the orphaned-job sweep closed the job.

## How it is checked

- `scripts/lid/stack_test.sh` runs checks from inside a locked sandbox: no credential in its environment or files; no
  internet; tools reachable only through the gateway; write tools absent and refused; the gateway's own traffic
  confined; a clean audit. A second, separate sandbox allowed only `example.com` then checks that the proxy can still
  look up and reach a public name, twice a minute apart.
- `scripts/lid/decoy_proof.sh` has a sandbox send its own placeholder to a listener on the host, three ways (as a
  `Bearer` header, as an `x-api-key` header and in a JSON body). It passes only if the real token never arrives.
- `scripts/lid/route_lock.py --self-test` covers the route lock's cases.

How it was verified, and what that found, is in [`docs/HOW-IT-WAS-VERIFIED.md`](docs/HOW-IT-WAS-VERIFIED.md). What has been
tested, how, and what hasn't, is in `VERIFICATION.md`. The full set of checks ran on the pre-publication code. The
changes since (r2: check scripts' own sandboxes swept if the script dies, the Claude credential mode, the pool DNS
check) were checked by a smaller set, and run live on the build box on 12/28 from `cc8899a`; the fixes made after that
run were installed and checked live on 12/29 from `4521eaf`. `VERIFICATION.md` says which checks ran on what.

## Capacity (measured, see `VERIFICATION.md`)

These figures were measured on `bb9e26b`, before each Claude job made a pool DNS check box of its own; they were not
measured again. That box, and every fan-out box, counts against the same limits as the jobs' own boxes while it lives.

- On the default pool (6 vCPU, 20 GiB, an n1-standard-8 host) at most **8 sandboxes run at once**: the 9th dies before
  it is healthy. The manifest records this as `pool.max_boxes`, and everything that creates a sandbox counts against it
  under one lock.
- **Agent jobs:** up to 6 live boxes, the DNS check's boxes included; a 7th is refused before it starts. lid does not queue jobs: a 7th
  concurrent job exits 5 before its box is made. A backlog of 12, fed 6 at a time by the caller, drains with no failure.
- **Command jobs:** up to 8 shards (the sandbox ceiling), and `shards x workers` up to 2 x the pool's vCPUs.
- Creating a sandbox took p50 12 s and p99 24 s with 6 at once (between 12 / 26 s and 16 / 29 s in earlier runs); host
  memory in use peaked at 19.3 of 30 GB, the pool VM included.

## Standing one up

**Requirements.** lid is built for one setup and tested only on it: a Google Compute Engine VM reached over IAP ssh, an
Anthropic workload identity federation rule for the Claude credential, and the Discobox, ToolHive and agentgateway
versions pinned in `stack/stack.yaml`. Other clouds or credential schemes would need changes.

1. **A GCE VM:** Debian 12, n1-standard-8, `--enable-nested-virtualization`, no external address (IAP ssh only), and a service account of its own.
2. **An Anthropic workload identity federation rule** that trusts that service account. Put its four ids in `~/.config/anthropic_wif.env` on the box. (With `claude_credential: subscription` and `subscription_secret_ref` in the site file, a Claude setup-token in Secret Manager takes its place; that mode's scripts are tested here, but setting one up from nothing has not been run.)
3. **`stack/site.yaml`,** from the example.
4. **Set it up, load the GitHub token, and test:**
   ```
   bash scripts/lid/stack_up.sh
   pbpaste | bash scripts/lid/stack_secret.sh github-readonly --expires YYYY-MM-DD   # a read-only GitHub token
   bash scripts/lid/stack_test.sh
   bash scripts/lid/decoy_proof.sh
   ```
   `stack_up` prints the Discobox install ids on its first run; record them in `site.yaml`.

**Other services on the build box.** While box jobs run, nothing else on the build box may listen on a TCP port above
1023 on loopback (127.x, `::1`) or on every address (`0.0.0.0`, `*`, `::`). Sandboxes reach the host's high loopback
ports through passt, the pool's network forwarder, so such a port is open to every job. Use a unix socket, or stop the
service before running jobs. Only Discobox's, passt's and ToolHive's own listeners (and systemd-resolved's on 5355) are
expected. Both job drivers check this once, at preflight (TCP only, matching a listener to its owner by process name),
and refuse to start, with exit 4 and "unexpected host listener(s) a
box could reach", when anything else is listening (`scripts/lid/loopback_listeners.py`; `stack_test (j)` checks the
same). On 12/27 a Postgres container another project ran under podman on `127.0.0.1:55439` stopped jobs this way.

## What's in the repo

- `stack/stack.yaml`: the manifest. Every component is pinned by tag, commit and sha256, with the rules it must keep.
- `stack/site.example.yaml`: your site's own values (box name, GCP project and zone, address, user, commit identity;
  the Discobox pool and secret ids `stack_up` prints; `claude_credential`, and for the subscription mode
  `subscription_secret_ref`, the project and Secret Manager secret holding the setup-token). Copy it to
  `stack/site.yaml`, which is not committed; every value is checked against a fixed pattern when it is read.
  `tests/test_site_values.py` keeps site values out of the tree; in a clean clone (no site file) it checks only that no
  file holds a Discobox id of the real shape or a `/Users/<name>` path.
- `stack/DESIGN.md`: what runs now. `stack/GAPS.md`: known gaps. `stack/TEST_LOG.md`: test runs.
- `scripts/lid/`:
  - `stack_up.sh` brings a Debian 12 VM to the state the manifest describes, and changes nothing on a second run; run
    one at a time, since two at once are not locked against each other (this
    release was run on an existing build box, where it converged; the run from a blank VM was last done on the previous
    release, `bb9e26b`);
  - `discobox_up.sh` (step 0 of `stack_up`) installs and configures Discobox;
  - `stack_test.sh`, `decoy_proof.sh`, `route_lock.py`: the checks above;
  - `stack_check.sh` compares the pins with upstream releases and advisories, and the box with the manifest;
  - `stack_secret.sh` loads the GitHub token into ToolHive's encrypted store from stdin;
  - `idle_shutdown.sh` powers the box off after 15 to 20 minutes idle.
- `scripts/monitor/`: the two job drivers above.
- `scripts/lid_run.sh`: the only path from your machine (called "the desk" in the scripts) to the box, over IAP ssh. It
  checks the remote hostname before running anything. `host.refuse_patterns` is matched against the literal command
  text it sends, and nothing else: a repo URL, `--allow` hosts, and the contents of a prompt, setup or fan-out command
  file travel encoded or on stdin, and are not checked.
- `docs/adr/`: the decisions and their reasons.

## Decisions

| ADR | Decision |
|---|---|
| [26-11-02-001](docs/adr/26-11-02-001-build-box-claude-credential-by-workload-identity.md) | Claude credential by workload identity federation; no static key exists |
| [26-11-02-002](docs/adr/26-11-02-002-box-jobs-headless-parallel-principal-authored.md) | Jobs run the agent headless, up to six in parallel, with commits authored as the box owner |
| [26-11-03-001](docs/adr/26-11-03-001-compose-by-default-pinned-stack-manifest.md) | Compose by default: assembled from upstream open source under a pinned manifest |
| [26-11-03-002](docs/adr/26-11-03-002-toolhive-tool-layer-behind-discobox.md) | ToolHive is the tool layer; credentials stay outside the sandbox |
| [26-11-03-003](docs/adr/26-11-03-003-heavy-work-on-the-box-and-idle-shutdown.md) | Heavy work runs on the box, and the box powers itself off when idle |
| [26-11-03-004](docs/adr/26-11-03-004-agentgateway-mcp-gateway-layer.md) | agentgateway is the MCP front door |
| [26-11-06-001](docs/adr/26-11-06-001-command-jobs-fan-out-across-discobox.md) | Command jobs fan out across Discobox sandboxes, with no agent and no credential |
| [26-11-10-001](docs/adr/26-11-10-001-discobox-019-provisioning-defaults-route-lock.md) | Discobox 0.19: agent sandboxes run Discobox's own defaults; the credential route is the lock |
| [26-11-17-002](docs/adr/26-11-17-002-box-stands-up-from-the-repo.md) | The build box stands up from the repo on a blank VM |

The story behind this repo is on epistemic.sh: [lid](https://epistemic.sh/repos/lid/). It opens from
[what it can't do](https://epistemic.sh/repos/what-it-cant-do/), which ties this repo to the others.

## Feedback

Corrections are wanted, on the route lock and the sandbox claims most of all: that the real token goes only to
`api.anthropic.com`, and that nothing inside a sandbox can read it. `VERIFICATION.md` says what was checked and ends
with the known limits.

- Open an issue on this repository, one point per issue, citing the section of `VERIFICATION.md` or the file and
  line. A one-line "`scripts/lid/route_lock.py`, the lock passes when ... because ..." is enough.
- If something does not run, paste the command and the output.
- If a statement here reads stronger than its evidence, say which one. That is the most useful kind.

Every correction is fixed with a failing check first where one is possible, and is credited in
`VERIFICATION.md` unless you ask otherwise.

## License

Apache-2.0.
