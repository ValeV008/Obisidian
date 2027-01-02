from pathlib import Path

from knowledge_engine.models import Mode
from knowledge_engine.store import Store
from knowledge_engine.vault import Note, Vault


def test_preserves_manual_note_and_user_edits(tmp_path: Path):
    store = Store(tmp_path / "engine.db", Mode.PRODUCTION)
    try:
        root = tmp_path / "vault"
        (root / "Indexes").mkdir(parents=True)
        index = root / "Indexes/Knowledge.md"
        manual = "# My manually authored note\n"
        index.write_text(manual)
        vault = Vault(root, store)
        count, conflicts = vault.sync()
        assert count == 1
        assert "Preserved" in conflicts[0]
        assert "ConflictPreviews/" in conflicts[0]
        assert list((root / "ConflictPreviews").glob("*-preview.md"))
        assert index.read_text() == manual
        index.rename(root / "preserved.md")
        assert vault.sync() == (1, [])
        edited = index.read_text() + "\nManual edits\n"
        index.write_text(edited)
        assert vault.sync()[1]
        assert index.read_text() == edited
    finally:
        store.close()


def test_cannot_write_through_vault_symlinks(tmp_path: Path):
    store = Store(tmp_path / "engine.db", Mode.DEMO)
    try:
        vault = Vault(tmp_path / "vault", store)
        vault.initialize()
        outside = tmp_path / "outside"
        outside.mkdir()
        (vault.root / "Indexes").symlink_to(outside, target_is_directory=True)
        assert "Unsafe vault directory" in vault.sync()[1][0]
        assert list(outside.iterdir()) == []
        (vault.root / "Indexes").unlink()
        (vault.root / "Indexes").mkdir()
        manual = outside / "manual.md"
        manual.write_text("external")
        (vault.root / "Indexes/Knowledge.md").symlink_to(manual)
        assert "Unsafe vault target" in vault.sync()[1][0]
        assert manual.read_text() == "external"
    finally:
        store.close()


def test_valid_generated_note_replaces_atomically_and_escapes_text(tmp_path: Path):
    store = Store(tmp_path / "engine.db", Mode.PRODUCTION)
    try:
        vault = Vault(tmp_path / "vault", store)
        vault.initialize()
        assert vault._write(Note("Topics/example", "![[remote]] <img>", "Prior", "topic"))
        path = vault.root / "Topics/example.md"
        assert "# &#33;&#91;&#91;remote&#93;&#93; &lt;img&gt;" in path.read_text()
        assert vault._write(Note("Topics/example", "New title", "Replacement", "topic"))
        assert "Replacement" in path.read_text()
        assert not vault._write(Note("Topics/example", "New title", "Replacement", "topic"))
    finally:
        store.close()


def test_graph_names_avoid_case_insensitive_collisions_and_stay_stable(tmp_path, monkeypatch):
    store = Store(tmp_path / "engine.db", Mode.PRODUCTION)
    try:
        vault = Vault(tmp_path / "vault", store)
        notes = [Note("Topics/one", "Sleep", "First", "topics")]
        monkeypatch.setattr("knowledge_engine.vault.render", lambda _: notes)
        directory = vault.root / "Topics"
        directory.mkdir(parents=True)
        manual = directory / "SLEEP.md"
        manual.write_text("Manual note")
        assert vault.sync() == (1, [])
        first = directory / "Sleep - 2.md"
        assert first.exists()

        notes[:] = [
            Note("Topics/new", "Sleep", "Second", "topics"),
            Note("Topics/one", "Updated sleep title", "First", "topics"),
        ]
        assert vault.sync() == (2, [])
        assert manual.read_text() == "Manual note"
        assert "Updated sleep title" in first.read_text()
        assert (directory / "Sleep - 3.md").exists()
        assert vault.sync() == (0, [])
    finally:
        store.close()
