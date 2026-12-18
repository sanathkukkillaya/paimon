"""Offline tests for scoped read-only workspace & notes search/reader tools."""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from celestia.approvals import FileApprovalStore  # noqa: E402
from celestia.ledger import FileLedger  # noqa: E402
from celestia.policy import RiskTier, ToolPolicy  # noqa: E402
from core.memory import Memory  # noqa: E402
from core.orchestrator import Orchestrator  # noqa: E402
from core.realm_environment import REALM_CONFIG_KEYS, clear_realm_settings  # noqa: E402
from tools import REGISTRY, workspace  # noqa: E402


class FakeLLM:
    def __init__(self, replies):
        self.replies = list(replies)

    def get_response(self, _messages):
        return self.replies.pop(0)

    def stream_response(self, messages):
        yield self.get_response(messages)


class WorkspaceToolsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.notes_dir = self.root / "memory" / "notes"
        self.ws_dir = self.root / "project"
        self.outside_dir = self.root / "outside"
        self.notes_dir.mkdir(parents=True, exist_ok=True)
        self.ws_dir.mkdir(parents=True, exist_ok=True)
        self.outside_dir.mkdir(parents=True, exist_ok=True)

        (self.notes_dir / "todo.md").write_text("# Today\n- Review Celestia plan\n- Buy coffee\n", encoding="utf-8")
        (self.ws_dir / "README.md").write_text("Line 1\nPAIMON workspace search target\nLine 3\n", encoding="utf-8")
        (self.ws_dir / "sub").mkdir()
        (self.ws_dir / "sub" / "guide.txt").write_text("alpha\nbeta\ngamma\n", encoding="utf-8")
        (self.outside_dir / "secret.txt").write_text("TOP_SECRET_OUTSIDE", encoding="utf-8")

        workspace.set_memory(None)
        workspace.set_workspace_roots([self.notes_dir, self.ws_dir])

    def tearDown(self):
        workspace.set_workspace_roots(None)
        workspace.set_memory(None)
        self.tmp.cleanup()

    def test_tools_are_registered_and_read_only(self):
        policy = ToolPolicy()
        for name in ("list_workspace_files", "search_workspace", "read_workspace_file"):
            self.assertIn(name, REGISTRY)
            self.assertEqual(policy.risk_for(name), RiskTier.READ_ONLY)

    def test_list_search_and_read_within_scope(self):
        listed = workspace.list_workspace_files()
        self.assertIn("todo.md", listed)
        self.assertIn("README.md", listed)
        self.assertIn("sub/guide.txt", listed)

        searched = workspace.search_workspace("search target")
        self.assertIn("README.md:2: PAIMON workspace search target", searched)

        sliced = workspace.read_workspace_file("sub/guide.txt", start_line=2, max_lines=2)
        self.assertIn("2: beta", sliced)
        self.assertIn("3: gamma", sliced)
        self.assertNotIn("1: alpha", sliced)

    def test_blocks_path_traversal_outside_abs_nul_ads_and_unc(self):
        for bad in (
            "../outside/secret.txt",
            "..\\outside\\secret.txt",
            str(self.outside_dir / "secret.txt"),
            "todo.md\x00.txt",
            "todo.md:hiddenstream",
            "\\\\evil-server\\share\\secret.txt",
        ):
            res = workspace.read_workspace_file(bad)
            self.assertTrue(res.startswith("Error: Access denied"), msg=f"Expected denial for {bad!r}, got {res!r}")

        search_escaped = workspace.search_workspace("TOP_SECRET", path="../outside")
        self.assertTrue(search_escaped.startswith("Error: Access denied"))

    def test_blocks_sensitive_files_and_dirs_even_inside_root(self):
        (self.ws_dir / ".env").write_text("LLM_API_KEY=sk-secret\n", encoding="utf-8")
        (self.ws_dir / ".env.personal").write_text("PAIMON_API_TOKEN=tok-123\n", encoding="utf-8")
        (self.ws_dir / ".env.example").write_text("LLM_API_KEY=your-key\n", encoding="utf-8")
        (self.ws_dir / "private.pem").write_text("PRIVATE KEY", encoding="utf-8")
        (self.ws_dir / "approvals.json").write_text("{}", encoding="utf-8")
        (self.ws_dir / "audit.jsonl").write_text("{}", encoding="utf-8")
        (self.ws_dir / ".git").mkdir()
        (self.ws_dir / ".git" / "config").write_text("[core]\n", encoding="utf-8")
        (self.ws_dir / "node_modules").mkdir()
        (self.ws_dir / "node_modules" / "pkg.js").write_text("console.log('secret')\n", encoding="utf-8")

        listed = workspace.list_workspace_files()
        listed_items = [line[2:] for line in listed.splitlines() if line.startswith("- ")]
        self.assertIn("project/.env.example", listed_items)
        for blocked in (
            "project/.env",
            "project/.env.personal",
            "project/private.pem",
            "project/approvals.json",
            "project/audit.jsonl",
            "project/.git/config",
            "project/node_modules/pkg.js",
        ):
            self.assertNotIn(blocked, listed_items)

        self.assertIn("Access denied", workspace.read_workspace_file(".env"))
        self.assertIn("Access denied", workspace.read_workspace_file(".env.personal"))
        self.assertIn("Access denied", workspace.read_workspace_file("private.pem"))
        self.assertIn("Access denied", workspace.read_workspace_file("approvals.json"))
        self.assertIn("Access denied", workspace.read_workspace_file(".git/config"))
        self.assertIn("LLM_API_KEY=your-key", workspace.read_workspace_file(".env.example"))

        search_res = workspace.search_workspace("sk-secret")
        self.assertIn("No matches found", search_res)

    def test_symlink_escape_is_blocked_if_supported(self):
        link_path = self.ws_dir / "escape_link.txt"
        try:
            link_path.symlink_to(self.outside_dir / "secret.txt")
        except OSError:
            self.skipTest("Symlink creation requires elevated privileges on this Windows host")
        res = workspace.read_workspace_file("escape_link.txt")
        self.assertTrue(res.startswith("Error: Access denied"), msg=res)
        self.assertIn("No matches found", workspace.search_workspace("TOP_SECRET_OUTSIDE"))

    def test_rejects_binary_and_oversized_files(self):
        (self.ws_dir / "blob.bin").write_bytes(b"PNG\x00\x01\x02\x03")
        (self.ws_dir / "huge.txt").write_bytes(b"a" * (600 * 1024))
        self.assertIn("Binary files cannot be read", workspace.read_workspace_file("blob.bin"))
        self.assertIn("too large", workspace.read_workspace_file("huge.txt"))

    def test_orchestrator_runs_workspace_tools_as_read_only_without_approval(self):
        mem = Memory(self.root / "mem_realm")
        notes_sub = mem.dir / "notes"
        notes_sub.mkdir(parents=True, exist_ok=True)
        (notes_sub / "plan.md").write_text("Buy groceries on Friday\n", encoding="utf-8")

        workspace.set_workspace_roots(None)
        ledger = FileLedger(self.root / "ledger.json")
        approvals = FileApprovalStore(self.root / "approvals.json", ledger=ledger)
        task = ledger.create_task("Search notes", realm="personal")
        llm = FakeLLM([
            json.dumps({"action": "tool", "tool": "search_workspace", "args": {"query": "groceries"}}),
            json.dumps({"action": "final", "answer": "You have groceries on Friday."}),
        ])
        orch = Orchestrator(llm=llm, memory=mem, approval_store=approvals, ledger=ledger)
        reply = orch.execute_turn([{"role": "user", "content": "Check my notes"}], task_id=task.id, stop_on_approval=True)
        self.assertEqual(reply, "You have groceries on Friday.")
        self.assertEqual(approvals.list(status="pending"), [])

    def test_realm_config_keys_clear_workspace_and_notes_settings(self):
        self.assertIn("PAIMON_WORKSPACE_PATHS", REALM_CONFIG_KEYS)
        self.assertIn("PAIMON_NOTES_DIR", REALM_CONFIG_KEYS)
        with patch.dict(os.environ, {"PAIMON_WORKSPACE_PATHS": "C:\\Secret", "PAIMON_NOTES_DIR": "C:\\Notes"}):
            cleaned = clear_realm_settings(dict(os.environ))
            self.assertNotIn("PAIMON_WORKSPACE_PATHS", cleaned)
            self.assertNotIn("PAIMON_NOTES_DIR", cleaned)


if __name__ == "__main__":
    unittest.main()
