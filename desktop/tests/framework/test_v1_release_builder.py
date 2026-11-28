
from pathlib import Path
import runpy
import subprocess
import zipfile

import pytest


DESKTOP = Path(__file__).resolve().parents[2]


@pytest.fixture
def builder(monkeypatch):
    monkeypatch.syspath_prepend(str(DESKTOP))
    import build_release
    return build_release


def test_version_comes_from_runtime(builder):
    source = runpy.run_path(str(DESKTOP / "src/version.py"))
    info = builder.load_version_info()
    assert info == {
        "version": source["APP_VERSION"], "stage": source["APP_STAGE"],
        "app_name": source["APP_NAME"],
    }


@pytest.mark.parametrize("kind, suffix", [
    ("verification", "_verification"), ("candidate", "_candidate"), ("release", ""),
])
def test_name_exposes_artifact_intent(builder, kind, suffix):
    assert builder.make_release_name("12.4.0", kind) == f"YindaSurveySystem_V12.4.0_Windows_x64{suffix}"


def test_source_identity_and_working_tree_guards(builder, monkeypatch):
    head = "a" * 40
    status = " M .vscode/settings.json"
    filtered_status = ""

    def fake_git(*args):
        if args == ("rev-parse", "--show-toplevel"):
            return str(builder.REPO_ROOT)
        if args == ("rev-parse", "HEAD"):
            return head
        if args == ("rev-parse", "--abbrev-ref", "HEAD"):
            return "refactor/example"
        assert args[1:3] == ("status", "--porcelain=v1")
        return filtered_status if ":(exclude,top).vscode/settings.json" in args else status

    monkeypatch.setattr(builder, "git", fake_git)
    assert builder.check_git_state(head, "verification") == {
        "commit": head, "branch": "refactor/example", "ignored_settings": True,
    }
    with pytest.raises(RuntimeError, match="clean build inputs"):
        builder.check_git_state(head, "candidate")
    filtered_status = "?? desktop/src/unapproved.py"
    with pytest.raises(RuntimeError, match="clean build inputs"):
        builder.check_git_state(head, "verification")
    status = "M  .vscode/settings.json"
    with pytest.raises(RuntimeError, match="clean build inputs"):
        builder.check_git_state(head, "verification")
    with pytest.raises(RuntimeError, match="does not match"):
        builder.check_git_state("b" * 40, "verification")
    with pytest.raises(ValueError, match="complete"):
        builder.check_git_state(head[:7], "verification")


def test_release_requires_authorization(builder):
    info = {"version": "12.4.0", "stage": "正式版"}
    with pytest.raises(RuntimeError, match="authorization"):
        builder.check_build_authorization("release", info, False, None, False)
    with pytest.raises(RuntimeError, match="fresh tests"):
        builder.check_build_authorization("release", info, True, DESKTOP / "README.md", True)


@pytest.mark.parametrize("tag", ["v12.4.0", "desktop-v12.4.0"])
@pytest.mark.parametrize("location", ["local", "remote"])
def test_release_rejects_both_formal_tag_names(builder, monkeypatch, tag, location):
    def fake_git(*args):
        if args[0] == "tag":
            assert args == ("tag", "--list", "v12.4.0", "desktop-v12.4.0")
            return tag if location == "local" else ""
        assert location == "remote"
        assert args[:5] == ("ls-remote", "--exit-code", "--refs", "--tags", "origin")
        assert set(args[5:]) == {"refs/tags/v12.4.0", "refs/tags/desktop-v12.4.0"}
        return f"{'a' * 40}\trefs/tags/{tag}"

    monkeypatch.setattr(builder, "git", fake_git)
    info = {"version": "12.4.0", "stage": "正式版"}
    with pytest.raises(RuntimeError, match=f"exists {('locally' if location == 'local' else 'on origin')}"):
        builder.check_build_authorization("release", info, True, DESKTOP / "README.md", False)


@pytest.mark.parametrize("error", [
    subprocess.CalledProcessError(128, "git"),
    subprocess.CalledProcessError(2, "git", stderr="remote rejected the query"),
    subprocess.TimeoutExpired("git", 30),
])
def test_formal_tag_check_fails_closed_without_remote_confirmation(builder, monkeypatch, error):
    def fake_git(*args):
        if args[0] == "tag":
            return ""
        raise error

    monkeypatch.setattr(builder, "git", fake_git)
    info = {"version": "12.4.0", "stage": "正式版"}
    with pytest.raises(RuntimeError, match="Unable to confirm"):
        builder.check_build_authorization("release", info, True, DESKTOP / "README.md", False)
    for kind in ("verification", "candidate"):
        assert builder.check_build_authorization(kind, info, False, None, False) is None


def test_formal_tag_check_distinguishes_confirmed_absence(builder, monkeypatch):
    def fake_git(*args):
        if args[0] == "tag":
            return ""
        raise subprocess.CalledProcessError(2, "git", output="", stderr="")

    monkeypatch.setattr(builder, "git", fake_git)
    builder.check_formal_release_identity("12.4.0")


def test_zip_and_output_conflict_protect_originals(builder, tmp_path):
    output = builder.create_output(tmp_path / "run")
    tree = output / "payload"
    tree.mkdir()
    (tree / "example.txt").write_text("check", encoding="utf-8")
    zip_path = output / "test.zip"
    checksum = builder.package_zip(tree, zip_path)
    original = zip_path.read_bytes()
    with zipfile.ZipFile(zip_path) as archive:
        assert archive.namelist() == ["example.txt"]
        assert archive.testzip() is None
    assert checksum.read_text(encoding="ascii").split()[0] == builder.calculate_sha256(zip_path)
    with pytest.raises(FileExistsError):
        builder.create_output(output)
    with pytest.raises(FileExistsError):
        builder.package_zip(tree, zip_path)
    assert zip_path.read_bytes() == original


def test_runtime_data_and_unsafe_paths_are_rejected(builder, tmp_path):
    from release_artifacts import check_member

    for name in (
        "../escape", "templates/C:escape", "templates/CON.txt", "_internal/local_data/key",
        "_internal/archive.sqlite3", "_internal/copy.db-wal", "upgrade_backups/keep.txt", "file. ",
    ):
        with pytest.raises(RuntimeError):
            check_member(name)
    (tmp_path / "nested").mkdir()
    (tmp_path / "nested/data.sqlite").write_bytes(b"not program files")
    with pytest.raises(RuntimeError, match="runtime data"):
        builder.scan_tree(tmp_path)
