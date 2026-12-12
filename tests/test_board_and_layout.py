"""Unit tests for comp-graph pure board operations, deterministic placement, diff/restore, and layout."""
from __future__ import annotations

import copy

from comp_graph_app import board as B
from comp_graph_app import layout as L


def test_board_crud_and_deterministic_placement():
    doc0 = B.empty()
    orig = copy.deepcopy(doc0)

    ops = [
        {"action": "set_meta", "title": "システム構成", "description": "テスト図"},
        {"action": "add_node", "target_id": "n1", "label": "API Gateway", "type": "boundary"},
        {"action": "add_node", "target_id": "n2", "label": "Auth Service", "type": "control"},
        {"action": "add_edge", "target_id": "e1", "source": "n1", "target": "n2", "label": "JWT検証"},
    ]
    doc1, applied, failures = B.apply(doc0, ops)
    assert doc0 == orig, "board.apply must be pure and never mutate input"
    assert not failures
    assert len(applied) == 4
    assert doc1["metadata"]["title"] == "システム構成"

    nodes = {n["id"]: n for n in doc1["nodes"]}
    assert set(nodes) == {"n1", "n2"}
    assert isinstance(nodes["n1"]["x"], (int, float)) and isinstance(nodes["n1"]["y"], (int, float))
    assert isinstance(nodes["n2"]["x"], (int, float)) and isinstance(nodes["n2"]["y"], (int, float))
    # Determinant placement: running same ops on empty() yields identical coordinates
    doc1_again, _, _ = B.apply(B.empty(), ops)
    assert doc1_again["nodes"] == doc1["nodes"]


def test_arrange_spine_and_structure_frames():
    doc = B.empty()
    ops = [
        {"action": "add_node", "target_id": "m1", "label": "4月会議", "type": "event"},
        {"action": "add_node", "target_id": "m2", "label": "5月会議", "type": "event"},
        {"action": "add_node", "target_id": "d1", "label": "方針決定", "type": "artifact"},
        {"action": "add_node", "target_id": "wg1", "label": "設計WG", "type": "actor"},
        {
            "action": "arrange",
            "layout": "spine",
            "spine": ["m1", "m2"],
            "above": {"m1": ["d1"]},
            "below": {"m2": ["wg1"]},
            "origin": {"x": 0, "y": 0},
            "gap_x": 280,
            "gap_y": 140,
        },
    ]
    doc, applied, failures = B.apply(doc, ops)
    assert not failures
    nodes = {n["id"]: n for n in doc["nodes"]}
    assert nodes["m1"]["y"] == nodes["m2"]["y"] == 0
    assert nodes["m2"]["x"] - nodes["m1"]["x"] == 280
    assert nodes["d1"]["x"] == nodes["m1"]["x"] and nodes["d1"]["y"] < 0
    assert nodes["wg1"]["x"] == nodes["m2"]["x"] and nodes["wg1"]["y"] > 0

    # Frame wrapping and moving frame moves children
    frame_ops = [
        {"action": "add_node", "target_id": "f1", "label": "クラスタ", "shape": "frame", "x": 0, "y": 0},
        {"action": "arrange", "layout": "fit_frame", "frame": "f1", "nodes": ["m1", "m2"]},
    ]
    doc2, _, failures2 = B.apply(doc, frame_ops)
    assert not failures2
    n2 = {n["id"]: n for n in doc2["nodes"]}
    assert n2["m1"].get("parent") == "f1"
    old_m1_x = n2["m1"]["x"]
    old_f1_x = n2["f1"]["x"]

    doc3, _, failures3 = B.apply(doc2, [{"action": "move_nodes", "positions": {"f1": {"x": old_f1_x + 100, "y": n2["f1"]["y"]}}}])
    assert not failures3
    n3 = {n["id"]: n for n in doc3["nodes"]}
    assert n3["m1"]["x"] == old_m1_x + 100


def test_diff_and_restore_roundtrip():
    doc_a, _, _ = B.apply(
        B.empty(),
        [
            {"action": "add_node", "target_id": "n1", "label": "A", "x": 0, "y": 0},
            {"action": "add_node", "target_id": "n2", "label": "B", "x": 200, "y": 0},
            {"action": "add_edge", "target_id": "e1", "source": "n1", "target": "n2", "label": "rel"},
        ],
    )
    doc_b, _, _ = B.apply(
        doc_a,
        [
            {"action": "update_node", "target_id": "n1", "label": "A-updated"},
            {"action": "delete_node", "target_id": "n2"},
            {"action": "add_node", "target_id": "n3", "label": "C", "x": 100, "y": 150},
        ],
    )
    delta = B.diff(doc_a, doc_b)
    reconstructed, _, failures = B.apply(doc_a, delta)
    assert not failures
    assert reconstructed["nodes"] == doc_b["nodes"]
    assert reconstructed["edges"] == doc_b["edges"]

    # Partial restore of n1 only
    restore_ops = B.restore(doc_b, doc_a, {"node:n1"})
    restored, _, failures_r = B.apply(doc_b, restore_ops)
    assert not failures_r
    rmap = {n["id"]: n for n in restored["nodes"]}
    assert rmap["n1"]["label"] == "A"
    assert "n3" in rmap


def test_layered_auto_layout_idempotent():
    doc, _, _ = B.apply(
        B.empty(),
        [
            {"action": "add_node", "target_id": "n1", "label": "入力", "x": 500, "y": 300},
            {"action": "add_node", "target_id": "n2", "label": "処理", "x": 0, "y": 0},
            {"action": "add_node", "target_id": "n3", "label": "出力", "x": -200, "y": 100},
            {"action": "add_edge", "target_id": "e1", "source": "n1", "target": "n2"},
            {"action": "add_edge", "target_id": "e2", "source": "n2", "target": "n3"},
        ],
    )
    ops, info = L.layout_ops(doc, direction="LR", scope="all")
    assert ops, "Unsorted graph should produce move_nodes op"
    doc_laid, _, failures = B.apply(doc, ops)
    assert not failures
    nmap = {n["id"]: n for n in doc_laid["nodes"]}
    assert nmap["n1"]["x"] < nmap["n2"]["x"] < nmap["n3"]["x"]

    # Second pass on already laid out graph should produce zero moves
    ops2, _ = L.layout_ops(doc_laid, direction="LR", scope="all")
    assert ops2 == []
