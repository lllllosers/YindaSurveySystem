
from pathlib import Path
import re
import runpy


PROJECT_ROOT = Path(__file__).resolve().parents[2]


def test_runtime_identity_is_consistent():
    info = runpy.run_path(str(PROJECT_ROOT / "src/version.py"))
    assert info["APP_NAME"] == "引大入秦工程现状调查采集系统"
    assert re.fullmatch(r"(0|[1-9][0-9]*)(\.(0|[1-9][0-9]*)){2}", info["APP_VERSION"])
    assert info["APP_VERSION_LABEL"] == f"V{info['APP_VERSION']}"
    assert info["__version__"] == info["APP_VERSION"]
    assert info["APP_STAGE"].strip()


def test_readme_links_to_recorded_published_release():
    readme = (PROJECT_ROOT / "README.md").read_text(encoding="utf-8")
    changelog = (PROJECT_ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    pattern = r"https://github\.com/lllllosers/YindaSurveySystem/releases/tag/v[0-9]+\.[0-9]+\.[0-9]+"
    assert set(re.findall(pattern, readme)) & set(re.findall(pattern, changelog))


def test_runtime_source_has_no_stale_development_placeholder():
    main = (PROJECT_ROOT / "src/main.py").read_text(encoding="utf-8")
    restore = (PROJECT_ROOT / "src/restore_database.py").read_text(encoding="utf-8")
    result_page = (PROJECT_ROOT / "src/pages/result_receive_page.py").read_text(encoding="utf-8")
    assert "该模块将在后续开发步骤中逐步实现" not in main
    assert "引大灌区调查数据采集系统" not in restore
    assert "任务下发时" not in result_page
