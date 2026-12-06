"""
架构约束测试。不验证业务行为，只钉死几条「这个项目之所以还算个工程」的边界。

    python3 -m unittest discover -s tests -v

每一条都对应一个真实踩过的坑，或者这次改造刻意删掉的东西：
    1. 规则层里藏着一个没人用的模型客户端，变量写错也没人发现（死代码）
    2. 领域层直接 print，日志无法结构化
    3. 密钥写进源码
    4. 演示控制台、演示时钟、设备 token 又回到产品里
"""
import inspect
import os
import re
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
SERVER = os.path.join(ROOT, "server")
sys.path.insert(0, SERVER)

import roles  # noqa: E402
from domain import agent, engine, llm  # noqa: E402

NETWORK = ("urllib.request", "http.client", "requests", "socket.connect", "httpx")


def source(mod):
    return inspect.getsource(mod)


def read(path):
    with open(path, encoding="utf-8") as fh:
        return fh.read()


def domain_modules():
    base = os.path.join(SERVER, "domain")
    return [os.path.join(base, f) for f in sorted(os.listdir(base))
            if f.endswith(".py") and not f.startswith("__")]


def server_modules():
    out = []
    for base, dirs, files in os.walk(SERVER):
        dirs[:] = [d for d in dirs if d != "__pycache__"]
        for f in sorted(files):
            if f.endswith(".py"):
                out.append(os.path.join(base, f))
    return out


class ArchitectureTest(unittest.TestCase):
    def test_engine_has_no_llm_client(self):
        """规则层不许持有网络客户端。模型只走 agent + llm 这一条路。"""
        src = source(engine)
        for bad in NETWORK:
            self.assertNotIn(bad, src, "engine.py 不该出现 %s" % bad)
        self.assertFalse(hasattr(engine, "llm_extract"), "死代码回归：engine 里又出现了第二个抽取入口")
        self.assertFalse(hasattr(engine, "extract"), "抽取入口应当只有 agent.run / engine.rule_extract")

    def test_env_is_read_only_in_config(self):
        """环境变量只在一个文件里读。散落各处就没法审计、没法轮换、也没法说清依赖。"""
        offenders = []
        for path in server_modules():
            if os.path.abspath(path) == os.path.abspath(os.path.join(SERVER, "config.py")):
                continue
            if "os.environ" in read(path):
                offenders.append(os.path.relpath(path, ROOT))
        self.assertEqual(offenders, [], "这些文件自己读了环境变量：%s" % offenders)

    def test_no_hardcoded_secrets_in_repo(self):
        """源码、前端、文档里不许出现 sk- 开头的密钥。"""
        pattern = re.compile(r"sk-[A-Za-z0-9]{16,}")
        for base, dirs, files in os.walk(ROOT):
            dirs[:] = [d for d in dirs if d not in
                       ("vendor", "models", "data", ".git", "__pycache__", "node_modules",
                        "archive", "docs")]
            for f in files:
                if not f.endswith((".py", ".js", ".html", ".sh", ".css", ".yml", ".yaml")):
                    continue
                path = os.path.join(base, f)
                try:
                    text = read(path)
                except (UnicodeDecodeError, OSError):
                    continue
                self.assertIsNone(pattern.search(text), "疑似硬编码密钥：%s" % path)

    def test_domain_does_not_print(self):
        """领域层只管算，怎么记录由 app.py 的日志层决定。"""
        for path in domain_modules():
            self.assertNotRegex(read(path), r"(?m)^\s*print\(",
                                "%s 里有 print" % os.path.basename(path))

    def test_agent_is_the_only_model_path(self):
        """agent 用的是 llm.chat；它拿不到状态，只能产出意图白板。"""
        src = source(agent)
        self.assertIn("llm.chat", src)
        self.assertNotIn("STATE", src, "智能体不该碰到全局状态")
        self.assertIsNone(agent.run("三床咳得厉害", {}) if not llm.available() else None)

    def test_domain_has_no_resident_data(self):
        """名册是数据，不是代码。领域层里不该出现任何一位具体老人的名字。"""
        blob = "\n".join(read(p) for p in domain_modules())
        for name in ("王秀兰", "陈桂兰", "刘秀英", "赵秀芝", "孙尽忠", "周玉梅", "demo"):
            self.assertNotIn(name, blob, "具体数据又回到领域层了：%s" % name)

    def test_no_demo_console_and_no_device_tokens(self):
        """演示控制台、设备 token 表、代演入口都从产品里删掉了。"""
        self.assertFalse(os.path.exists(os.path.join(ROOT, "console")), "console/ 不该回来")
        self.assertFalse(os.path.exists(os.path.join(SERVER, "seed")), "server/seed/ 不该回来")
        self.assertFalse(os.path.exists(os.path.join(SERVER, "session.py")), "设备会话表不该回来")
        self.assertFalse(hasattr(roles, "resolve_actor"), "代演入口不该回来")
        self.assertFalse(hasattr(roles, "DEFAULT_TOKENS"), "写死的设备 token 不该回来")
        import config
        for name in ("JB_CLOCK", "JB_DAY", "DEVICE_TOKENS", "CONSOLE_TOKEN"):
            self.assertFalse(hasattr(config, name), "演示配置项不该回来：%s" % name)
        blob = "\n".join(read(p) for p in server_modules()
                          if not p.endswith("config.py"))   # config 的注释会提到删掉了什么
        for bad in ("JB_CLOCK", "JB_DAY", "DEVICE_TOKENS", "CONSOLE_TOKEN", "?t="):
            self.assertNotIn(bad, blob, "演示装置又回到服务端了：%s" % bad)

    def test_clock_has_no_demo_mode(self):
        from domain import clock
        self.assertFalse(hasattr(clock, "demo"), "演示时钟不该回来")
        self.assertFalse(hasattr(clock, "demo_start"), "演示时钟不该回来")

    def test_passwords_are_hashed(self):
        """账号表只存哈希；源码里不该有 password 明文列。"""
        auth_src = read(os.path.join(SERVER, "auth.py"))
        self.assertIn("hash_password", auth_src)
        self.assertIn("scrypt", auth_src)
        self.assertIn("pbkdf2", auth_src)
        org_src = read(os.path.join(SERVER, "org.py"))
        self.assertIn("password_hash", org_src)
        self.assertNotRegex(org_src, r"password\s+TEXT", "别存明文密码")

    def test_sessions_are_opaque_and_expiring(self):
        auth_src = read(os.path.join(SERVER, "auth.py"))
        self.assertIn("secrets.token_urlsafe", auth_src)
        self.assertIn("expires_at", auth_src)
        self.assertIn("X-CSRF-Token", read(os.path.join(SERVER, "app.py")))

    def test_state_module_has_no_network(self):
        src = read(os.path.join(SERVER, "domain", "state.py"))
        for bad in NETWORK:
            self.assertNotIn(bad, src)

    def test_meal_rules_have_no_network(self):
        """进食规则和 engine 一样是确定性代码：换算、分类、落账，不联网。

        看图是另一条路（agent.meal_proposal → llm.vision_chat），
        不能让规则层顺手也持有网络能力。
        """
        src = read(os.path.join(SERVER, "domain", "meal.py"))
        for bad in NETWORK:
            self.assertNotIn(bad, src, "meal.py 不该出现 %s" % bad)

    def test_meal_photo_is_capped_before_it_reaches_the_model(self):
        """一张照片进来，先过角色、体积、类型三道闸，再谈认不认。

        没有上限的话，一把 key 被一个人用一张 30MB 的原图打穿只是时间问题。
        """
        src = read(os.path.join(SERVER, "app.py"))
        self.assertIn("config.MEAL_MAX_BYTES", src)
        self.assertIn('"image/jpeg", "image/png", "image/webp"', src)
        self.assertIn("_meal_allow(", src, "拍照接口没有限速")
        self.assertIn("这个端不能拍照记餐", src)

    def test_frontend_has_no_demo_shortcuts(self):
        """前端不许再出现「换 token 进另一种身份」的入口。"""
        app_js = read(os.path.join(ROOT, "web", "app.js"))
        store_js = read(os.path.join(ROOT, "web", "lib", "store.js"))
        for bad in ("?t=", "/console", "inspect", "reset("):
            self.assertNotIn(bad, app_js, "前端不该出现 %s" % bad)
        self.assertIn("/api/me", store_js, "身份只能从 /api/me 来")

    def test_demo_mode_is_off_by_default(self):
        """演示账号是开发开关；默认必须关闭，且接口由它把门。"""
        import config
        self.assertFalse(config.DEMO_MODE, "测试环境不该默认打开演示模式")
        app_src = read(os.path.join(SERVER, "app.py"))
        self.assertIn("config.DEMO_MODE", app_src, "演示账号接口必须检查 DEMO_MODE")

    def test_role_matrix(self):
        self.assertTrue(roles.may("nurse", "nurse.say"))
        self.assertFalse(roles.may("nurse", "nurse.confirm"))
        self.assertTrue(roles.may("relief", "nurse.confirm"))
        self.assertFalse(roles.may("family", "nurse.say"))
        self.assertFalse(roles.may("elder", "family.change"))
        self.assertTrue(roles.can_manage("admin"))
        self.assertFalse(roles.can_manage("nurse"))
        self.assertEqual(roles.home("admin"), "/admin")


if __name__ == "__main__":
    unittest.main()
