#!/usr/bin/env sh
set -eu

backend=${1:?Usage: prepare-backend.sh path-to-backend-checkout}
expected=127afa179bb6f78e24d40d9501aeab31b1e005f1
actual=$(git -C "$backend" rev-parse HEAD)
if [ "$actual" != "$expected" ]; then
  printf 'Staging expects backend commit %s. Found %s.\n' "$expected" "$actual" >&2
  exit 1
fi

awk '
  /^# A remote ADD/ { next }
  /^# from staying cached/ { next }
  /^ADD https:\/\/api.github.com\/repos\/deploybuddy-dev\/amd-intelligence\/commits\// { next }
  /^ARG INTELLIGENCE_REF=/ {
    print
    print "ARG INTELLIGENCE_COMMIT"
    next
  }
  /^    \/opt\/amd-intelligence$/ {
    print "    /opt/amd-intelligence \\"
    print "    && test \"$(git -C /opt/amd-intelligence rev-parse HEAD)\" = \"$INTELLIGENCE_COMMIT\""
    next
  }
  { print }
' "$backend/Dockerfile" > "$backend/Dockerfile.staging"
