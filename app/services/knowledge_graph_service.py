from __future__ import annotations

from collections import defaultdict

from psycopg import errors

from ..errors import ConflictError, NotFoundError, ValidationError
from ..permissions import require_course_role

NODE_WIDTH = 148
NODE_HEIGHT = 42
X_GAP = 200
Y_GAP = 76
MARGIN = 28
MIN_WIDTH = 360
MIN_HEIGHT = 180


def _layout(nodes: list[dict], edges: list[dict], selected_id: int | None) -> dict:
    by_level: dict[int, list[dict]] = defaultdict(list)
    for node in nodes:
        by_level[node["level"]].append(node)

    min_level = min(by_level)
    positions: dict[int, tuple[int, int]] = {}
    max_rows = 1
    for level in sorted(by_level):
        column = sorted(by_level[level], key=lambda row: row["name"])
        max_rows = max(max_rows, len(column))
        for index, node in enumerate(column):
            positions[node["id"]] = (
                MARGIN + (level - min_level) * X_GAP,
                MARGIN + index * Y_GAP,
            )

    width = max(
        MIN_WIDTH,
        MARGIN * 2 + (max(by_level) - min_level + 1) * X_GAP - (X_GAP - NODE_WIDTH),
    )
    height = max(MIN_HEIGHT, MARGIN * 2 + max_rows * Y_GAP - (Y_GAP - NODE_HEIGHT))

    laid_nodes = []
    for node in nodes:
        x, y = positions[node["id"]]
        laid_nodes.append(
            {
                **node,
                "x": x,
                "y": y,
                "width": NODE_WIDTH,
                "height": NODE_HEIGHT,
                "selected": node["id"] == selected_id,
            }
        )

    paths = []
    for edge in edges:
        start = positions[edge["from_point_id"]]
        end = positions[edge["to_point_id"]]
        x1, y1 = start[0] + NODE_WIDTH, start[1] + NODE_HEIGHT // 2
        x2, y2 = end[0], end[1] + NODE_HEIGHT // 2
        control = max(36, (x2 - x1) // 2)
        paths.append(
            {
                **edge,
                "path": f"M {x1},{y1} C {x1 + control},{y1} {x2 - control},{y2} {x2},{y2}",
            }
        )

    return {
        "width": width,
        "height": height,
        "nodes": laid_nodes,
        "paths": paths,
    }



def graph(conn, user: dict, course_id: int | None, point_id: int | None) -> dict:
    courses = conn.execute(
        """
        SELECT c.id, c.code, c.name, cm.role
        FROM app.courses c
        LEFT JOIN app.course_members cm ON cm.course_id = c.id AND cm.user_id = %(uid)s
        WHERE app.can_read_course(c.id, %(uid)s)
        ORDER BY c.code, c.name, c.id
        """,
        {"uid": user["id"]},
    ).fetchall()
    course = next((item for item in courses if item["id"] == course_id), None)
    if course_id is not None and course is None:
        raise NotFoundError("课程不存在或不可查看")
    if course is None and courses:
        course = courses[0]

    data = {
        "courses": courses, "course": course, "points": [], "edges": [],
        "graph_layout": None, "isolated": [], "selected": None,
    }
    if course is None:
        return data

    rows = conn.execute(
        """
        WITH RECURSIVE edges AS (
            SELECT id, from_point_id, to_point_id
            FROM app.knowledge_point_edges WHERE course_id = %(course)s
        ), walk(point_id, depth) AS (
            SELECT p.id, 0
            FROM app.knowledge_points p
            WHERE p.course_id = %(course)s
              AND NOT EXISTS (SELECT 1 FROM edges e WHERE e.to_point_id = p.id)
            UNION
            SELECT e.to_point_id, w.depth + 1
            FROM walk w JOIN edges e ON e.from_point_id = w.point_id
        ), levels AS (
            SELECT point_id, max(depth) AS level FROM walk GROUP BY point_id
        )
        SELECT p.id, p.name, l.level, e.id AS edge_id, e.to_point_id, target.name AS to_name
        FROM levels l
        JOIN app.knowledge_points p ON p.id = l.point_id
        LEFT JOIN edges e ON e.from_point_id = p.id
        LEFT JOIN app.knowledge_points target ON target.id = e.to_point_id
        ORDER BY p.name, p.id, e.id
        """,
        {"course": course["id"]},
    ).fetchall()
    points = {}
    edges = []
    connected = set()
    for row in rows:
        points[row["id"]] = {"id": row["id"], "name": row["name"], "level": row["level"]}
        if row["edge_id"] is not None:
            edges.append({
                "id": row["edge_id"], "from_point_id": row["id"], "from_name": row["name"],
                "to_point_id": row["to_point_id"], "to_name": row["to_name"],
            })
            connected.update((row["id"], row["to_point_id"]))

    selected = None
    if point_id is not None:
        if point_id not in points:
            raise NotFoundError("这门课程没有该知识点")
        selected = _point_detail(conn, user["id"], course["id"], points[point_id])
    return {
        **data,
        "points": list(points.values()),
        "edges": edges,
        "graph_layout": (
            _layout([p for p in points.values() if p["id"] in connected], edges, point_id)
            if edges else None
        ),
        "isolated": [p for p in points.values() if p["id"] not in connected],
        "selected": selected,
    }


def _point_detail(conn, user_id: int, course_id: int, point: dict) -> dict:
    prerequisites = conn.execute(
        """
        WITH RECURSIVE walk(point_id, depth) AS (
            SELECT from_point_id, 1
            FROM app.knowledge_point_edges
            WHERE course_id = %(course)s AND to_point_id = %(point)s
            UNION
            SELECT e.from_point_id, w.depth + 1
            FROM walk w JOIN app.knowledge_point_edges e ON e.to_point_id = w.point_id
            WHERE e.course_id = %(course)s
        )
        SELECT p.id, p.name, min(w.depth)::int AS depth
        FROM walk w JOIN app.knowledge_points p ON p.id = w.point_id
        GROUP BY p.id, p.name
        ORDER BY depth, p.name
        """,
        {"course": course_id, "point": point["id"]},
    ).fetchall()
    unlocks = conn.execute(
        """
        SELECT p.id, p.name
        FROM app.knowledge_point_edges e
        JOIN app.knowledge_points p ON p.id = e.to_point_id
        WHERE e.course_id = %s AND e.from_point_id = %s
        ORDER BY p.name
        """,
        (course_id, point["id"]),
    ).fetchall()
    conversations = conn.execute(
        """
        SELECT v.id, v.title
        FROM app.conversation_knowledge_points ck
        JOIN app.conversations v ON v.id = ck.conversation_id
        WHERE ck.knowledge_point_id = %s AND v.course_id = %s
          AND app.can_read_conversation(v.id, %s)
        ORDER BY v.id DESC
        LIMIT 6
        """,
        (point["id"], course_id, user_id),
    ).fetchall()
    return {
        "point": point, "prerequisites": prerequisites, "unlocks": unlocks,
        "conversations": conversations,
    }


def add_edge(conn, user: dict, course_id: int, from_point_id: int, to_point_id: int) -> int:
    require_course_role(conn, course_id, user, "editor")
    if from_point_id == to_point_id:
        raise ValidationError("先修知识点与后继知识点不能相同")
    try:
        with conn.transaction():
            row = conn.execute(
                """
                INSERT INTO app.knowledge_point_edges (course_id, from_point_id, to_point_id)
                VALUES (%s, %s, %s) RETURNING id
                """,
                (course_id, from_point_id, to_point_id),
            ).fetchone()
    except errors.ForeignKeyViolation as exc:
        raise ValidationError("请选择这门课程的两个知识点") from exc
    except errors.UniqueViolation as exc:
        raise ConflictError("这条先修关系已经存在") from exc
    except errors.CheckViolation as exc:
        raise ValidationError("这条先修关系会形成环") from exc
    return row["id"]


def delete_edge(conn, user: dict, course_id: int, edge_id: int) -> None:
    require_course_role(conn, course_id, user, "editor")
    row = conn.execute(
        "DELETE FROM app.knowledge_point_edges WHERE id = %s AND course_id = %s RETURNING id",
        (edge_id, course_id),
    ).fetchone()
    if row is None:
        raise NotFoundError("这门课程没有该先修关系")
