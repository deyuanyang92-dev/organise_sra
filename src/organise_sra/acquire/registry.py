"""下载后端注册表: 导入各后端模块即注册 native / kingfisher / iseq (backends 包本身保持为空, 避免循环导入)."""
from .backends import iseq, kingfisher, native
from .backends.base import REGISTRY

MODULES = (native, kingfisher, iseq)       # 引用即保证导入; 注册发生在各模块末尾的 register(...)

__all__ = ["MODULES", "REGISTRY"]
