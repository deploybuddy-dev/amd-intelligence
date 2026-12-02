#!/usr/bin/env sh
set -eu

web=${1:?Usage: prepare-web.sh path-to-web-checkout}
expected=${DEPLOYBUDDY_WEB_COMMIT:-af50c9f3f31ac4b46a5ee82712f3629a5626df59}
actual=$(git -C "$web" rev-parse HEAD)
if [ "$actual" != "$expected" ]; then
  printf 'Staging expects web commit %s. Found %s.\n' "$expected" "$actual" >&2
  exit 1
fi

python3 - "$web" <<'PY'
import sys
from pathlib import Path


root = Path(sys.argv[1])
before = "secureCookie: !isDevelopmentEnvironment,"
after = r"""secureCookie:
      !isDevelopmentEnvironment &&
      !(new URL(request.url).protocol === "http:" &&
        /^(localhost|127\.0\.0\.1|\[::1\])(?::\d+)?$/i.test(
          request.headers.get("host") ?? ""
        )),"""

for path in ("proxy.ts", "app/(auth)/api/auth/guest/route.ts"):
    source = root / path
    content = source.read_text(encoding="utf-8")
    if after in content:
        continue
    if content.count(before) != 1:
        raise SystemExit(f"Unexpected cookie configuration in {source}")
    source.write_text(content.replace(before, after), encoding="utf-8")
PY
