from __future__ import annotations

from app.services.knowledge_graph_service import NODE_HEIGHT, NODE_WIDTH, _layout


def test_layout_places_levels_and_paths():
    nodes = [
        {"id": 1, "name": "索引", "level": 0},
        {"id": 2, "name": "B+树", "level": 1},
    ]
    edges = [{"id": 7, "from_point_id": 1, "to_point_id": 2, "from_name": "索引", "to_name": "B+树"}]
    layout = _layout(nodes, edges, selected_id=2)

    by_id = {node["id"]: node for node in layout["nodes"]}
    assert by_id[1]["x"] < by_id[2]["x"]
    assert by_id[2]["selected"] is True
    assert by_id[1]["width"] == NODE_WIDTH and by_id[1]["height"] == NODE_HEIGHT
    assert layout["width"] >= by_id[2]["x"] + NODE_WIDTH
    assert layout["height"] >= by_id[1]["y"] + NODE_HEIGHT

    path = layout["paths"][0]["path"]
    assert path.startswith(f"M {by_id[1]['x'] + NODE_WIDTH},")
    assert path.endswith(f"{by_id[2]['x']},{by_id[2]['y'] + NODE_HEIGHT // 2}")
