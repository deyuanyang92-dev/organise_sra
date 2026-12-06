"""批内数据源降级: 同一次 download 里, 某个数据源连续 DEMOTE_AFTER 个 Run 都慢速熔断 (slow_speed) 或超时,
就在本次运行内把它挪到回退链队尾, 并在 stderr 说明. 只存在内存里, 绝不改写 config.json; 下次运行从配置的顺序重新开始.

"连续"按 Run 计: 同一个 Run 被 --retries 重试多次只算一次; 该源成功或遇到别的失败类型就清零; 源没有这个 Run (missing) 不算.
"""

import re
import sys
import threading

from ..core import progress

DEMOTE_AFTER = 2
_TIMEOUT = re.compile(r"timed? ?out|超时", re.I)


def is_slow_or_timeout(text):
    """失败原因文字 -> 是否慢速熔断或超时."""
    return progress.classify_failure(None, text or "") == "slow_speed" or bool(_TIMEOUT.search(text or ""))


class SourceState:
    def __init__(self, threshold=DEMOTE_AFTER, emit=None):
        self.threshold = threshold
        self.emit = emit or (lambda msg: print(msg, file=sys.stderr))
        self._lock = threading.Lock()
        self._streak = {}
        self._last = {}
        self.demoted = []

    def order(self, chain):
        """回退链 -> 降级的源按降级先后挪到队尾, 其余保持原顺序."""
        with self._lock:
            return [s for s in chain if s not in self.demoted] + [s for s in self.demoted if s in chain]

    def record(self, src, run, bad):
        """一个 Run 在数据源 src 上的结果 (bad = 慢速熔断或超时); 连续达到阈值时降级并提示."""
        with self._lock:
            if not bad:
                self._streak[src] = 0
                self._last[src] = None
                return
            if self._last.get(src) != run:
                self._streak[src] = self._streak.get(src, 0) + 1
                self._last[src] = run
            if self._streak[src] >= self.threshold and src not in self.demoted:
                self.demoted.append(src)
                msg = (
                    f"[06_download] 数据源 {src} 连续 {self._streak[src]} 个 Run 慢速或超时, 本次运行内降到队尾 "
                    f"(只在内存, 不改 config.json; 下次运行仍按配置顺序)"
                )
            else:
                return
        self.emit(msg)
