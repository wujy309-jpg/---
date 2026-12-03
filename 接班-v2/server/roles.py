"""
角色与权限。这是「拆开」的第一层：入口不同、身份不同、能做的事不同。

token 在这里是「设备凭证」，不是登录态。当前实现见 server/session.py：
URL 里只出现一次，服务端换成 HttpOnly cookie，之后 API 一律用 cookie 或
Authorization: Bearer。

骨架先站住的那条没变：**服务端认人，而不是前端藏按钮**。
"""

import json

import config
from obs import log

# 演示用的设备凭证。生产里应由机构签发（见 config.DEVICE_TOKENS）。
DEFAULT_TOKENS = {
    "nurse-li":     {"role": "nurse",  "name": "李秀莲", "title": "早班护理员",  "app": "/nurse/"},
    "relief-zhou":  {"role": "relief", "name": "小周",   "title": "夜班替班",    "app": "/nurse/"},
    "elder-wang":   {"role": "elder",  "name": "王秀兰", "title": "3 床", "bed": 3, "app": "/elder/"},
    "fam-daughter": {"role": "family", "name": "女儿",   "title": "家属", "bed": 3, "app": "/family/"},
    "boss":         {"role": "admin",  "name": "院长",   "title": "院长",        "app": "/admin/"},
}


def _tokens():
    tokens = {k: dict(v) for k, v in DEFAULT_TOKENS.items()}
    if config.DEVICE_TOKENS:
        try:
            configured = json.loads(config.DEVICE_TOKENS)
            if not isinstance(configured, dict):
                raise ValueError("JB_TOKENS 必须是对象")
            tokens = configured
        except (ValueError, TypeError) as exc:
            # 配置坏了不能静默退回演示凭证——那样生产会悄悄用上 demo 的身份。
            log.error("config.invalid", key="JB_TOKENS", error=str(exc)[:160])
            raise SystemExit("JB_TOKENS 格式不对：%s" % exc)
    # 控制台身份永远单独注入，且只来自 CONSOLE_TOKEN
    tokens[config.CONSOLE_TOKEN] = {"role": "console", "name": "演示控制台",
                                    "title": "开发者", "app": "/console/"}
    return tokens


TOKENS = _tokens()

# 每个角色能调用哪些动作。不在表里的一律 403。
#
# 两条刻意的归属：
#   1. nurse.confirm 只给 relief —— 接班的人确认，交班的人不能替对方签字。
#   2. 交接单的修改（nurse.edit）只给交班的人 —— 那是她口述的东西。
ALLOWED = {
    "nurse":   {"nurse.say", "nurse.skip", "nurse.next", "nurse.edit", "open.close"},
    "relief":  {"relief.ask", "nurse.confirm", "open.close"},
    "elder":   {"elder.say", "elder.call"},
    "family":  {"family.change", "family.open", "family.undo", "family.resolve"},
    "admin":   set(),
    # 演示控制台可以「代演」产品里的动作（见 resolve_actor），但权限仍按被代演的角色算。
    # 它自己只多一个 reset。
    "console": {"reset", "outbox.retry"},
}


def resolve(token):
    return TOKENS.get(token or "")


def may(role, action):
    return action in ALLOWED.get(role, set())


def resolve_actor(value):
    """把 token 或人名解析成身份。只给演示控制台代演用。

    返回 (token, identity) 或 (None, None)。调用方必须自己确认「调用者是 console」，
    否则这就是一个后门。
    """
    if not value:
        return None, None
    if value in TOKENS:
        return value, TOKENS[value]
    for token, info in TOKENS.items():
        if info["name"] == value:
            return token, info
    return None, None
