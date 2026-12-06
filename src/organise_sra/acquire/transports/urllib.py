"""urllib 传输: 纯标准库的最后兜底引擎 (什么下载工具都没装也能下)."""
# 子进程里跑这段脚本: Range 续传, 限速按字节/秒; 参数 url dest rate min_speed min_time.
# min_speed > 0 时用滑动窗口熔断: 最近 min_time 秒的平均速率低于 min_speed 就以 "Too slow: ..." 退出
# (窗口没走满前不判; 整个窗口没收到数据也算慢).
URLGET = r'''
import collections, os, socket, sys, time, urllib.error, urllib.request
url, dest, rate, low, win = sys.argv[1], sys.argv[2], int(sys.argv[3]), int(sys.argv[4]), int(sys.argv[5])
have = os.path.getsize(dest) if os.path.exists(dest) else 0
req = urllib.request.Request(url, headers={"Range": "bytes=%d-" % have} if have else {})
try:
    r = urllib.request.urlopen(req, timeout=min(60, win) if low else 60)
except urllib.error.HTTPError as e:
    sys.exit(0 if e.code == 416 else "HTTP %d %s" % (e.code, url))
except Exception as e:
    sys.exit("%s: %s" % (type(e).__name__, e))
mode = "ab" if have and getattr(r, "status", None) == 206 else "wb"
t0, got = time.time(), 0
hist = collections.deque([(t0, 0)])
with open(dest, mode) as f:
    while True:
        try:
            b = r.read1(1 << 16) if low else r.read(1 << 20)
        except (socket.timeout, TimeoutError):
            if low:
                sys.exit("Too slow: no data for %ds (min %d B/s)" % (win, low))
            raise
        if not b:
            break
        f.write(b)
        got += len(b)
        now = time.time()
        if low:
            hist.append((now, got))
            while len(hist) > 1 and hist[1][0] <= now - win:
                hist.popleft()
            t_old, g_old = hist[0]
            if now - t_old >= win and (got - g_old) / (now - t_old) < low:
                sys.exit("Too slow: %d B/s < %d B/s over %ds" % ((got - g_old) / (now - t_old), low, win))
        if rate:
            wait = got / rate - (now - t0)
            if wait > 0:
                time.sleep(wait)
'''
