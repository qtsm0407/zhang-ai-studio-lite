"""试卷分析开关：学生私有数据（小题分、学情档案、答题卡、名单）只在老师打开“试卷分析”时才能用。

2026-09-29 用户授权学生私有资料只在教师分析试卷时才开放；2026-10-02 按用户要求收窄：公开根里的试卷材料
（试卷题、题池与决定、公开导出）不是隐私、不设门，只有碰学生数据的入口（answers_upload、analysis_run/status、
student_*）每次调用先问 closed_reason()。

服务器上设环境变量 QB_ANALYSIS_FLAG=<开关文件>（JSON：{"until": ISO 时间}），由工作台“开始分析”写入、到点自动失效；
没设这个环境变量的机器（这台 Mac 的 qb-local 等）不设门，行为照旧。只用标准库。
"""
import datetime
import json
import os
from pathlib import Path

FLAG_ENV = "QB_ANALYSIS_FLAG"


def flag_path(environ=os.environ):
    value = environ.get(FLAG_ENV, "").strip()
    return Path(value).expanduser() if value else None


def state(environ=os.environ, now=None):
    """{"gated": 是否设了门, "open": 现在能不能用, "until": 开到几点（ISO）}。开关文件坏了按关着处理。"""
    path = flag_path(environ)
    if path is None:
        return {"gated": False, "open": True, "until": None}
    try:
        until = datetime.datetime.fromisoformat(json.loads(path.read_text(encoding="utf-8"))["until"])
    except (OSError, ValueError, KeyError, TypeError):
        return {"gated": True, "open": False, "until": None}
    now = now or datetime.datetime.now(until.tzinfo)
    return {"gated": True, "open": now < until, "until": until.isoformat(timespec="minutes")}


def closed_reason(environ=os.environ, now=None):
    """能用时返回 None；关着时返回给 agent 看的说明。"""
    current = state(environ, now)
    if current["open"]:
        return None
    return ("试卷分析没有开启：学生数据（小题分成绩、学情档案、答题卡、名单）只在老师分析试卷时开放"
            "（试卷题与题池这些公开材料不设门，照常可用）。请老师在工作台左下角点“开始试卷分析”（2 小时后自动关闭），开了再调用。")
