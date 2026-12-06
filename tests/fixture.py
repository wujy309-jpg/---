"""
测试用的机构数据。

这不是产品数据：产品里的名册来自 `server/org.py`（数据库）。
测试需要一份确定的六床位名册，才能验证「六个人都能被交到」这类事，
所以在这里显式建一份，并由 `state.sync_roster()` 注进去。
"""
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "server"))

from domain import memory, state  # noqa: E402

WARD = 32

ROSTER = [
    {"bed": 3, "residentId": 1, "name": "王秀兰", "age": 86, "gender": "女",
     "tag": "阿尔茨海默病中期", "note": "她叫王老师，别叫奶奶", "visit": "周三上午"},
    {"bed": 4, "residentId": 2, "name": "陈桂兰", "age": 81, "gender": "女",
     "tag": "高血压", "note": "", "visit": "周四下午"},
    {"bed": 5, "residentId": 3, "name": "刘秀英", "age": 79, "gender": "女",
     "tag": "2 型糖尿病", "note": "", "visit": "周五下午"},
    {"bed": 6, "residentId": 4, "name": "赵秀芝", "age": 88, "gender": "女",
     "tag": "长期卧床", "note": "", "visit": "周日上午"},
    {"bed": 7, "residentId": 5, "name": "孙尽忠", "age": 84, "gender": "男",
     "tag": "髋关节术后", "note": "", "visit": "周三上午"},
    {"bed": 8, "residentId": 6, "name": "周玉梅", "age": 76, "gender": "女",
     "tag": "轻度认知障碍", "note": "", "visit": "周三上午"},
]

CONTACTS = {
    3: {"name": "王芳", "phone": "138****6721", "relation": "女儿"},
    4: {"name": "陈强", "phone": "139****0000", "relation": "儿子"},
}


def isolated_db(cls):
    """每个测试类一个临时库，互不共享。"""
    cls.tmp = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
    cls.tmp.close()
    memory.DB_PATH = cls.tmp.name


def boot(roster=None, ward=WARD, contacts=None):
    state.prepare = lambda text: None      # 测试里不调模型
    state.boot(roster if roster is not None else ROSTER, ward,
               contacts if contacts is not None else CONTACTS)


def cleanup(cls):
    try:
        os.unlink(cls.tmp.name)
    except OSError:
        pass


def wipe():
    """清空机构与账号相关的表，测试之间互不影响。"""
    conn = memory.connect()
    for table in ("sessions", "admin_audit", "elder_codes", "family_links", "kiosks", "residents",
                  "staff", "teams", "beds", "floors", "organizations"):
        conn.execute("DELETE FROM " + table)
    conn.commit()
    conn.close()
