"""
架构约束测试。它们不验证业务行为，只钉死几条「这个项目之所以还算个工程」的边界。

    python3 -m unittest discover -s tests -v

每一条都对应一个真实踩过的坑：
    1. 规则层里曾经藏着一个没人用的模型客户端，变量写错也没人发现（NameError 死代码）
    2. 领域层曾经直接 print，日志无法结构化
    3. 密钥曾经差点写进源码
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
from domain import agent, clock, engine, llm, state  # noqa: E402

NETWORK = ("urllib.request", "http.client", "requests", "socket.connect", "httpx")


def source(mod):
    return inspect.getsource(mod)


def domain_modules():
    base = os.path.join(SERVER, "domain")
    return [os.path.join(base, f) for f in sorted(os.listdir(base))
            if f.endswith(".py") and not f.startswith("__")]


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
        for base, dirs, files in os.walk(SERVER):
            dirs[:] = [d for d in dirs if d != "__pycache__"]
            for f in sorted(files):
                if not f.endswith(".py"):
                    continue
                path = os.path.join(base, f)
                if os.path.abspath(path) == os.path.abspath(os.path.join(SERVER, "config.py")):
                    continue
                with open(path, encoding="utf-8") as fh:
                    if "os.environ" in fh.read():
                        offenders.append(os.path.relpath(path, ROOT))
        self.assertEqual(offenders, [], "这些文件自己读了环境变量：%s" % offenders)

    def test_no_hardcoded_secrets_in_repo(self):
        """源码与前端里不许出现 sk- 开头的密钥，也不许出现 .env 的值。"""
        pattern = re.compile(r"sk-[A-Za-z0-9]{16,}")
        for base, dirs, files in os.walk(ROOT):
            dirs[:] = [d for d in dirs if d not in
                       ("vendor", "models", "data", ".git", "__pycache__", "node_modules")]
            for f in files:
                if not f.endswith((".py", ".js", ".html", ".sh", ".md", ".css", ".yml", ".yaml")):
                    continue
                path = os.path.join(base, f)
                try:
                    with open(path, encoding="utf-8") as fh:
                        text = fh.read()
                except (UnicodeDecodeError, OSError):
                    continue
                self.assertIsNone(pattern.search(text), "疑似硬编码密钥：%s" % path)

    def test_domain_does_not_print(self):
        """领域层只管算，怎么记录由 app.py 的日志层决定。"""
        for path in domain_modules():
            with open(path, encoding="utf-8") as fh:
                body = fh.read()
            self.assertNotRegex(body, r"(?m)^\s*print\(", "%s 里有 print" % os.path.basename(path))

    def test_agent_is_the_only_model_path(self):
        """agent 用的是 llm.chat；它拿不到状态，只能产出意图白板。"""
        src = source(agent)
        self.assertIn("llm.chat", src)
        self.assertNotIn("STATE", src, "智能体不该碰到全局状态")
        # 模型不可用时，它必须干净地说「我不能」，而不是自己造数据
        self.assertIsNone(agent.run("三床咳得厉害", {}) if not llm.available() else None)

    def test_demo_script_lives_in_console_not_domain(self):
        """演示台词属于演示，不属于状态机。它在 console/ 里，领域层一行都不许有。"""
        blob = "\n".join(open(p, encoding="utf-8").read() for p in domain_modules())
        for line in ("我妈怎么还不来接我", "三床那个老太太今儿个有点闹", "更黄就叫护士"):
            self.assertNotIn(line, blob, "台词又回到领域层了：%s" % line)
        console = open(os.path.join(ROOT, "console", "app.js"), encoding="utf-8").read()
        for line in ("我妈怎么还不来接我", "更黄就叫护士"):
            self.assertIn(line, console, "控制台里少了台词：%s" % line)

    def test_console_needs_impersonation_to_act(self):
        """控制台本身没有产品权限；代演时才按被代演的角色校验。"""
        self.assertFalse(roles.may("console", "nurse.say"))
        token, ident = roles.resolve_actor("李秀莲")
        self.assertEqual(token, "nurse-li")
        self.assertEqual(ident["role"], "nurse")
        self.assertTrue(roles.may(ident["role"], "nurse.say"))
        self.assertEqual(roles.resolve_actor("查无此人"), (None, None))

    def test_state_module_has_no_network(self):
        src = source(state)
        for bad in NETWORK:
            self.assertNotIn(bad, src)


if __name__ == "__main__":
    unittest.main()
