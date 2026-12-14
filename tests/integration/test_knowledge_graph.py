from __future__ import annotations

from pathlib import Path

import psycopg
import pytest
from fastapi.testclient import TestClient

from app.auth import require_user
from app.db import get_conn
from app.errors import ConflictError, NotFoundError, PermissionDenied, ValidationError
from app.main import app
from app.services import group_service, knowledge_graph_service


def _student(base, name):
    return {"id": base["users"][name], "system_role": "student"}


def _point(conn, course_id, name):
    return conn.execute(
        "INSERT INTO app.knowledge_points (course_id, name) VALUES (%s, %s) RETURNING id",
        (course_id, name),
    ).fetchone()["id"]


def test_graph_uses_course_knowledge_points_and_shortest_paths(conn, base):
    alice = _student(base, "alice")
    course = base["courses"]["DB"]
    start = base["knowledge_point"]
    middle = _point(conn, course, "MVCC")
    end = _point(conn, course, "快照")
    same_name = _point(conn, base["courses"]["OS"], "MVCC")
    conn.execute(
        "INSERT INTO app.tags (owner_id, name) VALUES (%s, '仅用于整理的标签')", (alice["id"],)
    )
    knowledge_graph_service.add_edge(conn, alice, course, start, middle)
    knowledge_graph_service.add_edge(conn, alice, course, middle, end)
    direct = knowledge_graph_service.add_edge(conn, alice, course, start, end)
    data = knowledge_graph_service.graph(conn, alice, course, end)

    assert {p["id"] for p in data["points"]} == {start, middle, end}
    assert len(data["edges"]) == 3
    assert {node["name"]: node["level"] for node in data["graph_layout"]["nodes"]} == {
        "事务": 0, "MVCC": 1, "快照": 2,
    }
    assert {p["id"]: p["depth"] for p in data["selected"]["prerequisites"]} == {
        start: 1, middle: 1,
    }
    knowledge_graph_service.delete_edge(conn, alice, course, direct)
    assert {p["id"]: p["depth"] for p in knowledge_graph_service.graph(
        conn, alice, course, end
    )["selected"]["prerequisites"]} == {start: 2, middle: 1}
    assert knowledge_graph_service.graph(conn, alice, course, start)["selected"][
        "conversations"
    ][0]["id"] == base["conversations"]["db-1"]
    with pytest.raises(NotFoundError):
        knowledge_graph_service.graph(conn, alice, course, same_name)


def test_database_rejects_cycles_and_cross_course_edges(conn, base):
    alice = _student(base, "alice")
    course = base["courses"]["DB"]
    first = base["knowledge_point"]
    second = _point(conn, course, "B")
    other = _point(conn, base["courses"]["OS"], "B")
    edge_id = knowledge_graph_service.add_edge(conn, alice, course, first, second)

    for from_id, to_id in [(first, first), (second, first), (first, other)]:
        with pytest.raises(ValidationError):
            knowledge_graph_service.add_edge(conn, alice, course, from_id, to_id)
    with pytest.raises(ConflictError):
        knowledge_graph_service.add_edge(conn, alice, course, first, second)
    with pytest.raises(psycopg.errors.CheckViolation):
        conn.execute(
            """
            INSERT INTO app.knowledge_point_edges (course_id, from_point_id, to_point_id)
            VALUES (%s, %s, %s)
            """,
            (course, second, first),
        )
    conn.execute("DELETE FROM app.knowledge_points WHERE id = %s", (second,))
    assert conn.execute(
        "SELECT id FROM app.knowledge_point_edges WHERE id = %s", (edge_id,),
    ).fetchone() is None


def test_graph_and_text2sql_use_course_visibility(conn, base, t2s_conn):
    alice, bob = _student(base, "alice"), _student(base, "bob")
    course = base["courses"]["DB"]
    point = _point(conn, course, "隔离级别")
    edge = knowledge_graph_service.add_edge(conn, alice, course, base["knowledge_point"], point)
    conn.execute(
        "DELETE FROM app.course_members WHERE course_id = %s AND user_id = %s",
        (course, bob["id"]),
    )
    query = "SELECT point_name, prerequisite_point, depth FROM t2s.v_my_knowledge_point_prerequisites"
    t2s_conn.execute("SELECT set_config('app.user_id', %s, true)", (str(bob["id"]),))
    assert t2s_conn.execute(query).fetchall() == []
    t2s_conn.rollback()
    with pytest.raises(NotFoundError):
        knowledge_graph_service.graph(conn, bob, course, None)

    group = group_service.create_group(conn, alice, "数据库学习小组")
    group_service.add_member(conn, alice, group, "bob")
    group_service.share_course(conn, alice, group, course)
    assert [row["id"] for row in knowledge_graph_service.graph(
        conn, bob, course, None
    )["edges"]] == [edge]
    with pytest.raises(PermissionDenied):
        knowledge_graph_service.add_edge(conn, bob, course, point, base["knowledge_point"])
    with pytest.raises(PermissionDenied):
        knowledge_graph_service.delete_edge(conn, bob, course, edge)
    t2s_conn.execute("SELECT set_config('app.user_id', %s, true)", (str(bob["id"]),))
    assert t2s_conn.execute(query).fetchall() == [{
        "point_name": "隔离级别", "prerequisite_point": "事务", "depth": 1,
    }]
    t2s_conn.rollback()


def test_graph_page_and_legacy_link(conn, base):
    alice = _student(base, "alice")
    course = base["courses"]["DB"]
    point = _point(conn, course, "独立知识点")
    knowledge_graph_service.add_edge(conn, alice, course, base["knowledge_point"], point)
    app.dependency_overrides[get_conn] = lambda: conn
    app.dependency_overrides[require_user] = lambda: alice
    try:
        client = TestClient(app)
        legacy = client.get("/tags/graph", follow_redirects=False)
        response = client.get(f"/knowledge-graph?course_id={course}&point_id={point}")
    finally:
        app.dependency_overrides.clear()
    assert legacy.headers["location"] == "/knowledge-graph"
    assert response.status_code == 200
    assert "独立知识点" in response.text
    assert "全部先修（递归）" in response.text


def test_migration_maps_legacy_edges_to_existing_points(conn, base):
    course = base["courses"]["DB"]
    alice = base["users"]["alice"]
    tag = conn.execute(
        "INSERT INTO app.tags (owner_id, name) VALUES (%s, '索引') RETURNING id",
        (alice,),
    ).fetchone()["id"]
    conn.execute(
        """
        INSERT INTO app.conversation_tags (conversation_id, tag_id, created_by)
        VALUES (%s, %s, %s)
        """,
        (base["conversations"]["db-1"], tag, alice),
    )
    conn.execute(
        "INSERT INTO app.tag_edges (from_tag_id, to_tag_id) VALUES (%s, %s)",
        (base["tag"], tag),
    )
    point = _point(conn, course, "索引")
    _point(conn, base["courses"]["OS"], "索引")
    conn.execute(
        """
        INSERT INTO app.conversation_knowledge_points (conversation_id, knowledge_point_id)
        VALUES (%s, %s)
        """,
        (base["conversations"]["db-1"], point),
    )
    conn.execute(
        "UPDATE app.conversations SET course_id = NULL WHERE id = %s",
        (base["conversations"]["db-1"],),
    )
    migration = Path(__file__).resolve().parents[2] / "sql/migrations/020_add_knowledge_point_edges.sql"
    for _ in range(2):
        conn.execute(migration.read_text(encoding="utf-8"))
    assert conn.execute(
        "SELECT course_id, from_point_id, to_point_id FROM app.knowledge_point_edges",
    ).fetchall() == [{
        "course_id": course, "from_point_id": base["knowledge_point"], "to_point_id": point,
    }]
