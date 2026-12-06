"""urllib 传输: 纯标准库的最后兜底引擎 (什么下载工具都没装也能下)."""
# 子进程里跑这段脚本, Range 续传, 限速按字节/秒
URLGET = r'''
import os, sys, time, urllib.error, urllib.request
url, dest, rate = sys.argv[1], sys.argv[2], int(sys.argv[3])
have = os.path.getsize(dest) if os.path.exists(dest) else 0
req = urllib.request.Request(url, headers={"Range": "bytes=%d-" % have} if have else {})
try:
    r = urllib.request.urlopen(req, timeout=60)
except urllib.error.HTTPError as e:
    sys.exit(0 if e.code == 416 else "HTTP %d %s" % (e.code, url))
except Exception as e:
    sys.exit("%s: %s" % (type(e).__name__, e))
mode = "ab" if have and getattr(r, "status", None) == 206 else "wb"
t0, got = time.time(), 0
with open(dest, mode) as f:
    while True:
        b = r.read(1 << 20)
        if not b:
            break
        f.write(b)
        got += len(b)
        if rate:
            wait = got / rate - (time.time() - t0)
            if wait > 0:
                time.sleep(wait)
'''
