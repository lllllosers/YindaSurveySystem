from sqlalchemy import select, tuple_

from app.models.central_record import CentralEngineeringAsset, CentralSurveyRecord


def candidates(project_uid, scopes, form_codes):
    """Use actual record ownership and frozen scope identity for asset eligibility."""
    locations = [
        (item["management_scope_uid"], item["organization_unit_uid"], item["canal_uid"])
        for item in scopes
    ]
    recorded_assets = select(CentralSurveyRecord.engineering_asset_uid).where(
        CentralSurveyRecord.project_uid == project_uid,
        tuple_(
            CentralSurveyRecord.source_management_scope_uid,
            CentralSurveyRecord.organization_unit_uid,
            CentralSurveyRecord.canal_unit_uid,
        ).in_(locations),
        CentralSurveyRecord.form_code.in_(form_codes),
    )
    return select(CentralEngineeringAsset).where(
        CentralEngineeringAsset.project_uid == project_uid,
        CentralEngineeringAsset.engineering_asset_uid.in_(recorded_assets),
        tuple_(CentralEngineeringAsset.organization_unit_uid, CentralEngineeringAsset.canal_unit_uid)
        .in_([(org, canal) for _, org, canal in locations]),
    )


def brief(asset: CentralEngineeringAsset) -> dict:
    return {
        "engineering_asset_uid": asset.engineering_asset_uid, "asset_name": asset.asset_name,
        "asset_type": asset.asset_type, "business_code": asset.business_code,
        "organization_unit_uid": asset.organization_unit_uid, "canal_unit_uid": asset.canal_unit_uid,
    }
