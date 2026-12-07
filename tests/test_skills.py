"""Phase 8 skill-system + personality tests."""
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import persona, skills  # noqa: E402
from core.memory import Memory  # noqa: E402
from core.orchestrator import Orchestrator  # noqa: E402
from tools import REGISTRY  # noqa: E402


class PersonaTests(unittest.TestCase):
    def test_default_personality_sharp_witty_concise(self):
        p = persona.personality().lower()
        self.assertIn("witty", p)
        self.assertIn("concise", p)
        self.assertTrue(persona.persona_intro().startswith("You are PAIMON"))
        self.assertIn("answer", persona.CREATOR_RULE.lower())
        self.assertIn("creator", persona.CREATOR_RULE.lower())


class SkillTests(unittest.TestCase):
    def setUp(self):
        skills.reset_skills()

    def tearDown(self):
        skills.reset_skills()

    def test_register_and_list(self):
        skills.register_skill("demo", "A demo.", "Use carefully.", ["x"], module="t")
        self.assertIn("demo", [s.name for s in skills.skills()])
        self.assertIs(skills.get_skill("demo").name, "demo")
        self.assertIn("demo", skills.skill_instructions())
        self.assertIn("Use carefully.", skills.skill_instructions())
        self.assertTrue(skills.unregister_skill("demo"))

    def test_builtin_briefing_skill_loads(self):
        skills.load_skills(force=True)
        names = [s.name for s in skills.skills()]
        self.assertIn("briefing", names)
        self.assertIn("daily_briefing", REGISTRY)
        self.assertIn("daily_briefing", skills.get_skill("briefing").tools)

    def test_drop_in_module_discovery(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "my_skill.py"
            p.write_text(textwrap.dedent('''
                from tools import register
                SKILL_NAME = "dropped"
                SKILL_DESCRIPTION = "Dropped in."
                SKILL_INSTRUCTIONS = "Say hello."
                SKILL_TOOLS = ["dropped_ping"]
                @register("dropped_ping", "Ping.")
                def dropped_ping() -> str:
                    return "pong"
            '''), encoding="utf-8")
            skills.load_skills(skills_dir=d, force=True)
            self.assertIn("dropped", [s.name for s in skills.skills()])
            self.assertIn("dropped_ping", REGISTRY)
            self.assertIn("Say hello.", skills.skill_instructions())

    def test_broken_skill_does_not_crash_loader(self):
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "good.py").write_text("SKILL_NAME='good'\n", encoding="utf-8")
            (Path(d) / "bad.py").write_text("raise RuntimeError('boom')\n", encoding="utf-8")
            skills.load_skills(skills_dir=d, force=True)
            self.assertIn("good", [s.name for s in skills.skills()])

    def test_orchestrator_prompt_includes_skills(self):
        skills.register_skill("zz", "Zed skill.", "Always do zed.", [], module="t")
        with tempfile.TemporaryDirectory() as tmp:
            orch = Orchestrator(memory=Memory(Path(tmp)))
            prompt = orch._system_prompt()
            self.assertIn("zz", prompt)
            self.assertIn("Always do zed.", prompt)
            self.assertIn("Active skills", prompt)


class ForgetFactTests(unittest.TestCase):
    def test_forget_fact_tool_proposes_until_human_approval(self):
        from tools import notes

        with tempfile.TemporaryDirectory() as tmp:
            mem = Memory(Path(tmp))
            notes.set_memory(mem)
            mem.add_fact("likes dry humour")
            self.assertIn("likes dry humour", mem.facts())
            self.assertIn("Proposed forgetting", notes.forget_fact("likes dry humour"))
            self.assertIn("likes dry humour", mem.facts())
            proposals = mem.fact_proposals(status="pending")
            self.assertEqual(len(proposals), 1)
            ok, msg = mem.decide_fact_proposal(proposals[0]["id"], approve=True)
            self.assertTrue(ok, msg)
            self.assertEqual(mem.facts(), [])
            self.assertIn("No such fact", notes.forget_fact("nope"))
            notes.set_memory(None)


if __name__ == "__main__":
    unittest.main()
