from io import BytesIO
from secrets import token_urlsafe
from zipfile import BadZipFile, ZipFile

from openpyxl import Workbook, load_workbook
from sqlalchemy.exc import IntegrityError

from app.schemas.auth import UserCreate
from app.services import auth_service


HEADERS = ("用户名", "姓名", "性别", "所属部门", "职务", "联系电话")


def template() -> bytes:
    book = Workbook()
    sheet = book.active
    sheet.title = "人员名册"
    sheet.append(HEADERS)
    for key, width in zip("ABCDEF", (23, 18, 12, 28, 24, 22)):
        sheet.column_dimensions[key].width = width
    sheet.column_dimensions["F"].number_format = "@"
    buffer = BytesIO()
    book.save(buffer)
    return buffer.getvalue()


def import_rows(db, data: bytes, confirm: bool) -> list[dict]:
    try:
        with ZipFile(BytesIO(data)) as archive:
            members = archive.infolist()
            if len(members) > 80 or sum(item.file_size for item in members) > 4 * 1024**2:
                raise ValueError("人员名册内容过大。")
        book = load_workbook(BytesIO(data), read_only=True, data_only=False, keep_links=False)
    except (BadZipFile, OSError, KeyError, ValueError) as exc:
        raise ValueError("请使用系统提供的人员名册 Excel 模板。") from exc
    try:
        sheet = book.active
        if sheet is None or (sheet.max_row or 0) > 201 or (sheet.max_column or 0) > len(HEADERS):
            raise ValueError("每批最多导入 200 人，保持模板列不变。")
        rows = iter(sheet.iter_rows(min_row=1, max_col=len(HEADERS)))
        headings = next(rows, ())
        if tuple(cell.value for cell in headings) != HEADERS:
            raise ValueError("请保持人员名册的列名和顺序。")
        return process_rows(db, rows, confirm)
    finally:
        book.close()


def process_rows(db, rows, confirm):
    departments = {}
    for row in auth_service.departments(db):
        departments.setdefault(row["name"], []).append(row["uid"])
    seen, result = set(), []
    for number, cells in enumerate(rows, 2):
        if number > 201:
            raise ValueError("每批最多导入 200 人。")
        values = [str(cell.value).strip() if cell.value is not None else "" for cell in cells]
        if not any(values):
            continue
        username, name, sex, department, title, phone = values
        item = dict(row=number, username=username, display_name=name, department=department)
        try:
            if any(cell.data_type == "f" for cell in cells):
                raise ValueError("请填写文本，名册不接受公式。")
            matches = departments.get(department, [])
            if len(matches) != 1:
                raise ValueError("所属部门缺失、名称不存在或不唯一。")
            genders = {"男": "male", "女": "female", "不填写": "undisclosed", "": None}
            if sex not in genders:
                raise ValueError("性别请填男、女或留空。")
            account = UserCreate(username=username, display_name=name, role="participant", is_active=False,
                                 password=token_urlsafe(24), gender=genders[sex], department_uid=matches[0],
                                 job_title=title or None, phone=phone or None)
            if account.username in seen or auth_service.get_user_by_username(db, account.username):
                item.update(status="duplicate", reason="用户名已存在或在表内重复。")
            elif confirm:
                try:
                    with db.begin_nested():
                        auth_service.create_user(db, account, commit=False)
                    item["status"] = "created"
                except (IntegrityError, auth_service.DuplicateUsernameError):
                    item.update(status="duplicate", reason="用户名已存在。")
            else:
                item["status"] = "ready"
            seen.add(account.username)
        except ValueError:
            item.update(status="failed", reason="资料无效，请检查姓名、用户名、性别及所属部门。")
        result.append(item)
    if confirm:
        db.commit()
    return result
