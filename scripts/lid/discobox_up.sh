#!/bin/bash
# discobox_up.sh: install and configure Discobox on the box from nothing, to stack/stack.yaml (ADR 26-11-17-001).
# Run ON the box by stack_up.sh (step 0); idempotent, so a box that already has each piece only gets checked.
# Everything is pinned in the manifest: the client and server by sha256, Nix by its installer's sha256, and the libkrun
# runtime by the Discobox commit's flake. Two inputs are not in the repo, because they belong to the box's owner:
#   ~/.config/anthropic_wif.env   the four non-secret Anthropic WIF ids (ADR 26-11-02-001); copied in by the operator
#   the Anthropic federation rule must already trust this box's service account (it is keyed on the account, not the VM)
# (both only in the default wif credential mode; in subscription mode, the setup-token in Secret Manager instead)
# Never prints a secret.
set -euo pipefail
R=$HOME/stack/repo; Y=$R/stack/stack.yaml; L=$R/scripts/lid
get(){ python3 "$L/stack_units.py" "$Y" get "components.discobox.$1" "${@:2}"; }
ok(){ echo "ok    $*"; }; chg(){ echo "set   $*"; }; die(){ echo "FAIL  $*"; exit 1; }
export XDG_RUNTIME_DIR=/run/user/$(id -u) PATH=$HOME/.local/bin:/nix/var/nix/profiles/default/bin:$PATH
TAG=$(get pin.tag); SHA=$(get pin.sha)

# 0a. The server user: lingering (the server socket lives under XDG_RUNTIME_DIR) and in kvm (libkrun opens /dev/kvm).
[ -c /dev/kvm ] || die "/dev/kvm missing: create the VM with --enable-nested-virtualization"
loginctl show-user "$USER" -p Linger | grep -q yes || { sudo loginctl enable-linger "$USER"; chg "linger"; }
getent group kvm | grep -qw "$USER" || { sudo usermod -aG kvm "$USER"; chg "kvm group"; }
if ! id -nG | grep -qw kvm; then exec sg kvm -c "bash $L/discobox_up.sh"; fi   # pick up the new group in this run
ok "server user: linger, kvm"
# The server runs as a unit of this user's systemd manager (app.slice/discobox-server-*.service), so it has the manager's
# groups. A manager started before this user joined kvm (linger starts it at once) can't give it /dev/kvm (fresh box, 11/17):
# restart the manager once; its enabled user units come back, and the next client call relaunches the server with kvm.
KG=$(getent group kvm | cut -d: -f3); M=$(pgrep -u "$USER" -x systemd | head -1 || true)
if [ -n "$M" ] && ! grep -E '^Groups:' "/proc/$M/status" | tr -s ' \t' '\n' | grep -qx "$KG"; then
  sudo systemctl restart "user@$(id -u).service"; sleep 3; chg "user manager restarted to pick up kvm"
fi

# 0b. Nix (multi-user), from the pinned installer; only to build the libkrun runtime, which Debian 12 can't package.
if ! command -v nix >/dev/null; then
  U=$(get install.nix.installer); want=$(get install.nix.sha256); f=$(mktemp)
  curl -sSfL "$U" -o "$f"; got=$(sha256sum "$f" | cut -d' ' -f1); [ "$got" = "$want" ] || die "nix installer sha256 $got != $want"
  sh "$f" --daemon --yes >/tmp/nix-install.log 2>&1 || die "nix install (see /tmp/nix-install.log)"; rm -f "$f"; chg "nix $(nix --version)"
fi
ok "$(nix --version)"

# 0c. The libkrun runtime (libkrun with block + network support, and passt), from the pinned Discobox commit's flake.
RT=$HOME/discobox-libkrun-runtime
if [ ! -e "$RT/lib/libkrun.so.1" ] || [ ! -x "$RT/bin/passt" ]; then
  nix --extra-experimental-features 'nix-command flakes' build "github:discobox-ai/discobox/$SHA#libkrun-runtime" \
    --out-link "$RT" >/tmp/libkrun-build.log 2>&1 || die "libkrun runtime build (see /tmp/libkrun-build.log)"; chg "libkrun runtime $(readlink -f "$RT")"
fi
ok "libkrun runtime $(basename "$(readlink -f "$RT/lib")")"

# 0d. The client, by sha256, straight from the release; the client stages its own server, checked by sha256 too.
B=$HOME/.local/bin/discobox; want=$(get install.client.sha256)
if [ ! -x "$B" ] || [ "$(sha256sum "$B" | cut -d' ' -f1)" != "$want" ]; then
  mkdir -p "$(dirname "$B")"; f=$(mktemp)
  curl -sSfL "https://github.com/discobox-ai/discobox/releases/download/$TAG/discobox-linux-amd64" -o "$f"
  got=$(sha256sum "$f" | cut -d' ' -f1); [ "$got" = "$want" ] || die "discobox client sha256 $got != $want"
  install -m 0755 "$f" "$B"; rm -f "$f"; chg "discobox client $TAG"
fi
discobox --auto-start-server=false admin server stage >/dev/null 2>&1 || true
# A server already running at another version (a pin move) keeps running until stopped; stop it so the next call launches
# the staged one. Boxes keep their state across a server restart.
rv=$(discobox --auto-start-server=false version 2>&1 | awk '/server version/{print $NF}')
if [ -n "$rv" ] && [ "$rv" != unavailable ] && [ "$rv" != "$TAG" ]; then discobox --auto-start-server=false admin server shutdown >/dev/null 2>&1 || true; sleep 5; chg "server $rv stopped for $TAG"; fi
SV=$(ls "$HOME/.local/state/discobox/server/linux-amd64/$TAG/"* 2>/dev/null | head -1)
[ -n "$SV" ] && [ "$(sha256sum "$SV" | cut -d' ' -f1)" = "$(get install.server.sha256)" ] || die "discobox server for $TAG missing or not the pinned sha256 ($SV)"
# The only place lid starts a server, and only when none runs (discobox_ensure.sh); every other call refuses to start one.
bash "$(dirname "$0")/discobox_ensure.sh"; for _ in $(seq 1 30); do discobox --auto-start-server=false admin providers ls >/dev/null 2>&1 && break; sleep 2; done
dv=$(discobox --auto-start-server=false version 2>&1 | awk '{print $NF}' | sort -u | tr '\n' ' '); [ "$dv" = "$TAG " ] || die "discobox versions: $dv (pin $TAG)"
ok "discobox $TAG (client + server by sha256)"

# 0e. Providers: the libkrun one is the only enabled provider; Docker (the Linux default, with no daemon here) is disabled.
J(){ discobox --auto-start-server=false "$@" -o json; }
prov=$(J admin providers ls | python3 -I -c 'import json,sys; d=json.load(sys.stdin).get("providers") or []; print(" ".join("%s:%s:%s" % (p["id"],p["type"],int(bool(p.get("disabled")))) for p in d))')
kid=$(tr ' ' '\n' <<<"$prov" | awk -F: '$2=="libkrun"{print $1; exit}')
if [ -z "$kid" ]; then
  kid=$(J admin provider create --type libkrun --name libkrun --libkrun-path "$(readlink -f "$RT/lib/libkrun.so.1")" \
        --passt-path "$(readlink -f "$RT/bin/passt")" --vcpus "$(get pool.vcpus)" --memory-mi-b "$(( $(get pool.memory_gib) * 1024 ))" \
        --data-disk-gi-b "$(get provider.data_disk_gib)" --cache-disk-gi-b "$(get provider.cache_disk_gib)" | python3 -I -c 'import json,sys; print(json.load(sys.stdin)["id"])')
  chg "libkrun provider $kid"
fi
for p in $prov; do IFS=: read -r id ty dis <<<"$p"; [ "$ty" != libkrun ] && [ "$dis" = 0 ] && { discobox --auto-start-server=false admin provider update "$id" --disabled >/dev/null && chg "provider $ty disabled"; }; done
ok "provider libkrun $kid"

# 0f. One pool on it, the default, agents over plain HTTP inside the VM (as the 10/24 install).
PN=$(get pool.name)
pid=$(J admin pools ls | python3 -I -c 'import json,sys; n=sys.argv[1]; d=json.load(sys.stdin).get("pools") or []; print(next((p["id"] for p in d if p["name"]==n), ""))' "$PN")
if [ -z "$pid" ]; then
  pid=$(J admin pool create "$PN" --provider "$kid" --disable-agent-endpoint-tls | python3 -I -c 'import json,sys; print(json.load(sys.stdin)["id"])'); chg "pool $PN $pid"
fi
# Ours is the project default; any other pool (Discobox's auto-made Docker "Default", stuck with no daemon) is removed.
discobox --auto-start-server=false admin pool set-default "$pid" >/dev/null
for o in $(J admin pools ls | python3 -I -c 'import json,sys; k=sys.argv[1]; print(" ".join(p["id"] for p in json.load(sys.stdin).get("pools") or [] if p["id"]!=k))' "$pid"); do
  discobox --auto-start-server=false admin pool rm "$o" >/dev/null 2>&1 && chg "removed pool $o" || echo "warn  could not remove pool $o"
done
for i in $(seq 1 90); do r=$(J admin pools get "$pid" | python3 -I -c 'import json,sys; print(json.load(sys.stdin).get("ready"))'); [ "$r" = True ] && break; sleep 10; done
[ "$r" = True ] || die "pool $pid not ready after 15 min"
ok "pool $PN $pid ready"

# 0f2. claude-code is the project's default harness: disco_job's create request names no harness (10/24 by hand; fresh box 11/17).
# The NAME column has spaces ("Claude Code"), so match the DEFAULT "yes" on the claude-code row, not a column number.
discobox --auto-start-server=false admin harnesses ls 2>/dev/null | awk '$2=="claude-code"' | grep -qw yes || { discobox --auto-start-server=false admin harness set-default claude-code >/dev/null && chg "default harness claude-code"; }
ok "default harness claude-code"

# 0g. The Claude credential: refresh script, a token secret routed only to api.anthropic.com, and its harness binding.
# site.yaml components.discobox.claude_credential picks the route (claude_cred.sh): wif (default; the plan's API credits)
# or subscription (a setup-token in Secret Manager at the site's subscription_secret_ref; ADR 26-11-02-001 amendment). The step never rewrites a secret to
# the other route. Minting runs as its own system user: the box user needs no instance credentials, so the host firewall
# keeps it off the cloud metadata server (defense in depth).
CRED=$(bash "$L/claude_cred.sh" "$Y") || die "components.discobox.claude_credential is not wif or subscription"
MODE=$(sed -n 's/^MODE=//p' <<<"$CRED"); SCRIPT=$(sed -n 's/^SCRIPT=//p' <<<"$CRED"); OTHER=$(sed -n 's/^OTHER=//p' <<<"$CRED"); REFRESH=$(sed -n 's/^REFRESH=//p' <<<"$CRED")
if [ "$MODE" = wif ]; then SN=$(get claude_secret_name); TTL=5m; else SN="Claude subscription (setup-token)"; TTL=1h; fi
# Read-only lookups and refusals first, before any user, script, sudo rule or secret is touched (a refusal after the sudo
# rule was narrowed would leave the live secret's refresh command unpermitted). The manifest's id wins when it exists on
# this server (the running box's secret predates the name); else by name; else none yet.
want=$(get claude_secret --optional)
sid=$(J secret ls | python3 -I -c 'import json,sys; w,n=sys.argv[1:]; d=json.load(sys.stdin).get("secrets") or []; ids=[s["id"] for s in d]; print(w if w in ids else next((s["id"] for s in d if s["name"]==n), ""))' "$want" "$SN")
rc_now=; [ -z "$sid" ] || rc_now=$(J secret get "$sid" | python3 -I -c 'import json,sys; print(" ".join(json.load(sys.stdin).get("refreshCommand") or []))')
# A secret that refreshes from the other mode's script (the site's claude_secret names it, but claude_credential is
# unset or says otherwise), or a second secret already bound as the agent's token (with no secret yet, any is a second).
case "$rc_now" in *"$OTHER"*) die "claude secret $sid refreshes from $OTHER but the site's mode is $MODE: set components.discobox.claude_credential (or claude_secret) in stack/site.yaml; never rewritten across modes";; esac
# An allowlist: an existing secret's command is rewritten below only when it already runs this mode's script (an older
# path to it). Anything else (none, a static value, a custom command) is refused, and not printed: it may hold a secret.
[ -z "$sid" ] || case "$rc_now" in *"$SCRIPT"*) ;; *) die "claude secret $sid refreshes from something other than this mode's $SCRIPT: never rewritten; look at it by hand";; esac
other=$(J admin binding ls | python3 -I -c 'import json,sys; s=sys.argv[1]; print(" ".join(b["secretId"] for b in json.load(sys.stdin).get("secretBindings") or [] if b.get("envVar")=="CLAUDE_CODE_OAUTH_TOKEN" and b.get("secretId")!=s))' "$sid")
[ -z "$other" ] || die "another secret is bound as CLAUDE_CODE_OAUTH_TOKEN ($other) while $MODE wants ${sid:-a new secret}: unbind it by hand (ADR 26-11-02-001 amendment), never two"
# Where the subscription setup-token lives is the site's (validated by stack_site.py), never a value in this repo.
SUBP=$(get subscription_secret_ref.project --optional); SUBS=$(get subscription_secret_ref.secret --optional)
[ "$MODE" = wif ] || { [ -n "$SUBP" ] && [ -n "$SUBS" ]; } || die "subscription mode needs components.discobox.subscription_secret_ref (project, secret) in stack/site.yaml"
[ "$MODE" = wif ] &&{ [ -s "$HOME/.config/anthropic_wif.env" ] || sudo test -s /etc/epistemic-stack/anthropic_wif.env || die "~/.config/anthropic_wif.env missing (the operator copies in the four WIF ids)"; }
id epi-wif >/dev/null 2>&1 || { sudo useradd --system --no-create-home --shell /usr/sbin/nologin epi-wif; chg "system user epi-wif"; }
sudo install -d -m 0755 /etc/epistemic-stack /usr/local/libexec/epistemic
[ -s "$HOME/.config/anthropic_wif.env" ] && { sudo install -m 0640 -o root -g epi-wif "$HOME/.config/anthropic_wif.env" /etc/epistemic-stack/anthropic_wif.env; rm -f "$HOME/.config/anthropic_wif.env"; chg "WIF ids moved to /etc/epistemic-stack (root:epi-wif 0640)"; }
MINT=/usr/local/libexec/epistemic/wif_token.sh
sudo cmp -s "$L/wif_token.sh" "$MINT" || { sudo install -m 0755 -o root -g root "$L/wif_token.sh" "$MINT"; chg "$MINT"; }
SUB=/usr/local/libexec/epistemic/sub_token.sh
# The site's project and secret rendered into the root-owned copy (not writable by the box user without sudo, which it
# has on GCE: this keeps site values out of the repo, it is not a boundary); with none set (wif mode) the placeholders
# stay and that copy refuses to run.
SUBR=$(mktemp); sed -e "s/@SUB_PROJECT@/${SUBP:-@SUB_PROJECT@}/" -e "s/@SUB_SECRET@/${SUBS:-@SUB_SECRET@}/" "$L/sub_token.sh" > "$SUBR"
sudo cmp -s "$SUBR" "$SUB" || { sudo install -m 0750 -o root -g epi-wif "$SUBR" "$SUB"; chg "$SUB"; }; rm -f "$SUBR"
# Only the mode's script: in wif mode the sudo rule does not let the box user ask epi-wif for the subscription token,
# and the reverse (it narrows the rule; the box user's own sudo on GCE is not a boundary).
TOKEN=/usr/local/libexec/epistemic/$SCRIPT
SUDO_RULE="$USER ALL=(epi-wif) NOPASSWD: $TOKEN \"\""
echo "$SUDO_RULE" | sudo cmp -s - /etc/sudoers.d/epistemic-wif || { echo "$SUDO_RULE" | sudo tee /etc/sudoers.d/epistemic-wif.new >/dev/null; sudo chmod 0440 /etc/sudoers.d/epistemic-wif.new; sudo visudo -cqf /etc/sudoers.d/epistemic-wif.new && sudo mv /etc/sudoers.d/epistemic-wif.new /etc/sudoers.d/epistemic-wif; chg "sudo rule: $USER -> epi-wif $TOKEN"; }
if [ "$MODE" = wif ]; then
  sudo -n -u epi-wif "$MINT" >/dev/null || die "the WIF mint could not mint a token (federation rule, service account, or ids)"
  ok "WIF token mints"
else
  # The value never reaches this shell's output: only its shape is checked.
  sudo -n -u epi-wif "$SUB" 2>/dev/null | python3 -I -c 'import re,sys; sys.exit(0 if re.fullmatch(r"sk-ant-oat01-[A-Za-z0-9_-]{60,}", sys.stdin.read().strip()) else 1)' \
    || die "the subscription token could not be read from Secret Manager ($SUBP/$SUBS) or has the wrong shape"
  ok "subscription token readable"
fi
if [ -z "$sid" ]; then
  sid=$(J secret create --name "$SN" --type token --refresh-command "$REFRESH" --ttl "$TTL" \
        --format 'sk-ant-oat01-{base64url:95}' --route api.anthropic.com --max-binding-ttl forever | python3 -I -c 'import json,sys; print(json.load(sys.stdin)["id"])')
  chg "claude secret $sid"; rc_now=$REFRESH
fi
# The refresh command: the WIF ids already moved to /etc, so an old command would fail from here on.
[ "$rc_now" = "$REFRESH" ] || { discobox --auto-start-server=false secret update "$sid" --refresh-command "$REFRESH" >/dev/null && chg "claude secret refresh command -> $REFRESH"; }
nb=$(J admin binding ls | python3 -I -c 'import json,sys; s=sys.argv[1]; print(sum(1 for b in json.load(sys.stdin).get("secretBindings") or [] if b.get("secretId")==s))' "$sid")
[ "$nb" -gt 0 ] || { discobox --auto-start-server=false secret bind "$sid" --harness claude-code --as CLAUDE_CODE_OAUTH_TOKEN --route api.anthropic.com --for forever >/dev/null; chg "binding claude-code CLAUDE_CODE_OAUTH_TOKEN"; }
# The harness's configured files (stack/discobox/claude-code/): settings, and a credentials file whose access token is the bound
# secret's sentinel ({"$secret": "CLAUDE_CODE_OAUTH_TOKEN"}), so Claude Code in the box authenticates through the proxy swap.
# 0.18's `harnesses configure` wrote them on 10/24; 0.19 removed configure, and a fresh harness has none (fresh box, 11/17:
# the agent failed `authentication_failed` without one request to api.anthropic.com). No secret value is in either file.
HF=$R/stack/discobox/claude-code
need=$(J admin harnesses get claude-code | python3 -I -c '
import json,sys; d=json.load(sys.stdin); hf=sys.argv[1]
have={f["path"]: f.get("content") for f in (d.get("configuredFiles") or []) + (d.get("fileOverrides") or [])}   # 0.18-migrated, then 0.19 --file
want={".claude/settings.json": hf+"/settings.json", ".claude/.credentials.json": hf+"/credentials.json"}
norm=lambda t: json.loads(t) if t else None
print(" ".join(p for p,f in want.items() if norm(have.get(p)) != json.load(open(f))))' "$HF")
for p in $need; do f=$HF/settings.json; [ "$p" = .claude/.credentials.json ] && f=$HF/credentials.json
  discobox --auto-start-server=false admin harnesses update claude-code --file "$p=@$f" >/dev/null && chg "claude-code file $p"; done
ok "claude-code configured files"
[ "$sid" = "$(get claude_secret --optional)" ] || die "the Claude secret here is $sid; set components.discobox.claude_secret to it in stack/site.yaml"
ok "claude secret $sid bound to claude-code"
