"""领域异常: 步骤只抛这些异常, 只有 cli.main 把它转成退出码."""


class OrganiseSraError(Exception):
    """所有可预期失败的基类; exit_code 是命令行退出码."""

    exit_code = 1


class DataError(OrganiseSraError):
    """数据或网络错误 (缺输入文件、NCBI 请求失败、条数核对不符等), 退出码 1."""

    exit_code = 1


class UsageError(OrganiseSraError):
    """用法错误 (未知命令、列名不存在、工具路径不存在等), 退出码 2."""

    exit_code = 2


class NotConfirmed(OrganiseSraError):
    """需要确认但没有 --yes 且 stdin 不是终端, 退出码 3."""

    exit_code = 3
