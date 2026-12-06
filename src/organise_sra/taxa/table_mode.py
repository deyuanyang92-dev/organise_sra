"""兼容垫片：仅供测试过渡，P6 删除。src 内禁止 import 本路径（test_architecture 规则 12）。"""
import sys

from organise_sra.curate.taxa import table_mode as _m

sys.modules[__name__] = _m
