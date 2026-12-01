#!/bin/zsh
set -eu
cd -- "${0:A:h}"
url=http://127.0.0.1:8775
if /usr/bin/curl --noproxy '*' --silent --fail --max-time 2 "$url/api/session" | /usr/bin/python3 -c 'import json,sys; sys.exit(json.load(sys.stdin).get("app") != "rafchu-register")' 2>/dev/null; then
  exec /usr/bin/open "$url"
fi
exec /usr/bin/python3 -B server.py --open
