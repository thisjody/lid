#!/bin/bash
# Sourced by the stack_*.sh scripts (ADR 26-11-03-001). On the desk, stack_ship copies stack/stack.yaml and scripts/lid to
# ~/stack/repo on the box (with stack/agentgateway/) and re-runs the calling script there through lid_run.sh (OUR box only). On the box it returns.
# stdin is NOT forwarded (</dev/null): nothing secret travels this path. stack_secret.sh has its own stdin path.
STACK_REPO=$(cd -P "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)
# On the box, the shipped repo sits at ~/stack/repo; the desk's checkout never does.
stack_on_box(){ [ "$STACK_REPO" = "$HOME/stack/repo" ]; }
# A check script's box is recorded in ~/scratch/_probes/<id> with the script's pid (and its start time, so a pid reused
# after a reboot is not taken for the script) until it is archived; if the script
# dies first (a SIGKILL, a server restart during its cleanup), job_sweep archives the box (whole-tree review of bb9e26b).
probe_reg(){ mkdir -p "$HOME/scratch/_probes" && printf '%s %s %s\n' "$$" "$(basename "$0")" "$(awk '{sub(/^.*\) /, ""); print $20}' /proc/$$/stat)" > "$HOME/scratch/_probes/$1"; }
probe_unreg(){ rm -f "$HOME/scratch/_probes/$1"; }
# pool_dns RUNNER...: fetch http://example.com/ through the box's egress proxy twice, POOL_DNS_GAP (60) seconds apart (RUNNER
# runs a command in the box). PASS only when both get HTTP 200 through the proxy (the body and its origin are not checked);
# a proxy that cannot look the name up answers 502, one that refuses by policy 403/407 (without a lookup), no answer 000:
# those return 1. A fetch the box could not run at all (no code printed) returns 2: the box failed, not the pool. Twice
# because on 12/27 the pool's forwarder failed again minutes after a start (GAPS G16).
pool_dns(){ local code n; for n in 1 2; do [ "$n" = 1 ] || sleep "${POOL_DNS_GAP:-60}"; code=$("$@" curl -sS -m 30 -o /dev/null -w '%{http_code}' http://example.com/ </dev/null 2>/dev/null) || true; [ -n "$code" ] || { echo "the fetch could not be run in the box (fetch $n of 2): the check's box failed, not the pool"; return 2; }; case "${code: -3}" in 200) ;; *) echo "no answer from example.com through the pool's proxy on fetch $n of 2 (http ${code:-none}): the pool cannot resolve or reach it"; return 1;; esac; done; echo "example.com through the pool's proxy: http ${code: -3} on both fetches, ${POOL_DNS_GAP:-60} s apart"; }
# pool_dns_box NAME DIR: the pool DNS check in a box of its own, used by stack_test (l) and by disco_job.sh's preflight. Makes
# one shell box (deny-by-default, then allowed only example.com) and records it in ~/scratch/_probes before releasing the
# box-cap lock the caller holds on fd 9 for the create; runs pool_dns in it; archives it (confirmed from the listing) on
# every path, or leaves it recorded for job_sweep as a LEAK. A create that fails may still have made a box (the client timed
# out, the server finished): what appeared since its own listing is recorded here while the caller's lock still holds,
# then archived after the lock is released, so no caller sweeps. Prints one line. Returns 0 when the pool resolves, 1 when it does not (even if its box
# then leaks), 2 when its box failed. The lock is released on return. DIR takes the create's output.
pool_dns_box(){ local id v rc st t before made
  _pdb_archive(){ for t in 1 2 3 4 5 6; do timeout 600 discobox --auto-start-server=false rm "$1" >/dev/null 2>&1; sleep 5
      st=$(timeout 300 discobox --auto-start-server=false ls -o json 2>/dev/null | python3 -I -c 'import json,sys; i=sys.argv[1]; d=json.load(sys.stdin); print(next(((b.get("runtime") or {}).get("state") for b in d["sandboxes"] or [] if b["id"]==i), "gone"))' "$1")
      case "$st" in archived|deleted|gone) probe_unreg "$1"; return 0;; esac; done
    echo "box $1 NOT removed (state $st after 6 tries): LEAK, left recorded for job_sweep"; return 1; }
  before=$(box_ids) || { flock -u 9 2>/dev/null || true; echo "the DNS check could not read the box listing"; return 2; }
  if ! timeout -k 30 900 discobox --auto-start-server=false admin box create --name "$1" --harness shell --egress-deny-by-default --no-project-skills --wait -o json > "$2/dns.json" 2> "$2/dns.err" \
     || ! id=$(python3 -I -c "import json,sys;print(json.load(open(sys.argv[1]))['id'])" "$2/dns.json" 2>/dev/null); then
    v="the DNS check's box could not be made: $(tail -1 "$2/dns.err")"
    # Recorded under the lock, archived after it: a slow archive never holds other jobs' creates.
    if made=$(new_boxes "$before"); then for id in $made; do probe_reg "$id"; done; flock -u 9 2>/dev/null || true
      for id in $made; do v="$v; $(_pdb_archive "$id" && echo "box $id from the cut-short create archived")"; done
    else flock -u 9 2>/dev/null || true; v="$v; the listing could not be read after it: possible leak"; fi
    echo "$v"; return 2
  fi
  probe_reg "$id"; flock -u 9 2>/dev/null || true
  rc=2; v="box $id shell never came up"
  if ! timeout -k 10 120 discobox --auto-start-server=false admin box update "$id" --egress-allow example.com > /dev/null; then v="box $id: the example.com egress allow could not be set"
  else
    for t in $(seq 1 40); do timeout -k 10 60 discobox --auto-start-server=false shell "$id" -- true </dev/null >/dev/null 2>&1 && { rc=; break; }; sleep 5; done
    if [ -z "$rc" ]; then sleep 15   # the box-level allow converges within 15 s (observed 2026-10-30)
      v=$(pool_dns timeout -k 10 120 discobox --auto-start-server=false shell "$id" --) && rc=0 || rc=$?; fi
  fi
  if st=$(_pdb_archive "$id"); then echo "$v"; return "$rc"; fi
  echo "$v; $st"; [ "$rc" = 1 ] && return 1; return 2; }
stack_quiet(){ grep -v -e NumPy -e 'iap/docs' -e '^WARNING:' -e '^$' || true; }
stack_ship(){ # stack_ship <script> [args...]
  stack_on_box && return 0
  local s=$1; shift; local b
  # Tracked files only (plus the untracked site file): a stray cache in scripts/lid once doubled this one ssh argument
  # past Linux's 128 KB limit for a single argument.
  local f; f=$(git -C "$STACK_REPO" ls-files stack/stack.yaml stack/agentgateway stack/discobox scripts/lid) || { echo "stack_ship: $STACK_REPO is not a git checkout" >&2; exit 1; }
  # shellcheck disable=SC2086
  b=$(COPYFILE_DISABLE=1 tar -h -C "$STACK_REPO" -czf - stack/site.yaml $f 2>/dev/null | base64 | tr -d '\n')
  bash "$STACK_REPO/scripts/lid_run.sh" "set -e; mkdir -p ~/stack; rm -rf ~/stack/repo.new; mkdir ~/stack/repo.new; echo $b | base64 -d | tar -m --warning=no-unknown-keyword -xzf - -C ~/stack/repo.new; rm -rf ~/stack/repo; mv ~/stack/repo.new ~/stack/repo; bash ~/stack/repo/scripts/lid/$s $*" </dev/null 2>&1 | stack_quiet
  exit "${PIPESTATUS[0]}"
}

# Box ids from the listing (fails when it cannot be read).
box_ids(){ timeout 300 discobox --auto-start-server=false ls -o json 2>/dev/null | python3 -I -c 'import json,sys; print("\n".join(b["id"] for b in json.load(sys.stdin)["sandboxes"] or []))'; }
# new_boxes BEFORE: the ids that appeared since BEFORE, a listing taken under the box-cap lock (so only the caller's own
# create can have added one). Used when a create was cut short after the server made the box. Fails on an unreadable listing.
new_boxes(){ local now; now=$(box_ids) || return 1; comm -13 <(sort <<<"$1") <(sort <<<"$now"); }
# box_room: run under the box-cap lock before any create. Fails (with the reason on stdout) when the live boxes have reached
# the pool's measured ceiling (stack/stack.yaml pool.max_boxes: the next box would not start), or either cannot be read.
box_room(){ local cap n
  cap=$(python3 -I -c 'import sys; sys.path.insert(0, sys.argv[1] + "/scripts/lid"); from stack_site import load
m = load(sys.argv[1] + "/stack/stack.yaml"); print(int([c for c in m["components"] if c["name"] == "discobox"][0]["pool"]["max_boxes"]))' "$STACK_REPO") \
    || { echo "the box ceiling could not be read (stack/stack.yaml pool.max_boxes)"; return 1; }
  n=$(timeout 300 discobox --auto-start-server=false ls -o json 2>/dev/null | python3 -I -c 'import json,sys
def dead(b):
    r = b.get("runtime") or {}; st = r.get("state"); rt = r.get("runtimeState")
    return st in ("archived", "deleted") or (rt in ("stopped", "archived", "deleted") and st != "awaiting_source")
print(sum(1 for b in json.load(sys.stdin)["sandboxes"] or [] if not dead(b)))') || { echo "the box listing could not be read"; return 1; }
  [ "$n" -lt "$cap" ] || { echo "$n boxes live: at the pool's box ceiling ($cap, pool.max_boxes)"; return 1; }; }
