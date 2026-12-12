from contextlib import contextmanager
from hashlib import sha256
from zipfile import ZipFile

from sqlalchemy import select

from app.models.central_record import CentralEngineeringAsset, CentralInspectionResult, CentralSurveyMedia, CentralSurveyRecord
from app.models.delivery import FormalVersion
from app.models.online_entry import OnlineSurveyEntry
from app.models.result_submission import ResultSubmission
from app.services import result_submission_service


def snapshot(db, record):
    uid = record.survey_record_uid
    asset = db.scalar(select(CentralEngineeringAsset).where(CentralEngineeringAsset.engineering_asset_uid == record.engineering_asset_uid))
    entry = db.scalar(select(OnlineSurveyEntry).where(OnlineSurveyEntry.entry_uid == record.current_submission_uid))
    return {
        "record": record.payload_json, "asset": asset.payload_json, "status": record.record_status,
        "revision_no": record.revision_no,
        "source_submission_uid": record.current_submission_uid,
        "review_history": [{key: value for key, value in cycle.items() if key != "snapshot"}
                           for cycle in (entry.review_cycles_json or [])] if entry else [],
        "evaluations": [item.payload_json for item in db.scalars(select(CentralInspectionResult)
                        .where(CentralInspectionResult.survey_record_uid == uid).order_by(CentralInspectionResult.item_code))],
        "media": [{**item.payload_json, "media_uid": item.media_uid, "package_path": item.package_path,
                   "current_submission_uid": item.current_submission_uid,
                   "file_sha256": item.file_sha256, "file_size": item.file_size}
                  for item in db.scalars(select(CentralSurveyMedia).where(CentralSurveyMedia.survey_record_uid == uid))],
    }


def preserve(db, record):
    data = snapshot(db, record)
    if db.scalar(select(FormalVersion.id).where(FormalVersion.record_uid == record.survey_record_uid,
                                                FormalVersion.content_sha256 == record.content_sha256)) is None:
        db.add(FormalVersion(record_uid=record.survey_record_uid, content_sha256=record.content_sha256, snapshot_json=data))
    return data


@contextmanager
def open_media(db, item):
    pointer = item["package_path"]
    if pointer.startswith("online:"):
        from app.services.online_entry_service import online_media_path

        path = online_media_path({"storage_relative_path": pointer.removeprefix("online:")})
        with path.open("rb") as source:
            yield source
    else:
        submission = db.scalar(select(ResultSubmission).where(ResultSubmission.submission_uid == item["current_submission_uid"]))
        if submission is None:
            raise FileNotFoundError("成果包归档缺失。")
        with ZipFile(result_submission_service.submission_file_path(submission)) as archive:
            with archive.open(pointer) as source:
                yield source


def verify_media(db, item):
    digest = sha256()
    size = 0
    with open_media(db, item) as source:
        while chunk := source.read(1024**2):
            digest.update(chunk)
            size += len(chunk)
    return size == item["file_size"] and digest.hexdigest() == item["file_sha256"]


def locked_record(db, uid):
    return db.scalar(select(CentralSurveyRecord).where(CentralSurveyRecord.survey_record_uid == uid).with_for_update())
