"""When the engine's data was last backed up, as the job outside the engine notes it (VOX-PLT-016)."""
from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from app.local import backups

NOW = datetime(2026, 12, 28, 8, 0, tzinfo=UTC)


def note(folder, name, at):
    (folder / name).write_text(f"{at:%Y-%m-%dT%H:%M:%SZ} engine-20261228-034000\n")


def test_an_engine_that_is_told_of_no_backups_says_so():
    assert backups.status("") == backups.BackupStatus("off")


@pytest.mark.parametrize("hours, state", [(1, "ok"), (47, "ok"), (49, "late")])
def test_a_backup_is_late_after_48_hours(tmp_path, hours, state):
    good = NOW - timedelta(hours=hours)
    note(tmp_path, "last-good", good)
    assert backups.status(str(tmp_path), NOW) == backups.BackupStatus(state, good, None)


def test_the_copy_has_a_time_of_its_own(tmp_path):
    note(tmp_path, "last-good", NOW)
    note(tmp_path, "last-copy", NOW - timedelta(days=5))
    assert backups.status(str(tmp_path), NOW) == backups.BackupStatus("ok", NOW, NOW - timedelta(days=5))


@pytest.mark.parametrize("words", [None, "", "yesterday", "2026-12-28T07:00:00 no zone"])
def test_a_missing_or_broken_note_counts_as_no_backup(tmp_path, words):
    if words is not None:
        (tmp_path / "last-good").write_text(words)
    assert backups.status(str(tmp_path), NOW) == backups.BackupStatus("late")
