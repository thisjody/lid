#!/bin/bash
# Which Claude credential the box's claude-code harness refreshes from (ADR 26-11-02-001 and its amendment).
# site.yaml components.discobox.claude_credential: wif (default; the plan's API credits) or subscription (a
# setup-token from Secret Manager, at the site's subscription_secret_ref). Prints MODE=, SCRIPT=, OTHER= (the other mode's script) and REFRESH= lines;
# discobox_up.sh step 0g reads them.
set -euo pipefail
Y=${1:?usage: claude_cred.sh <stack.yaml>}
L=$(cd "$(dirname "$0")" && pwd)
MODE=$(python3 "$L/stack_units.py" "$Y" get components.discobox.claude_credential --optional)
MODE=${MODE:-wif}
case "$MODE" in
  wif) SCRIPT=wif_token.sh; OTHER=sub_token.sh;;
  subscription) SCRIPT=sub_token.sh; OTHER=wif_token.sh;;
  *) echo "claude_credential must be wif or subscription, not $MODE" >&2; exit 2;;
esac
printf 'MODE=%s\nSCRIPT=%s\nOTHER=%s\nREFRESH=%s\n' "$MODE" "$SCRIPT" "$OTHER" "sudo -n -u epi-wif /usr/local/libexec/epistemic/$SCRIPT"
