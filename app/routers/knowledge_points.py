from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse, RedirectResponse

from ..auth import require_learner, require_user, verify_csrf
from ..db import get_conn
from ..errors import AppError, ValidationError
from ..services import knowledge_graph_service, knowledge_point_service
from ..web import add_flash, form_text, form_text_list, render

router = APIRouter()


def _require_student(user: dict) -> None:
    require_learner(user, "管理员不进入课程内容")


def _to_int(value) -> int | None:
    try:
        return int(value) if value not in (None, "") else None
    except (TypeError, ValueError):
        return None


@router.post("/courses/{course_id}/knowledge-points")
async def create_point(
    course_id: int,
    request: Request,
    user=Depends(require_user),
    conn=Depends(get_conn),
):
    _require_student(user)
    form = await request.form()
    verify_csrf(request, form_text(form, "csrf_token"))
    knowledge_point_service.create_point(
        conn,
        user,
        course_id,
        str(form_text(form, "name") or ""),
        form_text(form, "description"),
    )
    add_flash(request, "知识点已添加", "success")
    return RedirectResponse(f"/courses/{course_id}", status_code=303)


@router.post("/knowledge-points/{point_id}/edit")
async def edit_point(
    point_id: int,
    request: Request,
    user=Depends(require_user),
    conn=Depends(get_conn),
):
    _require_student(user)
    form = await request.form()
    verify_csrf(request, form_text(form, "csrf_token"))
    knowledge_point_service.update_point(
        conn,
        user,
        point_id,
        name=str(form_text(form, "name") or ""),
        description=form_text(form, "description"),
    )
    add_flash(request, "知识点已更新", "success")
    return RedirectResponse(request.headers.get("referer") or "/courses", status_code=303)


@router.post("/knowledge-points/{point_id}/delete")
async def delete_point(
    point_id: int,
    request: Request,
    user=Depends(require_user),
    conn=Depends(get_conn),
):
    _require_student(user)
    form = await request.form()
    verify_csrf(request, form_text(form, "csrf_token"))
    knowledge_point_service.delete_point(conn, user, point_id)
    add_flash(request, "知识点已删除", "success")
    return RedirectResponse(request.headers.get("referer") or "/courses", status_code=303)


@router.post("/conversations/{conversation_id}/knowledge-points")
async def attach_point(
    conversation_id: int,
    request: Request,
    user=Depends(require_user),
    conn=Depends(get_conn),
):
    _require_student(user)
    form = await request.form()
    verify_csrf(request, form_text(form, "csrf_token"))
    knowledge_point_service.attach(
        conn,
        user,
        conversation_id,
        knowledge_point_id=_to_int(form_text(form, "knowledge_point_id")),
        name=form_text(form, "name"),
    )
    add_flash(request, "已关联知识点", "success")
    return RedirectResponse(f"/conversations/{conversation_id}", status_code=303)


@router.post("/conversations/{conversation_id}/knowledge-points/{point_id}/unlink")
async def detach_point(
    conversation_id: int,
    point_id: int,
    request: Request,
    user=Depends(require_user),
    conn=Depends(get_conn),
):
    _require_student(user)
    form = await request.form()
    verify_csrf(request, form_text(form, "csrf_token"))
    knowledge_point_service.detach(conn, user, conversation_id, point_id)
    add_flash(request, "已移除知识点关联", "success")
    return RedirectResponse(f"/conversations/{conversation_id}", status_code=303)


@router.post("/api/conversations/{conversation_id}/knowledge-points/suggest")
async def suggest_points(
    conversation_id: int,
    request: Request,
    user=Depends(require_user),
    conn=Depends(get_conn),
):
    _require_student(user)
    verify_csrf(request, request.headers.get("X-CSRF-Token"))
    result = await knowledge_point_service.suggest(conn, user, conversation_id)
    return JSONResponse(result)


@router.post("/conversations/{conversation_id}/knowledge-points/apply")
async def apply_suggestions(
    conversation_id: int,
    request: Request,
    user=Depends(require_user),
    conn=Depends(get_conn),
):
    _require_student(user)
    form = await request.form()
    verify_csrf(request, form_text(form, "csrf_token"))
    result = knowledge_point_service.apply_suggestions(
        conn, user, conversation_id, form_text_list(form, "names")
    )
    add_flash(
        request,
        f"已新增 {result['created']} 个知识点、关联 {result['linked']} 个",
        "success",
    )
    return RedirectResponse(f"/conversations/{conversation_id}", status_code=303)


@router.get("/knowledge-graph")
def knowledge_graph(
    request: Request,
    course_id: int | None = None,
    point_id: int | None = None,
    user=Depends(require_user),
    conn=Depends(get_conn),
):
    _require_student(user)
    data = knowledge_graph_service.graph(conn, user, course_id, point_id)
    return render(request, "courses/knowledge_graph.html", **data)


@router.post("/knowledge-graph/{course_id}/edges")
async def create_prerequisite(
    course_id: int, request: Request, user=Depends(require_user), conn=Depends(get_conn)
):
    _require_student(user)
    form = await request.form()
    verify_csrf(request, form_text(form, "csrf_token"))
    from_point = _to_int(form_text(form, "from_point_id"))
    to_point = _to_int(form_text(form, "to_point_id"))
    location = f"/knowledge-graph?course_id={course_id}"
    try:
        if not from_point or not to_point:
            raise ValidationError("请选择先修知识点和后继知识点")
        knowledge_graph_service.add_edge(conn, user, course_id, from_point, to_point)
    except AppError as exc:
        add_flash(request, exc.message, "error")
    else:
        add_flash(request, "先修关系已添加", "success")
        location += f"&point_id={to_point}"
    return RedirectResponse(location, status_code=303)


@router.post("/knowledge-graph/{course_id}/edges/{edge_id}/delete")
async def delete_prerequisite(
    course_id: int,
    edge_id: int,
    request: Request,
    user=Depends(require_user),
    conn=Depends(get_conn),
):
    _require_student(user)
    form = await request.form()
    verify_csrf(request, form_text(form, "csrf_token"))
    try:
        knowledge_graph_service.delete_edge(conn, user, course_id, edge_id)
    except AppError as exc:
        add_flash(request, exc.message, "error")
    else:
        add_flash(request, "先修关系已删除", "success")
    return RedirectResponse(f"/knowledge-graph?course_id={course_id}", status_code=303)
