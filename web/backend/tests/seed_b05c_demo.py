"""Prepare the three B05-C walkthroughs in the existing local demonstration database."""

import json
import os

from fastapi.testclient import TestClient

from app.core.config import settings
from app.main import app
from app.services.master_data_service import get_snapshot
from tests.b05c_sources import build_sources


def main():
    if (settings.db_name != "yinda_b05a_demo" or settings.db_host != "127.0.0.1"
            or settings.app_env != "development" or settings.data_root is None):
        raise SystemExit("仅可在现有本机模拟库运行。")
    source_root = settings.data_root.parent / "b05c-sources"
    output = source_root / "v1.2.2"
    metadata = output / "source.json"
    master = get_snapshot()
    if metadata.is_file():
        return print(metadata.read_text(encoding="utf-8"))
    source, media, ids, _ = build_sources(output, master)
    password = os.environ["YINDA_B05A_DEMO_PASSWORD"]
    clients = {}
    headers = {}
    for actor in ("admin", "center", "lead", "dept", "surveyor"):
        client = TestClient(app)
        result = client.post("/api/v1/auth/login", json={"username": f"b05a_{actor}", "password": password})
        result.raise_for_status()
        clients[actor] = client
        headers[actor] = {"X-CSRF-Token": result.json()["csrf_token"]}

    def call(actor, method, url, **options):
        result = clients[actor].request(method, "/api/v1" + url, headers=headers[actor], **options)
        if result.is_error:
            raise RuntimeError(f"{method} {url}: {result.status_code} {result.text}")
        return result.json()

    def grant(project, target, role, unit=None):
        return call("admin", "POST", "/business/grants", json={
            "username": f"b05a_{target}", "role": role, "project_uid": project, "unit_uid": unit,
        })

    # An already-confirmed intake demonstrates stable identity and actual attachments.
    run = call("admin", "POST", "/handover/preflight", files={
        "database": (source.name, source.read_bytes()), "attachments": (media.name, media.read_bytes()),
    }, data={"unit_uid": ids["office_uid"]})
    route = f"/handover/{run['uid']}"
    call("admin", "POST", route + "/confirm")
    for item in call("admin", "GET", route)["items"]:
        if item["stage"] == "reported":
            applied = call("admin", "POST", route + "/resolve", json={
                "action": "formal", "record_ids": [item["id"]], "notes": "模拟资料已核对，保留原评估和影像",
            })
            if not applied[0]["ok"]:
                raise RuntimeError(applied[0]["detail"])
    call("admin", "POST", route + "/enable-project", json={
        "project_uid": ids["project_uid"], "team_name": "历史调查接续专班",
    })
    grant(ids["project_uid"], "lead", "team_lead")
    grant(ids["project_uid"], "dept", "department_head", ids["department_uid"])
    grant(ids["project_uid"], "surveyor", "surveyor", ids["office_uid"])
    items = call("admin", "GET", route)["items"]
    draft = next(item for item in items if item["stage"] == "draft")
    applied = call("admin", "POST", route + "/resolve", json={
        "action": "draft", "record_ids": [draft["id"]], "assignee": "b05a_surveyor", "notes": "模拟在办调查延续原任务",
    })
    if not applied[0]["ok"]:
        raise RuntimeError(applied[0]["detail"])

    existing_demo = source_root / "source.json"
    if existing_demo.is_file():
        previous = json.loads(existing_demo.read_text(encoding="utf-8"))
        for key in ("revision_uid", "revision_task_uid", "closure_project_uid"):
            if key in previous:
                ids[key] = previous[key]
        ids["run_uid"] = run["uid"]
        metadata.write_text(json.dumps(ids, ensure_ascii=False, indent=2), encoding="utf-8")
        print(metadata.read_text(encoding="utf-8"))
        return

    formal = call("admin", "GET", "/central-records", params={"search": "已入库的模拟渠段", "limit": 1})
    if formal["items"]:
        revision = call("surveyor", "POST", f"/delivery/records/{formal['items'][0]['survey_record_uid']}/revise",
                        json={"reason": "模拟修订场景：补充现场调查结论"})
        ids["revision_uid"] = revision["entry_uid"]
        ids["revision_task_uid"] = revision["task_uid"]

    project = call("center", "POST", "/projects", json={"name": "B05-C · 结项演示", "create_default_batch": True})
    pid = project["project_uid"]
    call("center", "PUT", f"/business/projects/{pid}/team", json={"name": "结项演示专班"})
    grant(pid, "lead", "team_lead")
    grant(pid, "dept", "department_head", ids["department_uid"])
    batch = call("center", "GET", f"/projects/{pid}/batches")[0]
    department = next(item for item in master.departments if item.stable_uid == ids["department_uid"])
    task = call("lead", "POST", "/survey-tasks", json={
        "project_uid": pid, "survey_batch_uid": batch["survey_batch_uid"], "task_name": "结项演示 · 已调查无工程",
        "target_unit_type": "department", "target_master_key": department.master_key,
        "selected_management_scope_uids": [ids["scope_uid"]], "form_codes": ["form_2_1"],
    })
    tid = task["task_uid"]
    call("dept", "PUT", f"/delivery/tasks/{tid}/coverage/{ids['scope_uid']}",
         json={"outcome": "no_engineering", "notes": "模拟巡查，所选范围内没有相关工程。"})
    call("dept", "POST", f"/survey-tasks/{tid}/request_close")
    call("lead", "POST", f"/survey-tasks/{tid}/close")
    ids["closure_project_uid"] = pid
    ids["run_uid"] = run["uid"]
    metadata.write_text(json.dumps(ids, ensure_ascii=False, indent=2), encoding="utf-8")
    print(metadata.read_text(encoding="utf-8"))


if __name__ == "__main__":
    main()
