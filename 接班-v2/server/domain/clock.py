"""
业务时钟。全项目对「现在几点」只有一个答案，就来自这里。

两种模式，同一个入口：

  真实模式（默认）
      每次事件取系统时间。跨零点的夜班、跨天的记录、重启后继续，都靠它。
      `bump()` 在这种模式下是空操作——时间不可能被代码加速。

  演示模式（显式设置 JB_CLOCK / JB_DAY）
      时钟钉在那一刻，`bump()` 才能按剧本推进。这不是「假装有时间」，
      是把演示的时间线变成一个可见、可复现的配置项。

时区：一律本机时区并带 offset（ISO 8601）。不带 offset 的时间在跨机、
跨容器、跨夏令时的场景下都有歧义，交接班这种按班次结算的东西不能含糊。
"""
import datetime
import re

import config

_WD = "一二三四五六日"

# 两条班次。夜班跨零点，所以「班次的日期」指班次开始那天。
# 班次的 to 含交接窗口：早班 16:00 下班，16:00–16:30 是交班时间，
# 所以 16:30 之前仍算早班——否则「现在谁在岗」会在交班那一刻说不清。
_MORNING = {"name": "早班", "from": "07:00", "to": "16:30", "handoverTo": "夜班"}
_NIGHT = {"name": "夜班", "from": "16:30", "to": "07:00", "handoverTo": "早班"}


def _tz():
    return datetime.datetime.now().astimezone().tzinfo


def now():
    return datetime.datetime.now().astimezone()


def _parse_time(text):
    m = re.match(r"^(\d{1,2}):(\d{2})$", (text or "").strip())
    if not m:
        return None
    try:
        return datetime.time(int(m.group(1)), int(m.group(2)))
    except ValueError:
        return None


def _parse_date(text):
    try:
        return datetime.date.fromisoformat((text or "").strip())
    except (ValueError, TypeError):
        return None


def iso(dt):
    return dt.isoformat(timespec="seconds")


def parse(text):
    """解析 ISO 时刻。裸的 HH:MM 不在这里处理——那是老数据的迁移问题。"""
    if not text:
        return None
    try:
        dt = datetime.datetime.fromisoformat(str(text))
    except (ValueError, TypeError):
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=_tz())
    return dt


def combine(day, hhmm):
    t = _parse_time(hhmm) or now().time()
    return datetime.datetime.combine(day, t).replace(tzinfo=_tz())


def demo_start():
    """演示时间线起点。没设置 JB_CLOCK/JB_DAY 返回 None（即真实模式）。"""
    raw_clock = (config.JB_CLOCK or "").strip()
    day = _parse_date(config.JB_DAY)
    if not raw_clock and not day:
        return None
    if raw_clock:
        parsed = parse(raw_clock)
        if parsed:
            return parsed
        t = _parse_time(raw_clock)
        if t:
            return datetime.datetime.combine(day or datetime.date.today(), t).replace(tzinfo=_tz())
        return None
    return datetime.datetime.combine(day, now().timetz())


def demo():
    return demo_start() is not None


def hhmm(dt):
    return dt.strftime("%H:%M")


def date_short(dt):
    return "%d/%d" % (dt.month, dt.day)


def date_long(dt):
    return "%d 月 %d 日" % (dt.month, dt.day)


def date_full(dt):
    return "%s 星期%s" % (date_long(dt), _WD[dt.weekday()])


def _at(day, hh, mm):
    return datetime.datetime.combine(day, datetime.time(hh, mm)).replace(tzinfo=_tz())


def shift_of(dt):
    """dt 所在班次。凌晨属于前一天的夜班——这是交接班最容易被写错的地方。"""
    t = dt.time()
    if datetime.time(7, 0) <= t < datetime.time(16, 30):
        spec = _MORNING
        start = _at(dt.date(), 7, 0)
        end = _at(dt.date(), 16, 30)
    else:
        spec = _NIGHT
        day = dt.date() if t >= datetime.time(16, 30) else dt.date() - datetime.timedelta(days=1)
        start = _at(day, 16, 30)
        end = _at(day + datetime.timedelta(days=1), 7, 0)
    return {
        "name": spec["name"], "from": spec["from"], "to": spec["to"],
        "handoverTo": spec["handoverTo"],
        "date": date_short(start), "dateFull": date_full(start),
        "startsAt": iso(start), "endsAt": iso(end), "handoverAt": hhmm(end),
    }


def next_shift_of(dt):
    """下一班（交接的另一端）。用当前班的结束时刻去问，边界自然对齐。"""
    cur = shift_of(dt)
    return shift_of(parse(cur["endsAt"]))
