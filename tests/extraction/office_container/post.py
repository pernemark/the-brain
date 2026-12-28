"""Run inside the test container: post stdin to the service, or ask for its health without
arguments. Prints the status, a line break and the answer."""

import sys
import urllib.request

BASE = "http://127.0.0.1:8000"

if len(sys.argv) == 1:
    urllib.request.urlopen(f"{BASE}/healthz", timeout=5)
else:
    request = urllib.request.Request(
        f"{BASE}/extract", data=sys.stdin.buffer.read(), headers={"Content-Type": sys.argv[1]}
    )
    try:
        with urllib.request.urlopen(request, timeout=200) as response:
            status, body = response.status, response.read()
    except urllib.error.HTTPError as error:
        status, body = error.code, b""
    sys.stdout.buffer.write(f"{status}\n".encode() + body)
