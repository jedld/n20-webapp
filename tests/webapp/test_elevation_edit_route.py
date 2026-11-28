"""/edit/elevation* routes: group paint groups + per-tile overrides.

Group level (``map.elevation_regions``) and individual tiles
(``map.elevation_overrides``) are edited separately; the individual tile
level prevails over the group level (docs/ELEVATION.md).
"""

from __future__ import annotations

import os
import sys
from unittest.mock import Mock, patch

import pytest

WEBAPP_DIR = os.path.join(os.path.dirname(__file__), "..", "..", "webapp")
if WEBAPP_DIR not in sys.path:
    sys.path.insert(0, WEBAPP_DIR)

template_root = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "templates"))
os.environ.setdefault("TEMPLATE_DIR", template_root)

from webapp.app import app  # noqa: E402

from natural20.map_editor import load_map_document  # noqa: E402
from natural20.utils.elevation import raw_elevation_grid  # noqa: E402

YARD_YAML = """name: Yard
map:
  size: [6, 6]
  base:
    - "......"
    - "......"
    - "......"
    - "......"
    - "......"
    - "......"
  elevation_regions:
    - {shape: rect, x: 0, y: 0, width: 4, height: 4, elevation: 10}
  elevation_overrides:
    - {x: 1, y: 1, elevation: 0}
"""


class _StubMap:
    def __init__(self, path, size=(6, 6)):
        self.name = "yard"
        self.map_file_path = str(path)
        self.size = size
        self.map_stack = None


def _game(tmp_path, stub_map):
    class _StubSession:
        def __init__(self):
            self.root_path = str(tmp_path)
            self.game_properties = {"maps": {"yard": "maps/yard"}}
            self.maps = {"yard": stub_map}

    game = Mock()
    game.game_session = _StubSession()
    game.get_map_for_user.return_value = stub_map
    return game


@pytest.fixture
def yard_env(tmp_path):
    maps_dir = tmp_path / "maps"
    maps_dir.mkdir(parents=True)
    yard = maps_dir / "yard.yml"
    yard.write_text(YARD_YAML, encoding="utf-8")
    stub_map = _StubMap(yard)
    return yard, stub_map, _game(tmp_path, stub_map)


def _client(edit_mode=True):
    app.config["TESTING"] = True
    client = app.test_client()
    with client.session_transaction() as sess:
        sess["username"] = "dm"
        if edit_mode:
            sess["edit_mode"] = True
    return client


def _patched(game):
    return (
        patch("webapp.blueprints.edit.get_current_game", return_value=game),
        patch("webapp.blueprints.edit.get_socketio", return_value=Mock()),
    )


def test_elevation_get_requires_edit_mode(yard_env):
    _, _, game = yard_env
    p1, p2 = _patched(game)
    with p1, p2, _client(edit_mode=False) as client:
        resp = client.get("/edit/elevation", query_string={"map_name": "yard"})
    assert resp.status_code == 403


def test_elevation_get_returns_layers_separately(yard_env):
    _, _, game = yard_env
    p1, p2 = _patched(game)
    with p1, p2, _client() as client:
        resp = client.get("/edit/elevation", query_string={"map_name": "yard"})
    assert resp.status_code == 200
    body = resp.get_json()
    assert body["success"] is True
    assert body["map"] == "yard"
    assert body["size"] == [6, 6]
    assert body["regions"] == [
        {"shape": "rect", "x": 0, "y": 0, "width": 4, "height": 4, "elevation": 10}
    ]
    assert body["overrides"] == [{"x": 1, "y": 1, "elevation": 0}]


def test_region_create_update_and_persist(yard_env):
    yard, _, game = yard_env
    p1, p2 = _patched(game)
    with p1, p2, _client() as client:
        resp = client.post(
            "/edit/elevation/region",
            json={
                "map_name": "yard",
                "op": "create",
                "region": {"shape": "circle", "cx": 5, "cy": 5, "radius": 1, "raise": 6},
            },
        )
        assert resp.status_code == 200
        body = resp.get_json()
        assert body["regions"][1]["shape"] == "circle"
        game.reload_map_by_name.assert_called_with("yard")

        resp = client.post(
            "/edit/elevation/region",
            json={
                "map_name": "yard",
                "op": "update",
                "index": 1,
                "region": {"shape": "circle", "cx": 5, "cy": 5, "radius": 1, "elevation": -6},
            },
        )
        assert resp.status_code == 200
        assert resp.get_json()["regions"][1]["elevation"] == -6.0

    document = load_map_document(yard)
    assert document["map"]["elevation_regions"][1] == {
        "shape": "circle", "cx": 5, "cy": 5, "radius": 1.0, "elevation": -6.0,
    }

    with p1, p2, _client() as client:
        resp = client.post(
            "/edit/elevation/region", json={"map_name": "yard", "op": "delete", "index": 1}
        )
    assert resp.status_code == 200
    assert len(resp.get_json()["regions"]) == 1


def test_region_validation_and_bounds(yard_env):
    _, _, game = yard_env
    p1, p2 = _patched(game)
    with p1, p2, _client() as client:
        bad_shape = client.post(
            "/edit/elevation/region",
            json={"map_name": "yard", "op": "create", "region": {"shape": "blob", "elevation": 1}},
        )
        assert bad_shape.status_code == 400

        no_value = client.post(
            "/edit/elevation/region",
            json={
                "map_name": "yard", "op": "create",
                "region": {"shape": "rect", "x": 0, "y": 0, "width": 2, "height": 2},
            },
        )
        assert no_value.status_code == 400

        out_of_bounds = client.post(
            "/edit/elevation/region",
            json={
                "map_name": "yard", "op": "create",
                "region": {"shape": "rect", "x": 99, "y": 0, "width": 2, "height": 2, "elevation": 2},
            },
        )
        assert out_of_bounds.status_code == 400

        bad_op = client.post("/edit/elevation/region", json={"map_name": "yard", "op": "frobnicate"})
        assert bad_op.status_code == 400


def test_tile_overrides_persist_and_prevail_over_groups(yard_env):
    yard, _, game = yard_env
    p1, p2 = _patched(game)
    with p1, p2, _client() as client:
        resp = client.post(
            "/edit/elevation/tiles",
            json={"map_name": "yard", "op": "set", "squares": [[2, 2], [3, 3]], "elevation": 25},
        )
        assert resp.status_code == 200
        overrides = resp.get_json()["overrides"]
        assert {"x": 2, "y": 2, "elevation": 25.0} in overrides

    # The written layers feed the engine grid: individual tiles win.
    grid = raw_elevation_grid(load_map_document(yard)["map"], [6, 6])
    assert grid[1][1] == 0.0     # pre-existing override beats the 10 ft region
    assert grid[2][2] == 25.0    # new override beats the region
    assert grid[0][0] == 10.0    # region value stands where nothing overrides

    with p1, p2, _client() as client:
        resp = client.post(
            "/edit/elevation/tiles", json={"map_name": "yard", "op": "clear", "squares": [[2, 2]]}
        )
        assert resp.status_code == 200
        assert all(entry["x"] != 2 for entry in resp.get_json()["overrides"])

        resp = client.post("/edit/elevation/tiles", json={"map_name": "yard", "op": "clear_all"})
        assert resp.status_code == 200
        assert resp.get_json()["overrides"] == []


def test_tile_override_validation(yard_env):
    _, _, game = yard_env
    p1, p2 = _patched(game)
    with p1, p2, _client() as client:
        missing_elevation = client.post(
            "/edit/elevation/tiles", json={"map_name": "yard", "op": "set", "squares": [[0, 0]]}
        )
        assert missing_elevation.status_code == 400

        out_of_bounds = client.post(
            "/edit/elevation/tiles",
            json={"map_name": "yard", "op": "set", "squares": [[0, 0], [6, 0]], "elevation": 5},
        )
        assert out_of_bounds.status_code == 400

        bad_squares = client.post(
            "/edit/elevation/tiles", json={"map_name": "yard", "op": "clear", "squares": []}
        )
        assert bad_squares.status_code == 400
