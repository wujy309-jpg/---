"""
角色与权限。这是「拆开」的第一层：入口不同、身份不同、能做的事不同。

token 放 URL 里当然不是生产做法（生产应该是登录态 + JWT + 设备绑定），
但骨架要先站住：**服务端认人，而不是前端藏按钮**。
"""

import os

TOKENS = {
    # id = 工号。姓名会重（一层楼两个「李秀莲」不稀奇），工号不会——
    # 所以身份以工号认，姓名只用来在界面上显示。
    "nurse-li":     {"role": "nurse",  "id": "HL-0731", "name": "李秀莲", "title": "白班护理员",  "app": "/nurse/"},
    "relief-zhou":  {"role": "relief", "id": "HL-0812", "name": "小周",   "title": "夜班替班",    "app": "/nurse/"},
    "elder-wang":   {"role": "elder",  "name": "王秀兰", "title": "3 床",        "app": "/elder/"},
    "fam-daughter": {"role": "family", "name": "女儿",   "title": "家属",        "app": "/family/"},
    "boss":         {"role": "admin",  "name": "院长",   "title": "院长",        "app": "/admin/"},
    # 演示控制台 token 可用环境变量覆盖；它不该和产品共用一套身份
    os.environ.get("CONSOLE_TOKEN") or "console":
        {"role": "console", "name": "演示控制台", "title": "开发者", "app": "/console/"},
}

# 每个角色能调用哪些动作。不在表里的一律 403。
#
# 两条刻意的归属：
#   1. nurse.confirm 只给 relief —— 接班的人确认，交班的人不能替对方签字。
#   2. 交接单的修改（nurse.edit）只给交班的人 —— 那是她口述的东西。
ALLOWED = {
    "nurse":   {"nurse.say", "nurse.skip", "nurse.edit", "nurse.check", "nurse.note", "open.close"},
    "relief":  {"relief.ask", "nurse.confirm", "open.close"},
    "elder":   {"elder.say", "elder.next", "elder.call"},
    "family":  {"family.change", "family.open", "family.undo", "family.resolve"},
    "admin":   set(),
    "console": {"reset"},
}


def resolve(token):
    return TOKENS.get(token or "")


def may(role, action):
    return action in ALLOWED.get(role, set())
