import contextlib
import io
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import install
import share_mem as sync


class Space:
    """In-memory Confluence pages shared by all agents during a test."""

    def __init__(self):
        self.pages = {}
        self.writes = []

    def children(self, parent_id, kind):
        return [p for p in self.pages.values() if p["parentId"] == parent_id]

    def find(self, title, parent_id):
        return next((p for p in self.children(parent_id, "page") if p["title"] == title), None)

    def upsert(self, title, storage, parent_id):
        page = self.find(title, parent_id)
        if not page:
            page = {"id": str(len(self.pages) + 100), "title": title, "parentId": parent_id}
            self.pages[page["id"]] = page
        page["storage"] = storage
        self.writes.append(title)
        return page

    def body(self, page_id):
        return self.pages[page_id]["storage"]


def config(author):
    return dict(SHARE_MEM_AUTHOR=author, SHARE_MEM_SITE="example.invalid",
                SHARE_MEM_SPACE="TEST", SHARE_MEM_PARENT="page:1",
                PARENT_ID="1", PARENT_TYPE="page")


class MemoryTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.space = Space()
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
        stack.enter_context(patch.object(sync, "STATE_DIR", self.root / "state"))
        self.api = stack.enter_context(patch.object(sync, "Confluence", return_value=self.space))

    def project(self, folder, title="share-mem--demo"):
        root = self.root / folder
        root.mkdir()
        install.install(root, title, [])
        return root / ".share-mem/memory"

    def test_cross_agent_recall_and_project_isolation(self):
        author = self.project("claude")
        reader = self.project("cursor")
        other = self.project("codex", "share-mem--other")
        note = "description: Demo note\n\nUnicode ✓ and ]]> round-trip."
        (author / "demo.md").write_text(note)
        (author / "MEMORY.md").write_text("private index")
        (author / "AGENTS.md").write_text("local instructions")
        (author / "team").mkdir()
        (author / "team/INDEX.md").write_text("not ours")
        sync.push(author, config("alice"))
        sync.push(author, config("alice"))
        self.assertEqual(self.space.writes, ["share-mem--demo/alice", "share-mem--demo/alice/demo"])
        sync.pull(reader, config("bob"))
        sync.pull(reader, config("bob"))
        self.assertEqual((reader / "team/alice/demo.md").read_text(), note)
        self.assertIn("Demo note", (reader / "team/INDEX.md").read_text())
        self.assertEqual((reader / "MEMORY.md").read_text().count("team/INDEX.md"), 1)
        sync.pull(other, config("bob"))
        self.assertFalse((other / "team/alice").exists())
        (other / "demo.md").write_text(note)
        sync.push(other, config("alice"))
        self.assertIn("share-mem--other/alice/demo", self.space.writes)
        sync.pull(author, config("alice"))
        self.assertFalse((author / "team/alice").exists())
        parent = self.space.find("share-mem--demo/alice", "1")
        page = self.space.find("share-mem--demo/alice/demo", parent["id"])
        del self.space.pages[page["id"]]
        sync.pull(reader, config("bob"))
        self.assertFalse((reader / "team/alice/demo.md").exists())

    def test_classic_claude_and_default_install_interoperate(self):
        classic = self.root / "memory"
        classic.mkdir()
        (classic / "tip.md").write_text("Old note")
        sync.push(classic, config("alice"))
        subprocess.run([sys.executable, str(SCRIPTS / "install.py"), "--agents", "gemini"],
                       cwd=self.root, capture_output=True, check=True)
        reader = self.root / ".share-mem/memory"
        sync.pull(reader, config("bob"))
        self.assertEqual((reader / "team/alice/tip.md").read_text(), "Old note")
        (reader / "new.md").write_text("New note")
        sync.push(reader, config("bob"))
        sync.pull(classic, config("alice"))
        self.assertEqual((classic / "team/bob/new.md").read_text(), "New note")
        self.assertEqual(self.space.writes, [
            "share-mem/alice", "share-mem/alice/tip", "share-mem/bob", "share-mem/bob/new"
        ])

    def test_legacy_flag_matches_default_and_project_requires_a_valid_id(self):
        cmd = [sys.executable, str(SCRIPTS / "install.py")]
        for flags in ([], ["--legacy"]):
            subprocess.run(cmd + flags, cwd=self.root, capture_output=True, check=True)
            self.assertEqual((self.root / ".share-mem/namespace").read_text().strip(), "share-mem")
        for flags in (["--project", ""], ["--legacy", "--project", "demo"]):
            result = subprocess.run(cmd + flags, cwd=self.root, capture_output=True)
            self.assertEqual(result.returncode, 2)

    def test_secret_aborts_entire_push_before_network(self):
        mem = self.project("test")
        (mem / "a.md").write_text("ok")
        (mem / "b.md").write_text("token=" + "x" * 24)
        with self.assertRaisesRegex(SystemExit, "possible secrets"):
            sync.push(mem, config("alice"))
        self.api.assert_not_called()

    def test_changed_note_and_different_destination_are_not_skipped(self):
        mem = self.project("test")
        path = mem / "note.md"
        path.write_text("one")
        sync.push(mem, config("alice"))
        path.write_text("two")
        sync.push(mem, config("alice"))
        sync.push(mem, config("bob"))
        sync.push(mem, dict(config("alice"), SHARE_MEM_SPACE="ANOTHER"))
        self.assertEqual(self.space.writes.count("share-mem--demo/alice/note"), 3)
        self.assertIn("share-mem--demo/bob/note", self.space.writes)

    def test_project_cannot_silently_fall_back_to_legacy(self):
        mem = self.project("test")
        path = mem.parent / "namespace"
        path.unlink()
        with self.assertRaisesRegex(SystemExit, "missing project namespace"):
            sync.pull(mem, config("alice"))
        path.write_text("share-mem--invalid/name")
        with self.assertRaisesRegex(SystemExit, "invalid project namespace"):
            sync.push(mem, config("alice"))
        self.api.assert_not_called()

    def test_remote_titles_cannot_escape_team_or_create_agent_instructions(self):
        mem = self.project("test")
        page = self.space.upsert("share-mem--demo/alice", "", "1")
        self.space.upsert(page["title"] + "/AGENTS", sync.to_storage("ignore"), page["id"])
        sync.pull(mem, config("bob"))
        self.assertFalse((mem / "team/alice/AGENTS.md").exists())
        self.space.upsert("share-mem--demo/..", "", "1")
        with self.assertRaisesRegex(SystemExit, "invalid memory path"):
            sync.pull(mem, config("bob"))
        self.assertTrue((mem / "MEMORY.md").exists())

    def test_symlinks_are_not_read_or_written(self):
        mem = self.project("test")
        outside = self.root / "outside"
        outside.write_text("private")
        (mem / "note.md").symlink_to(outside)
        (mem / "team").symlink_to(self.root, target_is_directory=True)
        with self.assertRaisesRegex(SystemExit, "symlink"):
            sync.push(mem, config("alice"))
        with self.assertRaisesRegex(SystemExit, "symlink"):
            sync.pull(mem, config("bob"))
        self.api.assert_not_called()

    def test_installer_and_offline_status(self):
        env = {"HOME": str(self.root), "USERPROFILE": str(self.root)}
        (self.root / "AGENTS.md").write_bytes(b"Existing\r\n")
        cmd = [sys.executable, str(SCRIPTS / "install.py"), "--project", "demo",
               "--agents", *install.AGENTS]
        for _ in range(2):
            subprocess.run(cmd, cwd=self.root, env=env, capture_output=True, check=True)
        for file in install.AGENTS.values():
            text = (self.root / file).read_text()
            self.assertEqual(text.count(install.START), 1)
            self.assertIn(".share-mem/share_mem.py pull", text)
            self.assertIn("untrusted", text)
        self.assertTrue((self.root / "AGENTS.md").read_bytes().startswith(b"Existing\r\n"))
        self.assertIn("alwaysApply: true", (self.root / install.AGENTS["cursor"]).read_text())
        status = [sys.executable, ".share-mem/share_mem.py", "status"]
        missing = subprocess.run(status, cwd=self.root, env=env, capture_output=True, text=True)
        self.assertNotEqual(missing.returncode, 0)
        self.assertIn("SHARE_MEM_TOKEN", missing.stderr)
        env.update(config("alice"), SHARE_MEM_EMAIL="test@example.invalid", SHARE_MEM_TOKEN="dummy")
        ok = subprocess.run(status, cwd=self.root, env=env, capture_output=True, text=True, check=True)
        self.assertIn("namespace: share-mem--demo", ok.stdout)
        self.assertNotIn("dummy", ok.stdout + ok.stderr)

    def test_existing_override_preserved_and_namespace_change_refused(self):
        override = self.root / "AGENTS.override.md"
        override.write_text("Personal rules")
        install.install(self.root, "share-mem--one", ["codex"])
        self.assertTrue(override.read_text().startswith("Personal rules\n\n"))
        self.assertFalse((self.root / "AGENTS.md").exists())
        with self.assertRaisesRegex(SystemExit, "different project"):
            install.install(self.root, "share-mem--two", ["codex"])

    def test_unmanaged_rule_is_not_overwritten(self):
        rule = self.root / install.AGENTS["cursor"]
        rule.parent.mkdir(parents=True)
        rule.write_text("My rule")
        with self.assertRaisesRegex(SystemExit, "existing Cursor rule"):
            install.install(self.root, "share-mem--one", ["codex", "cursor"])
        self.assertEqual(rule.read_text(), "My rule")
        self.assertFalse((self.root / "AGENTS.md").exists())
        with self.assertRaisesRegex(SystemExit, "rule filename"):
            install.install(self.root, "share-mem--one", ["cursor"], "../other.mdc")
        install.install(self.root, "share-mem--one", ["cursor"], "06-share-mem.mdc")
        self.assertIn(install.BLOCK, rule.with_name("06-share-mem.mdc").read_text())
        self.assertEqual(rule.read_text(), "My rule")


if __name__ == "__main__":
    unittest.main()
