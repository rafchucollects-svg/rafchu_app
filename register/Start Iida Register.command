#!/bin/zsh
set -eu
cd -- "${0:A:h}"
url=http://127.0.0.1:8776
if /usr/bin/curl --noproxy '*' --silent --fail --max-time 2 "$url/api/session" | /usr/bin/python3 -c 'import json,sys; v=json.load(sys.stdin); sys.exit(v.get("app") != "rafchu-register" or v.get("workspace") != "iida")' 2>/dev/null; then
  exec /usr/bin/open "$url"
fi
exec /usr/bin/python3 -B iida_register.py --open
