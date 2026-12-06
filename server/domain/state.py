"""领域状态机（门面）。

外部只需要这一个模块：`state.apply()` 是唯一写入口，`state.view_for()` 是唯一读出口。
真正的实现在同目录的五个模块里，按事分家——想看哪一块就打开哪一个：

    core.py       STATE、时间、落盘、名册投影、通知、记忆写入原语
    handover.py   口述 → 交接单（nurse_say / build_handover / confirm_shift）
    bedside.py    床边端与替班（elder_say / relief_ask）
    family.py     家属端（探视、更正、确认、追看）
    views.py      按角色裁剪视图（view_for / _admin_view / archive_day）

这个文件把它们再导出，所以 `state.xxx` 的老写法一行都不用改。
"""

import datetime
import re
import threading
import time

import config
import content
from . import clock

from . import engine
from . import memory
from . import agent
from . import meal

from .core import (  # noqa: F401
    DAY, LOCK, PERIOD, STATE, WEEKDAY, _COND, _REV, _bed_key, _beds_in, _blank_session,
    _discussed_beds, _is_today, _it, _key, _migrate_shape, _rebind, _session_bed, _sheet_count,
    _sheet_day, _visit_fid, today_confirmed, today_handovers,
    activate, active_bed, add_audit, add_event, bed_num, boot, bump_rev, care_events, care_kind,
    changed_beds, clock_dt, contact_of, cur, current_rev, date_full, day_key, elder_state,
    ensure_visit_fact, fact, family_confirm, family_state, fresh, handover_for, handover_items,
    item_text, mark_visit_changed, next_shift_info, notify, notify_for, notify_test, parse_day,
    pending_beds, person, relief_state, reset, resident_label, resident_name, residents,
    same_person, session_for, set_visit, shift_info, stamp, stamp_iso, sync_roster, tick,
    visit_changed, visit_of, wait_for_change,
    calendar_counts, day_key_of, day_records,
)
from .handover import (  # noqa: F401
    _absorb_other_beds, _agent_snapshot, _amend, _clean_todo, _norm_tag, _understand,
    build_handover, close_open, confirm_shift, edit_handover, fact_count, handover_count,
    note_care, nurse_collect, nurse_next, nurse_say, nurse_skip, open_risk, oral_count, prepare,
    shift_out,
)
from .family import (  # noqa: F401
    change_visit, family_change, family_resolve, family_today, family_undo, parse_visit,
)
from .bedside import (  # noqa: F401
    bed_of, call_state, elder_call, elder_say, relief_ask,
)
from .views import (  # noqa: F401
    _admin_view, _confirm_block, _doers, _handovers_rows, _hbed, _hbed_raw, _shift_pair,
    _stale_today_snapshot,
    _shift_rows, archive_day, archive_list, changed_rows, coverage, family_watch, profile_rows,
    profile_view, queue_rows, resident_rows, shift_block, view_for, visit_options,
)



# ─────────────────────────── 动作分发 ───────────────────────────
def apply(role, who, action, payload, pre=None, bed=None, key=None):
    """who 可能是登录态里的身份 dict，也可能只是一个姓名。

    身份一律以传入的 who 为准，不采信 payload 里的 by——前端说「我是谁」不算数，
    登录态说才算数；工号也是从这条路上带进每一条记录的。测试和脚本可以只传
    姓名（那时工号为空），但绝不按姓名去猜工号。
    """
    by_name, by_id = person(who)
    if action == "nurse.say":
        nurse_say(payload.get("text"), ag=pre, who=who)
    elif action == "nurse.skip":
        nurse_skip()
    elif action == "nurse.next":
        nurse_next()
    elif action == "nurse.confirm":
        confirm_shift(payload.get("by") or who)
    elif action == "nurse.edit":
        edit_handover(int(payload.get("index", -1)), payload.get("text"), who=who)
    elif action == "nurse.note":
        note_care(payload.get("bed") or bed, payload.get("text"), payload.get("kind"), who)
    elif action == "nurse.record":
        nurse_collect(payload.get("bed") or bed, payload.get("text"), who)
    elif action == "shift.out":
        shift_out(who)
    elif action == "nurse.meal":
        meal.record(payload.get("bed") or bed, payload.get("slot"), payload.get("eaten"),
                    payload.get("items"), payload.get("note"), who,
                    engine=payload.get("engine") or "manual")
    elif action == "elder.say":
        elder_say(payload.get("text"), bed=bed)
    elif action == "elder.call":
        elder_call(bed=bed)
    elif action == "relief.ask":
        relief_ask(payload.get("text"), by_name, key)
    elif action == "family.change":
        family_change(payload.get("raw"), bed, by_name)
    elif action == "family.open":
        family_state(bed)["open"] = bool(payload.get("open"))
    elif action == "family.undo":
        family_undo(bed, by_name)
    elif action == "family.resolve":
        family_resolve(int(payload.get("index", -1)), bool(payload.get("accept")),
                       payload.get("text"), bed)
    elif action == "open.close":
        close_open(payload.get("id"), payload.get("by") or who, payload.get("note"))
    # 先冻结当天这一份，再落库：存档没算出来就不该写进去。
    archive_day()
    memory.save(STATE)
    bump_rev()
