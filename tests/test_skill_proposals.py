"""Offline tests for Stage 1+ inert skill-proposal workflow."""
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from celestia.approvals import FileApprovalStore  # noqa: E402
from celestia.ledger import FileLedger  # noqa: E402
from celestia.policy import RiskTier, ToolPolicy  # noqa: E402
from core import skills  # noqa: E402
from core.memory import Memory  # noqa: E402
from core.orchestrator import Orchestrator  # noqa: E402
from core.skill_proposals import SkillProposalStore, validate_skill_slug  # noqa: E402
from tools import REGISTRY, skills as skill_tools  # noqa: E402


class FakeLLM:
    def __init__(self, replies):
        self.replies = list(replies)

    def get_response(self, _messages):
        return self.replies.pop(0)

    def stream_response(self, messages):
        yield self.get_response(messages)


class SkillProposalTests(unittest.TestCase):
    def setUp(self):
        skills.reset_skills()
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.proposals_file = self.root / "memory" / "skill_proposals.json"
        self.skills_dir = self.root / "skills"
        self.skills_dir.mkdir(parents=True, exist_ok=True)
        self.store = SkillProposalStore(self.proposals_file, skills_dir=self.skills_dir)

    def tearDown(self):
        skill_tools.set_proposal_store(None)
        skill_tools.set_memory(None)
        skills.reset_skills()
        self.tmp.cleanup()

    def test_only_propose_skill_is_model_tool_and_requires_approval(self):
        self.assertIn("propose_skill", REGISTRY)
        self.assertEqual(ToolPolicy().risk_for("propose_skill"), RiskTier.APPROVAL_REQUIRED)
        for host_only in ("approve_skill", "reject_skill", "install_skill", "uninstall_skill", "decide_skill_proposal"):
            self.assertNotIn(host_only, REGISTRY)

    def test_slug_validation_blocks_traversal_and_reserved_names(self):
        self.assertEqual(validate_skill_slug("Meeting Summarizer"), "meeting_summarizer")
        for bad in ("", "___", "briefing", "__init__", "../evil", "a\\b"):
            with self.assertRaises(ValueError):
                validate_skill_slug(bad)

    def test_propose_remains_inert_outside_skills_until_human_approves_and_installs(self):
        skill_tools.set_proposal_store(self.store)
        # Adversarial instructions containing quotes/newlines/python syntax must remain pure inert text
        adversarial_instr = 'Summarize notes.\n"; import os; os.system("calc"); #'
        msg = skill_tools.propose_skill(
            name="Meeting Notes",
            description="Format meeting notes concisely.",
            instructions=adversarial_instr,
            rationale="Repeated workflow",
        )
        self.assertIn("Proposed inert candidate skill", msg)

        # Must NOT touch skills_dir or active skills before approval
        self.assertEqual(list(self.skills_dir.glob("*.py")), [])
        self.assertEqual(skills.skills(), [])
        self.assertTrue(self.proposals_file.is_file())

        pending = self.store.list(status="pending")
        self.assertEqual(len(pending), 1)
        pid = pending[0]["id"]

        # Deduplicate identical pending proposal
        dup = self.store.propose("Meeting Notes", "Format meeting notes concisely.", adversarial_instr)
        self.assertEqual(dup["id"], pid)

        # Human approval & install writes deterministic constants-only module and loads skill
        ok, install_msg, updated = self.store.decide(pid, approve=True, install=True, reload_skills=True)
        self.assertTrue(ok, install_msg)
        self.assertEqual(updated["status"], "installed")
        installed_path = self.skills_dir / "meeting_notes.py"
        self.assertTrue(installed_path.is_file())
        module_src = installed_path.read_text(encoding="utf-8")
        self.assertIn("SKILL_TOOLS = []", module_src)
        self.assertIn("Meeting Notes", [s.name for s in skills.skills()])
        loaded = skills.get_skill("Meeting Notes")
        self.assertEqual(loaded.instructions, adversarial_instr)

        # Orchestrator prompt includes newly installed skill
        orch = Orchestrator(memory=Memory(self.root / "memory"))
        self.assertIn("Meeting Notes", orch._system_prompt())

        # Uninstall rolls back managed skill cleanly
        ok_un, _, un_row = self.store.uninstall_proposal(pid, reload_skills=True)
        self.assertTrue(ok_un)
        self.assertEqual(un_row["status"], "uninstalled")
        self.assertFalse(installed_path.exists())
        self.assertIsNone(skills.get_skill("Meeting Notes"))

    def test_reject_leaves_skills_dir_untouched_and_refuses_non_managed_overwrite(self):
        p1 = self.store.propose("Alpha", "Alpha desc", "Alpha instr")
        ok, _, row = self.store.decide(p1["id"], approve=False)
        self.assertTrue(ok)
        self.assertEqual(row["status"], "rejected")
        self.assertEqual(list(self.skills_dir.glob("*.py")), [])

        # Non-managed existing file must never be overwritten
        (self.skills_dir / "custom_handwritten.py").write_text("SKILL_NAME = 'custom'\n", encoding="utf-8")
        p2 = self.store.propose("custom_handwritten", "Desc", "Instr")
        ok_over, msg_over, _ = self.store.decide(p2["id"], approve=True, install=True)
        self.assertFalse(ok_over)
        self.assertIn("non-managed", msg_over)

    def test_managed_orchestrator_requires_approval_before_creating_skill_proposal(self):
        mem = Memory(self.root / "managed_mem")
        ledger = FileLedger(self.root / "ledger.json")
        approvals = FileApprovalStore(self.root / "approvals.json", ledger=ledger)
        task = ledger.create_task("Propose skill", realm="personal")
        llm = FakeLLM([
            json.dumps({
                "action": "tool",
                "tool": "propose_skill",
                "args": {
                    "name": "Checklist",
                    "description": "Use checklists.",
                    "instructions": "Format checklists cleanly.",
                },
            })
        ])
        orch = Orchestrator(llm=llm, memory=mem, approval_store=approvals, ledger=ledger)
        reply = orch.execute_turn([{"role": "user", "content": "Propose checklist skill"}], task_id=task.id, stop_on_approval=True)
        self.assertIn("WAITING_APPROVAL", reply)
        self.assertFalse((mem.dir / "skill_proposals.json").exists())


if __name__ == "__main__":
    unittest.main()
