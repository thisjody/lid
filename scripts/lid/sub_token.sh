#!/bin/bash
# Print the Claude subscription setup-token from Secret Manager. Never stored on disk. Runs as epi-wif (metadata access);
# the host firewall keeps the box user off the metadata server (defense in depth: it has sudo on GCE). ADR 26-11-02-001
# amendment (11/22).
# The project and secret are the site's (site.yaml components.discobox.subscription_secret_ref): discobox_up.sh step 0g
# renders them into the root-owned copy it installs (not writable by the box user without sudo, which it has); this copy refuses to run.
# gcloud's config dir is a fresh private one: a fixed path under /tmp could be made first by the box user, who could then
# point this gcloud (and the instance token it carries) at an endpoint of its choosing.
set -euo pipefail
PROJECT='@SUB_PROJECT@'; SECRET='@SUB_SECRET@'
case "$PROJECT$SECRET" in *@*) echo "sub_token.sh: not rendered (site.yaml components.discobox.subscription_secret_ref)" >&2; exit 2;; esac
export CLOUDSDK_CONFIG=$(mktemp -d)
trap 'rm -rf "$CLOUDSDK_CONFIG"' EXIT
gcloud secrets versions access latest --secret "$SECRET" --project "$PROJECT" --quiet 2>/dev/null
