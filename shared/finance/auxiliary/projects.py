"""项目档案（财务第⑥期，2026-12-10 用户定）.

- 字段：编码（空着自动编号 000001 起）、名称、备注、停用。不分类（项目少，用不上）。
- 有“财务”可操作即可维护；停用的项目不能再记账，已记的不变。
- 进过凭证分录或总账的项目不能删，只能停用。
"""

from __future__ import annotations

from typing import Any

from shared.finance.db import fetchall, fetchone
from shared.finance.errors import FinanceError, FinanceNotFoundError, FinanceValidationError
from shared.finance.models import FinanceActor, expected_revision, optional_text

MAX_PROJECTS = 2000
_FIELDS = {"id", "code", "name", "note", "is_active", "expected_revision"}
_COLUMNS = "id, code, name, note, is_active, revision"


def project_view(row: dict[str, Any]) -> dict[str, Any]:
    view = {"id": int(row["id"]), "code": row["code"], "name": row["name"], "note": row["note"],
            "is_active": bool(row["is_active"]), "revision": int(row["revision"])}
    if "used" in row:
        view["used"] = bool(row["used"])
    return view


class ProjectsMixin:
    def list_projects(self, *, include_inactive: bool = True) -> list[dict[str, Any]]:
        def work(cursor: Any) -> list[dict[str, Any]]:
            cursor.execute(
                f"SELECT {_COLUMNS}, (EXISTS(SELECT 1 FROM finance_voucher_lines l WHERE l.project_id=p.id)"
                " OR EXISTS(SELECT 1 FROM finance_gl_entries g WHERE g.project_id=p.id)) AS used"
                " FROM finance_projects p" + ("" if include_inactive else " WHERE p.is_active=1") + " ORDER BY p.code"
            )
            return [project_view(row) for row in fetchall(cursor)]

        return self._read(work)

    def save_project(self, payload: dict[str, Any], *, request_id: Any, actor: FinanceActor) -> dict[str, Any]:
        if not isinstance(payload, dict) or set(payload) - _FIELDS:
            raise FinanceValidationError("项目内容无效。")
        project_id = payload.get("id")
        if project_id is not None and (isinstance(project_id, bool) or not isinstance(project_id, int) or project_id <= 0):
            raise FinanceValidationError("项目编号无效。")
        revision = expected_revision(payload.get("expected_revision")) if project_id else None
        code = optional_text(payload.get("code"), "项目编码", 16) or ""
        if code and not code.isalnum():
            raise FinanceValidationError("项目编码只能用字母和数字。")
        name = optional_text(payload.get("name"), "项目名称", 64) or ""
        if not name:
            raise FinanceValidationError("请填写项目名称。")
        note = optional_text(payload.get("note"), "备注", 255) or ""
        is_active = payload.get("is_active", True)
        if not isinstance(is_active, bool):
            raise FinanceValidationError("启用状态无效。")

        def work(cursor: Any) -> dict[str, Any]:
            nonlocal code
            if project_id is not None:
                cursor.execute(f"SELECT {_COLUMNS} FROM finance_projects WHERE id=%s FOR UPDATE", (project_id,))
                current = fetchone(cursor)
                if current is None:
                    raise FinanceNotFoundError("项目不存在。", code="PROJECT_NOT_FOUND")
                if int(current["revision"]) != revision:
                    raise FinanceError("FINANCE_REVISION_CONFLICT", "项目已被他人修改，请刷新后重试。")
                code = code or current["code"]
            else:
                cursor.execute("SELECT COUNT(*) AS n FROM finance_projects")
                if int(fetchone(cursor)["n"]) >= MAX_PROJECTS:
                    raise FinanceError("PROJECT_LIMIT", f"项目最多 {MAX_PROJECTS} 个。")
                if not code:
                    code = self._next_project_code(cursor)
            cursor.execute("SELECT code, name FROM finance_projects WHERE (code=%s OR name=%s) AND id<>%s",
                           (code, name, project_id or 0))
            for row in fetchall(cursor):
                raise FinanceValidationError(f"项目编码 {code} 已被使用。" if row["code"] == code else "已有同名项目。",
                                             code="PROJECT_TAKEN")
            if project_id is None:
                cursor.execute("INSERT INTO finance_projects (code, name, note, is_active, created_by, updated_by)"
                               " VALUES (%s, %s, %s, %s, %s, %s)", (code, name, note, int(is_active), actor.label, actor.label))
                new_id = int(cursor.lastrowid)
            else:
                cursor.execute("UPDATE finance_projects SET code=%s, name=%s, note=%s, is_active=%s, updated_by=%s,"
                               " revision=revision+1 WHERE id=%s", (code, name, note, int(is_active), actor.label, project_id))
                new_id = project_id
            cursor.execute(f"SELECT {_COLUMNS} FROM finance_projects WHERE id=%s", (new_id,))
            return project_view(fetchone(cursor))

        return self._write(request_id=request_id, action="project.save", target_type="project", target_id=project_id or "new",
                           payload=payload, actor=actor, work=work)

    @staticmethod
    def _next_project_code(cursor: Any) -> str:
        # 只看 6 位纯数字编码；手工填的其他编码不影响自动编号。
        cursor.execute("SELECT code FROM finance_projects WHERE code REGEXP '^[0-9]{6}$' ORDER BY code DESC LIMIT 1 FOR UPDATE")
        row = fetchone(cursor)
        number = int(row["code"]) + 1 if row else 1
        if number > 999999:
            raise FinanceError("PROJECT_CODE_FULL", "自动编号已用完，请手工填写项目编码。")
        return f"{number:06d}"

    def delete_project(self, project_id: int, payload: dict[str, Any], *, request_id: Any, actor: FinanceActor) -> dict[str, Any]:
        project_id = int(project_id)
        revision = expected_revision((payload or {}).get("expected_revision"))

        def work(cursor: Any) -> dict[str, Any]:
            cursor.execute("SELECT revision FROM finance_projects WHERE id=%s FOR UPDATE", (project_id,))
            row = fetchone(cursor)
            if row is None:
                raise FinanceNotFoundError("项目不存在。", code="PROJECT_NOT_FOUND")
            if int(row["revision"]) != revision:
                raise FinanceError("FINANCE_REVISION_CONFLICT", "项目已被他人修改，请刷新后重试。")
            cursor.execute("SELECT EXISTS(SELECT 1 FROM finance_voucher_lines WHERE project_id=%s)"
                           " OR EXISTS(SELECT 1 FROM finance_gl_entries WHERE project_id=%s) AS used", (project_id, project_id))
            if fetchone(cursor)["used"]:
                raise FinanceError("PROJECT_USED", "这个项目已经记过账，不能删除，不用时可以停用。")
            cursor.execute("DELETE FROM finance_projects WHERE id=%s", (project_id,))
            return {"id": project_id, "deleted": True}

        return self._write(request_id=request_id, action="project.delete", target_type="project", target_id=project_id,
                           payload={"expected_revision": revision}, actor=actor, work=work)
