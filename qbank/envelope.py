"""envelope.py — qb 的统一输出信封与返回码。

信封：{"ok": bool, "data": ..., "warnings": [...], "errors": [...], "log_id": "..."}
返回码：0 成功 / 1 校验未通过 / 2 输入错误 / 3 环境问题
"""
import json, sys

EXIT_OK, EXIT_CHECK_FAILED, EXIT_INPUT, EXIT_ENV = 0, 1, 2, 3


class CliError(Exception):
    """命令层错误：code 是返回码，message 进入 errors，data（可选）仍放进信封 data。"""

    def __init__(self, code, message, data=None):
        super().__init__(message)
        self.code, self.message, self.data = code, message, data


class Output:
    """人读输出与警告的收集器。--json 模式下 out() 的内容不打印（结构化 data 才是结果）。"""

    def __init__(self):
        self.json = False
        self.warnings = []

    def out(self, text=''):
        if not self.json:
            print(text)

    def warn(self, text):
        self.warnings.append(text)
        print('警告：%s' % text, file=sys.stderr)


OUT = Output()


def envelope(ok, data, warnings, errors, log_id):
    return {'ok': bool(ok), 'data': data, 'warnings': list(warnings), 'errors': list(errors), 'log_id': log_id}


def dump(env):
    print(json.dumps(env, ensure_ascii=False, indent=1))
