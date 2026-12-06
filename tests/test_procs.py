"""core.procs.capture: 文本 / 字节模式, 超时, 非零退出, env / cwd."""
import subprocess
import sys

import pytest

from organise_sra.core import procs


def test_capture_text_and_bytes():
    r = procs.capture([sys.executable, "-c", "print('ok')"])
    assert r.stdout == "ok\n" and r.returncode == 0
    b = procs.capture([sys.executable, "-c", "print('ok')"], text=False)
    assert b.stdout == b"ok\n"


def test_capture_nonzero_does_not_raise():
    r = procs.capture([sys.executable, "-c", "import sys; sys.stderr.write('e'); sys.exit(3)"])
    assert r.returncode == 3 and r.stderr == "e"


def test_capture_timeout_raises_and_cleans():
    with pytest.raises(subprocess.TimeoutExpired):
        procs.capture([sys.executable, "-c", "import time; time.sleep(30)"], timeout=0.5)
    assert procs.active() == 0


def test_capture_env_cwd(tmp_path):
    r = procs.capture([sys.executable, "-c", "import os; print(os.environ['XX'], os.getcwd())"],
                      env={"XX": "v", "PATH": ""}, cwd=str(tmp_path))
    assert r.stdout.split()[0] == "v" and r.stdout.split()[1] == str(tmp_path.resolve())
