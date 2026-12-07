"""Check failure and concurrency across the maintenance record writer."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import os
from pathlib import Path
import sys
from threading import Barrier
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from deployment import config


def test_new_write_and_replacement(tmp_path):
    path = tmp_path / "config" / "record"
    config.atomic_write(path, "初始")
    assert path.read_bytes() == "初始".encode()
    config.atomic_write(path, b"updated")
    assert path.read_bytes() == b"updated"
    assert list(path.parent.iterdir()) == [path]


@pytest.mark.parametrize("durable", [False, True])
def test_no_overwrite_preserves_existing_target(tmp_path, durable):
    path = tmp_path / "record"
    path.write_bytes(b"original")
    with pytest.raises(FileExistsError):
        config.atomic_write(path, b"other", replace_existing=False, durable=durable)
    assert path.read_bytes() == b"original"
    assert list(tmp_path.iterdir()) == [path]


def test_exclusive_temporary_name_collision_retries(tmp_path, monkeypatch):
    collision = tmp_path / ".yinda-used"
    collision.write_bytes(b"other writer")
    names = iter(("used", "unused"))
    monkeypatch.setattr(config, "uuid4", lambda: SimpleNamespace(hex=next(names)))
    path = tmp_path / "record"
    config.atomic_write(path, b"saved")
    assert path.read_bytes() == b"saved"
    assert collision.read_bytes() == b"other writer"
    assert set(tmp_path.iterdir()) == {collision, path}


def test_temporary_name_conflicts_have_a_limit(tmp_path, monkeypatch):
    collision = tmp_path / ".yinda-used"
    collision.write_bytes(b"other writer")
    name = Mock(return_value=SimpleNamespace(hex="used"))
    monkeypatch.setattr(config, "uuid4", name)
    with pytest.raises(FileExistsError):
        config.atomic_write(tmp_path / "record", b"new")
    assert name.call_count == 16
    assert collision.read_bytes() == b"other writer"
    assert list(tmp_path.iterdir()) == [collision]


def test_access_denied_is_not_retried(tmp_path, monkeypatch):
    path = tmp_path / "record"
    path.write_bytes(b"original")
    denied = PermissionError(13, "access denied", str(tmp_path / ".yinda-temp"), 5)
    opener = Mock(side_effect=denied)
    with monkeypatch.context() as patch:
        patch.setattr(os, "open", opener)
        patch.setattr(os, "access", lambda *_: pytest.fail("os.access is not a permission check"))
        with pytest.raises(PermissionError) as error:
            config.atomic_write(path, b"new")
    assert error.value is denied
    opener.assert_called_once()
    assert path.read_bytes() == b"original"
    assert list(tmp_path.iterdir()) == [path]


@pytest.mark.parametrize("stage", ["write", "fsync", "replace"])
def test_failed_save_preserves_target_and_cleans_up(tmp_path, monkeypatch, stage):
    path = tmp_path / "record"
    path.write_bytes(b"original")
    failure = OSError("injected failure")
    fail = Mock(side_effect=failure)
    if stage == "write":
        @contextmanager
        def failing_stream(*args, **kwargs):
            with open(*args, **kwargs):
                yield SimpleNamespace(write=fail)
        monkeypatch.setattr(config, "open", failing_stream, raising=False)
    else:
        monkeypatch.setattr(os, stage, fail)
    with pytest.raises(OSError) as error:
        config.atomic_write(path, b"new")
    assert error.value is failure
    assert path.read_bytes() == b"original"
    assert list(tmp_path.iterdir()) == [path]


def test_cleanup_failure_does_not_mask_primary_error(tmp_path, monkeypatch):
    path = tmp_path / "record"
    path.write_bytes(b"original")
    failure = OSError("replace failed")
    with monkeypatch.context() as patch:
        patch.setattr(os, "replace", Mock(side_effect=failure))
        patch.setattr(Path, "unlink", Mock(side_effect=PermissionError("unlink failed")))
        with pytest.raises(OSError) as error:
            config.atomic_write(path, b"new")
    assert error.value is failure
    assert any("unlink failed" in note for note in failure.__notes__)
    assert path.read_bytes() == b"original"


def test_durable_save_flushes_before_move(tmp_path, monkeypatch):
    path = tmp_path / "record"
    events = []
    sync, move = os.fsync, config.durable_move

    def fsync(fd):
        sync(fd)
        events.append("fsync")

    def durable_move(src, dst, *, replace_existing):
        assert src.parent == dst.parent == tmp_path
        assert src.read_bytes() == b"durable"
        assert replace_existing is True
        events.append("move")
        move(src, dst, replace_existing=replace_existing)

    monkeypatch.setattr(os, "fsync", fsync)
    monkeypatch.setattr(config, "durable_move", durable_move)
    config.atomic_write(path, b"durable", durable=True)
    assert events == ["fsync", "move"]
    assert path.read_bytes() == b"durable"


def test_two_first_writers_can_only_commit_one_file(tmp_path):
    path = tmp_path / "record"
    release = Barrier(2, timeout=5)

    def create(value):
        release.wait()
        try:
            config.atomic_write(path, value, replace_existing=False, durable=True)
        except FileExistsError:
            return None
        return value

    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(create, (b"one", b"two")))
    winner, = (value for value in outcomes if value is not None)
    assert path.read_bytes() == winner
    assert list(tmp_path.iterdir()) == [path]
