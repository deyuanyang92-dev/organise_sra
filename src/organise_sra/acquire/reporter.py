"""download 的终端输出: 每个 run 的 开始 / 完成 / 失败 行, 回退提示, 实时进度, 并发汇总行, 连续失败预警.

规则:
- 输出不是 TTY (重定向 / 管道) -> 纯换行日志, 不写 \\r 与 ANSI.
- -j 1 且 TTY -> 下载中原地刷新一行 (进度 / 已下/总量 / 速度 / 用时 / ETA).
- -j > 1 且 TTY -> 常驻多行面板: 首行总览 (done / 活跃 / 合计速度 / 已用 / ETA), 其后每个活跃 run 一行 (来源/下载器, 已下/总量, 速度, ETA);
  开始 / 完成 / 失败 / 换源行在面板上方滚动打印, 不被重绘覆盖.
- 非 TTY、TERM=dumb 或 --no-live -> 不写 \\r 与 ANSI; -j > 1 时每 STATUS_SEC 秒在有变化时打印一行总览.
- 速度优先取 aria2c / curl / wget / ascp 自己的进度行, 取不到就用文件大小差在 RATE_WIN 秒滑动窗内估算.
- ETA = 剩余字节 / 当前速度; 大小未知或速度为 0 显示 '--', 不编造.
- -q: 只留失败行与预警.
不改 download_status.tsv / run.log / .done 的格式 (这里只写终端).
"""
import contextlib
import os
import re
import shlex
import shutil
import sys
import threading
import time
from collections import Counter, deque
from pathlib import Path

from ..core import debug, network, paths, progress, runlog

STATUS_SEC = 30          # 非 TTY 汇总行间隔
TTY_SEC = 1.0            # TTY 刷新间隔
RATE_WIN = 5.0           # 速度滑动窗 (秒)
STREAK = 5               # 连续失败预警阈值
TAIL = 8192
LOGREF = re.compile(r"\s*\(见 [^)]*\)\s*$")
RUNID = re.compile(r"\b[SDE]RR\d+\b")
ENGINES = ("aria2", "axel", "curl", "wget", "urllib")
VALUE_OPTIONS = {
    "aria2c": ("-x", "-s", "--lowest-speed-limit", "--max-download-limit", "--timeout", "--max-tries"),
    "axel": ("-n", "--max-speed"),
    "curl": ("-C", "--speed-limit", "--speed-time", "--limit-rate", "--retry"),
    "wget": ("--limit-rate",),
    "prefetch": ("--max-size",),
    "fasterq-dump": ("-e", "--mem", "--threads"),
    "iseq": ("-t",),
    "fastq-dump": ("-N", "-X"),
    "pigz": ("-p",),
}


def record_tool(a, run, source, argv, log, *, tool=None, details=None):
    """Record the actual invocation before starting a transfer or conversion."""
    tool = tool or Path(argv[0]).name
    argv = debug.redact_command(argv)
    if details is None:
        options = {}
        for index, arg in enumerate(argv[1:], 1):
            option, equals, _ = arg.partition("=")
            if option in VALUE_OPTIONS.get(tool, ()):
                options[option] = arg if equals else " ".join(argv[index:index + 2])
            elif arg in ("--split-3", "--check-md5sums", "--force", "-g"):
                options[arg] = arg
        details = options.values()
    label = tool + (f" ({', '.join(details)})" if details else "")
    route = network.proxy_description()
    if log is not None:
        log.write(f"# Source: {source} | Tool: {label} | Proxy: {route}\n")
        log.write("# " + shlex.join(argv).replace("\r", "\\r").replace("\n", "\\n") + "\n")
        log.flush()
    history = getattr(a, "download_history", None)
    if history:
        history(run, "tool", tool, 0, f"Source: {source} | Tool: {label} | Proxy: {route}")
    rep = current(a)
    if rep:
        rep.tool(run, source, tool, label, route)


def record_fallback(a, run, src, why, nxt, log, *, failed=True, backend=False, history=None):
    why = " ".join(debug.sanitize(why).split())
    note = f"{src} -> {why} -> {nxt}"
    if log is not None:
        log.write(f"# 回退 {note}\n")
        log.flush()
    history = history or getattr(a, "download_history", None)
    if history:
        history(run, "fallback_backend" if backend else "fallback", nxt, 0, note)
    rep = current(a)
    if rep:
        rep.fallback(run, src, why, nxt, failed=failed)


def split_method(method):
    """'ena-aria2' -> ('ena-fastq', 'aria2'); 'aws-http-aria2' -> ('aws-http', 'aria2'); 'partial:ena-stream' ->
    ('ena-stream', '-'); kingfisher 的 'ena-ascp' -> ('ena-ascp', 'kingfisher'); '' -> ('', '')."""
    m = method or ""
    if m.startswith("partial:"):
        return m[8:], "python" if m.endswith("stream") else "fastq-dump"
    for e in ENGINES:
        if m.endswith("-" + e):
            src = m[:-len(e) - 1]
            return ("ena-fastq" if src == "ena" else src), e
    return m, ("kingfisher" if m and m != "existing" else "")


class Reporter:
    def __init__(self, todo, jobs, fq, sizes=None, backend="", source="auto", out=None, tty=None, quiet=None,
                 now=time.time, live=True):
        self.todo = list(todo)
        self.idx = {r: i + 1 for i, r in enumerate(self.todo)}
        self.total = len(self.todo)
        self.jobs, self.fq = max(1, jobs), Path(fq)
        self.sizes = sizes or {}                 # {run: 字节}
        self.backend, self.source = backend, source
        self.out = runlog.terminal_stream(out or sys.stdout)
        if tty is None:
            tty = bool(self.out.isatty())
        self.tty = bool(tty) and live and os.environ.get("TERM") != "dumb"
        self.quiet = paths._QUIET if quiet is None else quiet
        self.color = self.tty and not self.quiet and "NO_COLOR" not in os.environ
        self.now = now
        self.t0 = now()
        self.finished = set()
        self.lock = threading.Lock()
        self.active = {}                         # run -> {t0, source, dl, pos, last_b, last_t, speed, bytes}
        self.n_done = self.n_bad = 0
        self.streak = []                         # 当前连续失败的原因
        self.warned = 0
        self.panel = 0                           # 终端上当前刷新区的行数 (光标停在最后一行末尾, 无换行)
        self._stop = threading.Event()
        self._thread = None
        self._last_status = ("", self.t0)

    # ---------- 输出底层
    def _write(self, text):
        self.out.write(text)
        self.out.flush()

    def _erase(self):
        if self.panel:
            self._write("\r" + (f"\x1b[{self.panel - 1}A" if self.panel > 1 else "") + "\x1b[J")
            self.panel = 0

    def _draw(self):
        txt = self.live_text()
        if txt:
            cols = shutil.get_terminal_size((100, 24)).columns - 1
            rows = [x if len(x) <= cols else x[:cols - 1] + "…" for x in txt.split("\n")]
            self._write("\n".join(rows))
            self.panel = len(rows)

    def line(self, msg, force=False, color=""):
        """打印一整行; TTY 下先擦掉刷新区、打印、再画回."""
        msg = debug.sanitize(msg).replace("\r", "")
        if runlog.active():
            runlog.current().write("    | " + msg, echo=False)
        if self.quiet and not force:
            return
        if self.quiet:                                # -q: 失败行与连续失败预警仍要看到, 走 stderr
            sys.stderr.write(msg + "\n")
            sys.stderr.flush()
            return
        with self.lock:
            self._erase()
            self._write((f"\x1b[{color}m{msg}\x1b[0m" if self.color and color else msg) + "\n")
            if self.tty and self.active and not self.quiet:
                self._draw()

    def _tag(self, run):
        return f"[{self.idx.get(run, 0)}/{self.total}] {run}"

    # ---------- 事件
    def start(self, run, source=None, dl=None):
        src, dn = source or self.source, dl or self.backend
        log = self.fq / "logs" / f"{run}.log"
        pos = log.stat().st_size if log.exists() else 0
        with self.lock:
            self.active[run] = {"t0": self.now(), "source": src, "dl": dn, "pos": pos, "speed": None, "bytes": 0,
                                "pct": None, "total": None, "hist": deque([(self.now(), 0)])}
        self.line(f"{self._tag(run)} | File size: {progress.fmt_size(self.sizes.get(run))} | Source: {src} | 开始")

    def tool(self, run, source, tool, label, route):
        with self.lock:
            st = self.active.get(run)
            if st:
                st.update(source=source, dl=tool, tool_label=label)
        self.line(f"{self._tag(run)} | File size: {progress.fmt_size(self.sizes.get(run))} | "
                  f"Source: {source} | Tool: {label} | Proxy: {route}")

    def transfer_file(self, run, offset, total):
        with self.lock:
            st = self.active.get(run)
            if st:
                self._reset_rate(run, st)
                st.update(offset=offset, total=total)

    def fallback(self, run, src, why, nxt, failed=False):
        short = progress.clean_line(why, 80)
        word = "失败" if failed else "无资源"
        self.line(f"{self._tag(run)} | {src} {word} -> 回退 {nxt} ({short})")
        with self.lock:
            st = self.active.get(run)
            if st:
                st["source"] = nxt
                self._reset_rate(run, st)

    def _reset_rate(self, run, st):
        """换源 / 换后端: 旧速率与窗口作废, 日志读取位置跳到当前末尾 (新后端的进度行才算数)."""
        log = self.fq / "logs" / f"{run}.log"
        try:
            st["pos"] = log.stat().st_size
        except OSError:
            st["pos"] = 0
        st["speed"] = None
        st["pct"] = None
        st["total"] = None
        st["lsz"] = None
        st.pop("payload", None)
        st.pop("offset", None)
        st["hist"] = deque([(self.now(), self._run_bytes(run))])

    def finish(self, run, row):
        st = row.get("status", "")
        with self.lock:
            info = self.active.pop(run, None)
            if st in ("done", "failed", "skipped", "existing", "excluded"):
                self.finished.add(run)
        sec = float(row.get("seconds") or 0) or (self.now() - info["t0"] if info else 0)
        if st == "done":
            self.n_done += 1
            self.streak = []
            src, dn = split_method(row.get("method", ""))
            if info:
                src = src or info["source"]
                dn = info.get("tool_label", dn or info["dl"])
            files = [self.fq / p for p in row.get("files", "").split(";") if p]
            size = float(row.get("size_Gb") or 0) * 1e9
            if files:
                with contextlib.suppress(OSError):
                    size = sum(path.stat().st_size for path in files)
            note = row.get("note", "")
            if sec and size and not note.startswith("已有"):
                spd = progress.fmt_speed(size / sec)
            else:
                spd = "-"
            tgt = row.get("partial_target")
            result = "已有文件" if sec == 0 and not info else "download successful"
            parts = [result, progress.fmt_size(size), f"{src or '-'} / {dn or '-'}"]
            if tgt:
                parts.insert(1, f"目标 {tgt}")
            parts += [spd, progress.fmt_time(sec)]
            if row.get("verify"):
                parts.append(row["verify"])
            if tgt and note:
                parts.append(note)
            outputs = ";".join(map(str, files))
            self.line(f"{self._tag(run)} | " + " | ".join(parts) + (f" -> {outputs}" if outputs else ""), color="32")
        elif st in ("failed", "skipped"):
            self.n_bad += 1
            why = LOGREF.sub("", row.get("note", "")).strip() or "未知原因"
            why = progress.clean_line(debug.sanitize(why), 600)
            src, tool = (info["source"], info["dl"]) if info else split_method(row.get("method", ""))
            log = os.path.relpath(self.fq / "logs" / f"{run}.log")
            hint = network.failure_debug_hint(why, self.backend, src, tool)
            self.line(f"{self._tag(run)} {st} | {why} | log: {log}\n{hint}", force=True, color="31")
            if st == "failed":
                self.streak.append(RUNID.sub("<run>", why))
                self._warn_streak()
        else:
            self.line(f"{self._tag(run)} {st}" + (f" | {row['note']}" if row.get("note") else ""))

    def _warn_streak(self):
        n = len(self.streak)
        if n >= STREAK and n // STREAK > self.warned:
            self.warned = n // STREAK
            top = Counter(self.streak).most_common(3)
            why = "; ".join(f"{w} (x{c})" for w, c in top)
            self.line(f"!! 连续 {n} 个 run 失败。最常见原因: {why}\n"
                      + network.failure_debug_hint(top[0][0], self.backend),
                      force=True)
        elif not self.streak:
            self.warned = 0

    # ---------- 进度采样
    def _run_bytes(self, run):
        n = 0
        for path in (*self.fq.glob(f"{run}[._]*"), *(self.fq / ".sra" / run).glob("*")):
            try:
                if not path.is_file() or path.name.endswith((".aria2", ".st")):
                    continue
                if path.with_name(path.name + ".aria2").exists():
                    # An old aria2 transfer may have preallocated all nominal bytes.
                    continue
                n += path.stat().st_size
            except OSError:
                continue
        return n

    def _log_size(self, run):
        try:
            return (self.fq / "logs" / f"{run}.log").stat().st_size
        except OSError:
            return None

    def _log_tail(self, run, pos):
        p = self.fq / "logs" / f"{run}.log"
        try:
            size = p.stat().st_size
            if size <= pos:
                return ""
            with open(p, "rb") as fh:
                fh.seek(max(pos, size - TAIL))
                return fh.read().decode("utf-8", errors="replace")
        except OSError:
            return ""

    def sample(self):
        """刷新各活动 run 的 已下字节 / 速度."""
        t = self.now()
        for run, st in list(self.active.items()):
            lsz = self._log_size(run)
            fresh = lsz != st.get("lsz")            # 日志没长 -> 其中的旧进度行 / 速度作废
            st["lsz"] = lsz
            prog = progress.parse_progress(self._log_tail(run, st["pos"])) if fresh else None
            cur = self._run_bytes(run)
            if prog:
                if prog["done"] is not None:
                    st["payload"] = st.get("offset", 0) + prog["done"]
                if "offset" not in st:
                    st["pct"], st["total"] = prog["pct"], prog["total"] or st["total"]
            cur = max(cur, st.get("payload", 0))
            total = self._total(run)
            if total:
                cur = min(cur, total)
            hist = st["hist"]
            hist.append((t, cur))
            while len(hist) > 2 and t - hist[1][0] >= RATE_WIN:     # 保留窗口起点之前的一个点
                hist.popleft()
            t0, b0 = hist[0]
            if prog and prog["speed"] is not None:
                st["speed"] = prog["speed"]
            elif t > t0:
                st["speed"] = (cur - b0) / (t - t0) if cur >= b0 else 0.0
            st["bytes"] = cur

    # ---------- 文本
    @staticmethod
    def eta(remain, speed):
        """剩余字节 / 速度 -> 'mm:ss'; 大小未知或速度 <= 0 -> '--' (不编造)."""
        if remain is None or not speed or speed <= 0:
            return "--"
        return progress.fmt_time(max(0, remain) / speed)

    def _total(self, run):
        st = self.active.get(run)
        return (st and st["total"]) or self.sizes.get(run)

    def overall_eta(self):
        """所有未完成 run 的剩余字节 / 当前合计速度; 任一未完成 run 大小未知 -> '--'."""
        speed = sum(s["speed"] or 0 for s in self.active.values())
        remain = 0.0
        for r in self.todo:
            if r in self.finished:
                continue
            tot = self._total(r)
            if not tot:
                return "--"
            remain += max(0, tot - (self.active[r]["bytes"] if r in self.active else 0))
        return self.eta(remain, speed)

    def live_text(self):
        """-j 1: 单 run 实时行; -j >1: 总览行 + 每个活跃 run 一行."""
        cols = shutil.get_terminal_size((100, 24)).columns
        width = max(3, min(32, cols - 63))
        if self.jobs == 1 and len(self.active) == 1:
            run, st = next(iter(self.active.items()))
            return self._run_text(run, st, width)
        rows = [self.status_text()]
        if self.tty:
            for run, st in self.active.items():
                rows.append("  " + self._run_text(run, st, min(width, 14)))
        return "\n".join(rows)

    def _run_text(self, run, st, width):
        total, done = self._total(run), st["bytes"]
        meter = f"--%[{' ' * width}]"
        if total:
            percent = max(0, min(100, st["pct"] if st["pct"] is not None else int(100 * done / total)))
            filled = width * percent // 100
            bar = "=" * filled
            if 0 < percent < 100:
                bar += ">"
            meter = f"{percent:3d}%[{bar:<{width}}]"
        return "  ".join([run, meter, f"{progress.fmt_size(done)}/{progress.fmt_size(total)}",
                          progress.fmt_speed(st["speed"]) if st["speed"] is not None else "? MB/s",
                          "in " + progress.fmt_time(self.now() - st["t0"]),
                          "ETA " + self.eta(total - done if total else None, st["speed"])])

    def status_text(self):
        speed = sum(s["speed"] or 0 for s in self.active.values())
        failed = f"  失败 {self.n_bad}" if self.n_bad else ""
        return (f"下载 done {self.n_done}/{self.total}  活跃 {len(self.active)}{failed}  合计 {progress.fmt_speed(speed)}  "
                f"已用 {progress.fmt_time(self.now() - self.t0)}  ETA {self.overall_eta()}")

    # ---------- 后台刷新
    def tick(self):
        """一次刷新 (后台线程每 TTY_SEC 调用一次; 测试可直接调用)."""
        with self.lock:
            if self.quiet or not self.active:
                return
            self.sample()
            if self.tty:
                self._erase()
                self._draw()
            elif self.jobs > 1:
                txt, t = self._last_status
                new = self.status_text()
                if self.now() - t >= STATUS_SEC and new != txt:
                    self._write(new + "\n")
                    self.out.flush()
                    self._last_status = (new, self.now())

    def __enter__(self):
        if not self.quiet and (self.tty or self.jobs > 1):
            self._thread = threading.Thread(target=self._loop, daemon=True)
            self._thread.start()
        return self

    def _loop(self):
        while not self._stop.wait(TTY_SEC if self.tty else 1.0):
            self.tick()

    def __exit__(self, *exc):
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=2)
        with self.lock:
            self._erase()
            if self.tty and not self.quiet:
                self._write("\x1b[?25h")      # 无论怎么退出都把光标还给终端
        return False


def current(a):
    """Return the reporter attached to a download namespace, if present."""
    return getattr(a, "reporter", None)


def start_run(a, run, source, downloader):
    """Notify the active reporter that one run is starting."""
    reporter = current(a)
    if reporter:
        reporter.start(run, source, downloader)
