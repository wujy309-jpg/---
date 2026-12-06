"""
角色与动作白名单。

和上一版最大的差别：**没有 token 表**。角色是查出来的——
员工账号上的 role 字段、床边设备绑定的床位、家属邀请码绑定的老人。
所以「谁能做什么」只有一处：这张白名单，加上服务端的路由分层。

两条刻意的归属：
  1. nurse.confirm 只给 relief —— 接班的人确认，交班的人不能替对方签字。
  2. 交接单的修改（nurse.edit）只给交班的人 —— 那是她口述的东西。

名册维护（机构/床位/档案/账号/家属绑定）不在这张表里：
它属于管理面，由 `can_manage()` 单独判定，和临床动作分开。
"""

ROLES = ("admin", "nurse", "relief", "elder", "family")

ROLE_LABEL = {
    "admin": "院长",
    "nurse": "护理员",
    "relief": "替班护理员",
    "elder": "床边",
    "family": "家属",
}

# 每个角色能调用哪些临床动作。不在表里的一律 403。
ALLOWED = {
    "nurse": {"nurse.say", "nurse.skip", "nurse.next", "nurse.edit", "nurse.note",
              "nurse.record", "nurse.meal", "open.close", "shift.out"},
    # 替班现在只有问询与确认。拍照记一餐的界面只在护理端有，
    # 所以这里先不授——授了也没有入口，等于一条查不出问题的空权限。
    "relief": {"relief.ask", "nurse.confirm", "open.close", "shift.out", "nurse.record"},
    "elder": {"elder.say", "elder.call"},
    "family": {"family.change", "family.open", "family.undo", "family.resolve",
               "family.confirm"},
    # 院长在临床面上只读；运维动作（重发通知）单独给。
    "admin": {"outbox.retry", "outbox.test"},
}

# 每个角色登录后进哪一页。
HOME = {"admin": "/admin", "nurse": "/nurse", "relief": "/nurse",
        "elder": "/elder", "family": "/family"}


def may(role, action):
    return action in ALLOWED.get(role, set())


def can_manage(role):
    """名册与配置的维护权。只有院长。"""
    return role == "admin"


def home(role):
    return HOME.get(role, "/login")


def label(role):
    return ROLE_LABEL.get(role, role)
