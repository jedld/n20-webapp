"""Campaign map edit mode routes — YAML-backed drag-and-drop authoring."""

from __future__ import annotations

from flask import Blueprint, jsonify, render_template, request, session

from natural20.edit_properties import resolve_property_binding, update_property_binding
from natural20.edit_schema import (
    editable_object_types,
    get_edit_ui_schema,
    list_item_catalog,
    object_type_has_editor,
    resolve_editor_schema,
)
from natural20.map_annotations import normalize_annotation, normalize_annotation_id, validate_annotation_id
from natural20.map_editor import (
    apply_terrain_placement_to_live_map,
    apply_terrain_removal_to_live_map,
    build_edit_overlay,
    clear_elevation_tile_overrides,
    create_elevation_region,
    delete_elevation_region,
    enrich_edit_overlay_with_runtime_uids,
    elevation_edit_state,
    list_map_annotation_documents,
    move_map_annotation,
    move_map_item,
    normalize_elevation_region,
    place_map_layer_item,
    place_map_terrain,
    place_npc_in_map,
    place_player_in_map,
    remove_map_annotation,
    remove_map_item,
    save_map_annotation,
    set_elevation_tile_overrides,
    update_area_annotation_bounds,
    update_elevation_region,
)
from webapp.blueprints.helpers.auth_utils import user_role
from webapp.blueprints.helpers.map_graph import build_campaign_map_graph
from webapp.blueprints.helpers.runtime_state import (
    get_current_game,
    get_edit_mode,
    get_socketio,
)


def _resolve_edit_map_name(current_game, battle_map, data) -> str:
    """Pick the YAML map to edit; honors stack overlay map_name from the client."""
    requested = (data or {}).get("map_name")
    if not requested:
        return battle_map.name
    requested = str(requested)
    game_session = current_game.game_session
    stack = getattr(battle_map, "map_stack", None)
    if stack is not None and requested in stack.maps_in_stack():
        return requested
    if requested in game_session.maps:
        return requested
    return battle_map.name


def _edit_map_object(current_game, map_name):
    game_session = current_game.game_session
    if map_name not in game_session.maps:
        raise KeyError(f"Unknown map: {map_name}")
    return game_session.maps[map_name]


def _annotation_error(exc):
    message = exc.args[0] if getattr(exc, "args", None) else str(exc)
    if isinstance(exc, (KeyError, FileNotFoundError)):
        return jsonify({"success": False, "error": str(message)}), 404
    raise exc

edit_bp = Blueprint("edit", __name__)


def _require_dm():
    if "dm" not in user_role():
        return jsonify({"success": False, "error": "DM access required"}), 403
    return None


def _require_edit_dm():
    denied = _require_dm()
    if denied:
        return denied
    if not get_edit_mode():
        return jsonify({"success": False, "error": "Edit mode is not enabled"}), 403
    return None


def _parse_session_enabled(data) -> bool:
    value = (data or {}).get("enabled")
    if isinstance(value, str):
        return value.strip().lower() in {"1", "true", "yes", "on"}
    return bool(value)


@edit_bp.route("/edit/session", methods=["GET", "POST"])
def edit_session_mode():
    denied = _require_dm()
    if denied:
        return denied
    if request.method == "GET":
        return jsonify({"success": True, "edit_mode": bool(get_edit_mode())})
    data = request.get_json(silent=True) or {}
    enabled = _parse_session_enabled(data)
    session["edit_mode"] = enabled
    if not enabled:
        # Leaving authoring mode: arm any pending on_map_load battle scripts
        # (docs/BATTLE_SCRIPTS.md) so the scripted battle starts in play mode.
        try:
            from webapp.scripted_battles import arm_battle_scripts
            arm_battle_scripts(get_current_game())
        except Exception:
            pass
    return jsonify({"success": True, "edit_mode": enabled})


def _binding_from_payload(data: dict) -> dict:
    index = data.get("index")
    if index not in (None, ""):
        try:
            index = int(index)
        except (TypeError, ValueError):
            index = None
    else:
        index = None
    return {
        "item_id": str(data["item_id"]),
        "kind": str(data["kind"]),
        "source": data.get("source"),
        "token": data.get("token"),
        "index": index,
        "layer": data.get("layer"),
    }


@edit_bp.route("/edit/overlay", methods=["GET"])
def edit_overlay():
    denied = _require_edit_dm()
    if denied:
        return denied

    current_game = get_current_game()
    battle_map = current_game.get_map_for_user(session["username"])
    game_session = current_game.game_session
    overlay = build_edit_overlay(battle_map.properties, session=game_session)
    overlay = enrich_edit_overlay_with_runtime_uids(battle_map, overlay)
    editable_types = editable_object_types(game_session)
    for collection in (overlay.get("items") or [], overlay.get("terrain") or []):
        for item in collection:
            object_type = item.get("object_type")
            item["editable"] = bool(
                (object_type and str(object_type) in editable_types)
                or item.get("source") == "inline_note"
                or str(object_type or "") == "note"
            )
    return jsonify(
        {
            "success": True,
            "map": battle_map.name,
            "overlay": overlay,
            "map_stack": _map_stack_payload(battle_map),
        }
    )


def _map_stack_payload(battle_map):
    stack = getattr(battle_map, 'map_stack', None)
    if stack is None:
        return None
    return {
        'id': stack.id,
        'floors': [
            {
                'map': f.map_name,
                'anchor': list(f.anchor),
                'elevation_ft': f.elevation_ft,
                'ceiling_height_ft': f.ceiling_height_ft,
                'role': f.role,
            }
            for f in stack.floors
        ],
    }


@edit_bp.route("/edit/object/schema", methods=["GET"])
def edit_object_schema():
    denied = _require_edit_dm()
    if denied:
        return denied

    object_type = request.args.get("type")
    if not object_type:
        return jsonify({"success": False, "error": "type is required"}), 400

    current_game = get_current_game()
    battle_map = current_game.get_map_for_user(session["username"])
    schema = get_edit_ui_schema(current_game.game_session, object_type)
    if not schema:
        return jsonify({"success": False, "error": f"No editor schema for {object_type}"}), 404

    values = request.args.get("values")
    parsed_values = None
    if values:
        import json

        try:
            parsed_values = json.loads(values)
        except json.JSONDecodeError:
            parsed_values = None

    resolved = resolve_editor_schema(
        current_game.game_session,
        object_type,
        current_map=battle_map.name,
        values=parsed_values,
    )
    return jsonify({"success": True, "object_type": object_type, "schema": resolved})


@edit_bp.route("/edit/object/properties", methods=["GET"])
def edit_object_properties_get():
    denied = _require_edit_dm()
    if denied:
        return denied

    required = ("item_id", "kind")
    if any(key not in request.args for key in required):
        return jsonify({"success": False, "error": "item_id and kind are required"}), 400

    current_game = get_current_game()
    battle_map = current_game.get_map_for_user(session["username"])
    map_name = _resolve_edit_map_name(current_game, battle_map, dict(request.args))
    binding_args = _binding_from_payload(dict(request.args))
    index_raw = binding_args.get("index")
    if index_raw not in (None, ""):
        try:
            binding_args["index"] = int(index_raw)
        except (TypeError, ValueError):
            return jsonify({"success": False, "error": "index must be a number"}), 400
    else:
        binding_args["index"] = None

    try:
        resolved = resolve_property_binding(
            current_game.game_session,
            map_name,
            **binding_args,
        )
    except (KeyError, ValueError) as exc:
        return jsonify({"success": False, "error": str(exc)}), 400

    schema = resolve_editor_schema(
        current_game.game_session,
        resolved["object_type"],
        current_map=map_name,
        values=resolved.get("values"),
    )
    return jsonify(
        {
            "success": True,
            "map": map_name,
            "object_type": resolved["object_type"],
            "binding": resolved["binding"],
            "values": resolved["values"],
            "schema": schema,
        }
    )


@edit_bp.route("/edit/object/properties", methods=["POST"])
def edit_object_properties_post():
    denied = _require_edit_dm()
    if denied:
        return denied

    if not request.is_json:
        return jsonify({"success": False, "error": "Request must be JSON"}), 400

    data = request.get_json() or {}
    required = ("item_id", "kind", "values")
    if any(key not in data for key in required):
        return jsonify({"success": False, "error": "Missing required parameters"}), 400

    current_game = get_current_game()
    battle_map = current_game.get_map_for_user(session["username"])
    map_name = _resolve_edit_map_name(current_game, battle_map, data)

    binding = data.get("binding")
    object_type = data.get("object_type")
    if not binding or not object_type:
        binding_args = _binding_from_payload(data)
        try:
            resolved = resolve_property_binding(
                current_game.game_session,
                map_name,
                **binding_args,
            )
        except (KeyError, ValueError) as exc:
            return jsonify({"success": False, "error": str(exc)}), 400
        binding = binding or resolved["binding"]
        object_type = object_type or resolved["object_type"]

    try:
        update_property_binding(
            current_game.game_session,
            map_name,
            object_type=str(object_type),
            binding=binding,
            values=data["values"],
        )
    except (KeyError, ValueError) as exc:
        return jsonify({"success": False, "error": str(exc)}), 400
    except OSError as exc:
        return jsonify({"success": False, "error": f"Failed to write map YAML: {exc}"}), 500

    current_game.reload_map_by_name(map_name)
    get_socketio().emit("message", {"type": "refresh_map"})
    return jsonify({"success": True, "map": map_name})


@edit_bp.route("/edit/catalog/maps", methods=["GET"])
def edit_catalog_maps():
    denied = _require_edit_dm()
    if denied:
        return denied

    current_game = get_current_game()
    maps = (current_game.game_session.game_properties or {}).get("maps") or {}
    items = [{"value": key, "label": str(key)} for key in sorted(maps.keys())]
    return jsonify({"success": True, "maps": items})


@edit_bp.route("/edit/catalog/items", methods=["GET"])
def edit_catalog_items():
    """Autocomplete catalog for container inventory editing."""
    denied = _require_edit_dm()
    if denied:
        return denied

    current_game = get_current_game()
    query = request.args.get("q") or request.args.get("query") or ""
    try:
        limit = int(request.args.get("limit") or 40)
    except (TypeError, ValueError):
        limit = 40
    limit = max(1, min(limit, 100))
    items = list_item_catalog(current_game.game_session, query=query, limit=limit)
    return jsonify({"success": True, "items": items, "query": query})


@edit_bp.route("/edit/annotations", methods=["GET"])
def edit_annotations_list():
    denied = _require_dm()
    if denied:
        return denied

    current_game = get_current_game()
    battle_map = current_game.get_map_for_user(session["username"])
    map_name = _resolve_edit_map_name(
        current_game,
        battle_map,
        {"map_name": request.args.get("map_name")},
    )
    try:
        annotations = list_map_annotation_documents(current_game.game_session, map_name)
    except (KeyError, FileNotFoundError) as exc:
        return _annotation_error(exc)
    return jsonify({"success": True, "map": map_name, "annotations": annotations})


@edit_bp.route("/edit/annotations", methods=["POST"])
def edit_annotations_save():
    denied = _require_dm()
    if denied:
        return denied

    if not request.is_json:
        return jsonify({"success": False, "error": "Request must be JSON"}), 400

    data = request.get_json() or {}
    annotation = data.get("annotation")
    if not isinstance(annotation, dict):
        return jsonify({"success": False, "error": "annotation object is required"}), 400

    try:
        normalized = normalize_annotation(annotation)
    except ValueError as exc:
        return jsonify({"success": False, "error": str(exc)}), 400

    current_game = get_current_game()
    battle_map = current_game.get_map_for_user(session["username"])
    map_name = _resolve_edit_map_name(current_game, battle_map, data)

    try:
        saved = save_map_annotation(current_game.game_session, map_name, normalized)
    except (KeyError, FileNotFoundError) as exc:
        return _annotation_error(exc)
    except OSError as exc:
        return jsonify({"success": False, "error": f"Failed to write map YAML: {exc}"}), 500

    current_game.reload_map_by_name(map_name)
    get_socketio().emit("message", {"type": "refresh_map"})
    return jsonify({"success": True, "map": map_name, "annotation": saved})


@edit_bp.route("/edit/annotations/<annotation_id>", methods=["DELETE"])
def edit_annotations_delete(annotation_id):
    denied = _require_dm()
    if denied:
        return denied

    if not validate_annotation_id(normalize_annotation_id(annotation_id)):
        return jsonify({"success": False, "error": "Invalid annotation id"}), 400

    current_game = get_current_game()
    battle_map = current_game.get_map_for_user(session["username"])
    map_name = _resolve_edit_map_name(
        current_game,
        battle_map,
        {"map_name": request.args.get("map_name")},
    )

    try:
        remove_map_annotation(current_game.game_session, map_name, annotation_id)
    except (KeyError, FileNotFoundError) as exc:
        return _annotation_error(exc)
    except OSError as exc:
        return jsonify({"success": False, "error": f"Failed to write map YAML: {exc}"}), 500

    current_game.reload_map_by_name(map_name)
    get_socketio().emit("message", {"type": "refresh_map"})
    return jsonify({"success": True, "map": map_name, "id": annotation_id})


@edit_bp.route("/edit/annotations/move", methods=["POST"])
def edit_annotations_move():
    denied = _require_dm()
    if denied:
        return denied

    if not request.is_json:
        return jsonify({"success": False, "error": "Request must be JSON"}), 400

    data = request.get_json() or {}
    annotation_id = normalize_annotation_id(str(data.get("id") or data.get("annotation_id") or ""))
    if not validate_annotation_id(annotation_id):
        return jsonify({"success": False, "error": "Invalid annotation id"}), 400

    try:
        x = int(data["x"])
        y = int(data["y"])
    except (KeyError, TypeError, ValueError):
        return jsonify({"success": False, "error": "x and y coordinates are required"}), 400

    current_game = get_current_game()
    battle_map = current_game.get_map_for_user(session["username"])
    map_name = _resolve_edit_map_name(current_game, battle_map, data)

    live_map = (getattr(current_game.game_session, "maps", None) or {}).get(map_name) or battle_map
    if x < 0 or y < 0 or x >= live_map.size[0] or y >= live_map.size[1]:
        return jsonify(
            {
                "success": False,
                "error": f"Coordinates out of bounds ({live_map.size[0]}x{live_map.size[1]})",
            }
        ), 400

    try:
        moved = move_map_annotation(current_game.game_session, map_name, annotation_id, x, y)
    except KeyError as exc:
        return jsonify({"success": False, "error": str(exc)}), 404
    except ValueError as exc:
        return jsonify({"success": False, "error": str(exc)}), 400
    except OSError as exc:
        return jsonify({"success": False, "error": f"Failed to write map YAML: {exc}"}), 500

    current_game.reload_map_by_name(map_name)
    get_socketio().emit("message", {"type": "refresh_map"})
    return jsonify({"success": True, "map": map_name, "annotation": moved})


@edit_bp.route("/edit/annotations/bounds", methods=["POST"])
def edit_annotations_bounds():
    denied = _require_edit_dm()
    if denied:
        return denied

    current_game = get_current_game()
    battle_map = current_game.get_map_for_user(session["username"])

    if not request.is_json:
        return jsonify({"success": False, "error": "Request must be JSON"}), 400

    data = request.get_json() or {}
    annotation_id = normalize_annotation_id(str(data.get("id") or data.get("annotation_id") or ""))
    if not validate_annotation_id(annotation_id):
        return jsonify({"success": False, "error": "Invalid annotation id"}), 400

    try:
        x1 = int(data["x1"])
        y1 = int(data["y1"])
        x2 = int(data["x2"])
        y2 = int(data["y2"])
    except (KeyError, ValueError):
        return jsonify({"success": False, "error": "x1, y1, x2, y2 are required integers"}), 400

    map_name = _resolve_edit_map_name(current_game, battle_map, data)
    try:
        updated = update_area_annotation_bounds(current_game.game_session, map_name, annotation_id, x1, y1, x2, y2)
    except KeyError as exc:
        return jsonify({"success": False, "error": str(exc)}), 404
    except ValueError as exc:
        return jsonify({"success": False, "error": str(exc)}), 400
    except OSError as exc:
        return jsonify({"success": False, "error": f"Failed to write map YAML: {exc}"}), 500

    current_game.reload_map_by_name(map_name)
    get_socketio().emit("message", {"type": "refresh_map"})
    return jsonify({"success": True, "map": map_name, "annotation": updated})


# ---------------------------------------------------------------------------
# Elevation authoring (edit mode)
#
# Group paint groups (``map.elevation_regions``) and individual per-tile
# overrides (``map.elevation_overrides``) are separate, separately-managed
# layers; an individual tile-level setting always prevails over a group-level
# one (``natural20/utils/elevation.py``, docs/ELEVATION.md).
# ---------------------------------------------------------------------------


def _parse_elevation_squares(data: dict):
    squares = data.get("squares")
    if not isinstance(squares, (list, tuple)) or not squares:
        raise ValueError("squares must be a non-empty list of [x, y] pairs")
    parsed = []
    for square in squares:
        if isinstance(square, dict):
            x, y = square.get("x"), square.get("y")
        elif isinstance(square, (list, tuple)) and len(square) >= 2:
            x, y = square[0], square[1]
        else:
            raise ValueError("each square must be [x, y] or {x, y}")
        try:
            parsed.append((int(x), int(y)))
        except (TypeError, ValueError):
            raise ValueError("square coordinates must be numbers")
    return parsed


@edit_bp.route("/edit/elevation", methods=["GET"])
def edit_elevation_state():
    denied = _require_edit_dm()
    if denied:
        return denied

    current_game = get_current_game()
    battle_map = current_game.get_map_for_user(session["username"])
    map_name = _resolve_edit_map_name(
        current_game,
        battle_map,
        {"map_name": request.args.get("map_name")},
    )
    try:
        state = elevation_edit_state(current_game.game_session, map_name)
    except (KeyError, FileNotFoundError) as exc:
        message = exc.args[0] if exc.args else str(exc)
        return jsonify({"success": False, "error": str(message)}), 404
    return jsonify({"success": True, "map": map_name, **state})


@edit_bp.route("/edit/elevation/region", methods=["POST"])
def edit_elevation_region():
    """Group-level elevation: create / update / delete a paint group."""
    denied = _require_edit_dm()
    if denied:
        return denied

    if not request.is_json:
        return jsonify({"success": False, "error": "Request must be JSON"}), 400

    data = request.get_json() or {}
    op = str(data.get("op") or "").strip().lower()
    if op not in ("create", "update", "delete"):
        return jsonify({"success": False, "error": "op must be create, update or delete"}), 400

    current_game = get_current_game()
    battle_map = current_game.get_map_for_user(session["username"])
    map_name = _resolve_edit_map_name(current_game, battle_map, data)
    target_map = _edit_map_object(current_game, map_name)
    width, height = target_map.size

    region = data.get("region")
    if op != "delete":
        try:
            normalize_elevation_region(region)
        except ValueError as exc:
            return jsonify({"success": False, "error": str(exc)}), 400
        shape = str((region or {}).get("shape") or "").strip().lower()
        anchor = {
            "rect": (region.get("x"), region.get("y")),
            "rectangle": (region.get("x"), region.get("y")),
            "box": (region.get("x"), region.get("y")),
            "circle": (region.get("cx", region.get("x")), region.get("cy", region.get("y"))),
            "disc": (region.get("cx", region.get("x")), region.get("cy", region.get("y"))),
        }.get(shape)
        if anchor is not None:
            try:
                ax, ay = int(anchor[0]), int(anchor[1])
            except (TypeError, ValueError):
                return jsonify({"success": False, "error": "region anchor must be numeric"}), 400
            if ax < 0 or ay < 0 or ax >= width or ay >= height:
                return jsonify(
                    {"success": False, "error": f"region anchor outside map bounds ({width}x{height})"}
                ), 400
    else:
        try:
            index = int(data["index"])
        except (KeyError, TypeError, ValueError):
            return jsonify({"success": False, "error": "index is required for delete"}), 400

    try:
        if op == "create":
            result = create_elevation_region(current_game.game_session, map_name, region)
            regions = result["regions"]
        elif op == "update":
            try:
                index = int(data["index"])
            except (KeyError, TypeError, ValueError):
                return jsonify({"success": False, "error": "index is required for update"}), 400
            result = update_elevation_region(current_game.game_session, map_name, index, region)
            regions = result["regions"]
        else:
            regions = delete_elevation_region(current_game.game_session, map_name, index)
            result = {"index": index}
    except IndexError as exc:
        return jsonify({"success": False, "error": str(exc)}), 400
    except ValueError as exc:
        return jsonify({"success": False, "error": str(exc)}), 400
    except (KeyError, FileNotFoundError) as exc:
        message = exc.args[0] if exc.args else str(exc)
        return jsonify({"success": False, "error": str(message)}), 404
    except OSError as exc:
        return jsonify({"success": False, "error": f"Failed to write map YAML: {exc}"}), 500

    current_game.reload_map_by_name(map_name)
    get_socketio().emit("message", {"type": "refresh_map"})
    return jsonify({"success": True, "map": map_name, "regions": regions, "result": result})


@edit_bp.route("/edit/elevation/tiles", methods=["POST"])
def edit_elevation_tiles():
    """Individual (per-tile) elevation overrides; they prevail over groups."""
    denied = _require_edit_dm()
    if denied:
        return denied

    if not request.is_json:
        return jsonify({"success": False, "error": "Request must be JSON"}), 400

    data = request.get_json() or {}
    op = str(data.get("op") or "").strip().lower()
    if op not in ("set", "clear", "clear_all"):
        return jsonify({"success": False, "error": "op must be set, clear or clear_all"}), 400

    current_game = get_current_game()
    battle_map = current_game.get_map_for_user(session["username"])
    map_name = _resolve_edit_map_name(current_game, battle_map, data)
    target_map = _edit_map_object(current_game, map_name)
    width, height = target_map.size

    try:
        if op == "clear_all":
            overrides = clear_elevation_tile_overrides(
                current_game.game_session, map_name, clear_all=True
            )
        else:
            squares = _parse_elevation_squares(data)
            for x, y in squares:
                if x < 0 or y < 0 or x >= width or y >= height:
                    return jsonify(
                        {"success": False, "error": f"square ({x}, {y}) outside map bounds ({width}x{height})"}
                    ), 400
            if op == "set":
                if data.get("elevation") is None:
                    return jsonify({"success": False, "error": "elevation (feet) is required"}), 400
                try:
                    elevation_ft = float(data["elevation"])
                except (TypeError, ValueError):
                    return jsonify({"success": False, "error": "elevation must be a number"}), 400
                overrides = set_elevation_tile_overrides(
                    current_game.game_session, map_name, squares, elevation_ft
                )
            else:
                overrides = clear_elevation_tile_overrides(
                    current_game.game_session, map_name, squares
                )
    except ValueError as exc:
        return jsonify({"success": False, "error": str(exc)}), 400
    except (KeyError, FileNotFoundError) as exc:
        message = exc.args[0] if exc.args else str(exc)
        return jsonify({"success": False, "error": str(message)}), 404
    except OSError as exc:
        return jsonify({"success": False, "error": f"Failed to write map YAML: {exc}"}), 500

    current_game.reload_map_by_name(map_name)
    get_socketio().emit("message", {"type": "refresh_map"})
    return jsonify({"success": True, "map": map_name, "overrides": overrides})


def _move_live_entity(current_game, target_map, data, x, y):
    """Move a token that exists only in the running game. Returns ``(moved, error)``."""
    if str(data.get("kind")) not in {"entity", "object"} or data.get("source") == "meta":
        return False, None
    entity = current_game.get_entity_by_uid(str(data["item_id"]))
    if entity is None or entity not in getattr(target_map, "entities", {}):
        return False, None
    battle = current_game.get_current_battle()
    if not target_map.placeable(entity, x, y, battle):
        return False, f"{entity.label()} cannot be placed at ({x}, {y})"
    target_map.move_to(entity, x, y, battle)
    # /update serves tiles cached per render epoch; without a bump clients
    # keep drawing the token at its old square.
    bump = getattr(current_game, "bump_render_epoch", None)
    if callable(bump):
        bump()
    return True, None


def _persist_player_position(current_game, map_name, data, x, y):
    """Write a moved player character's square to the map YAML ``player`` list
    so it spawns there after a restart. Returns True when persisted."""
    from natural20.player_character import PlayerCharacter

    entity = current_game.get_entity_by_uid(str(data["item_id"]))
    if not isinstance(entity, PlayerCharacter):
        return False
    try:
        place_player_in_map(
            current_game.game_session, map_name,
            entity_uid=str(entity.entity_uid), x=x, y=y,
        )
    except (ValueError, KeyError, OSError):
        return False
    return True


@edit_bp.route("/edit/move", methods=["POST"])
def edit_move():
    denied = _require_edit_dm()
    if denied:
        return denied

    if not request.is_json:
        return jsonify({"success": False, "error": "Request must be JSON"}), 400

    data = request.get_json() or {}
    required = ("item_id", "kind", "x", "y")
    if any(key not in data for key in required):
        return jsonify({"success": False, "error": "Missing required parameters"}), 400

    try:
        x = int(data["x"])
        y = int(data["y"])
    except (TypeError, ValueError):
        return jsonify({"success": False, "error": "Coordinates must be numbers"}), 400

    current_game = get_current_game()
    battle_map = current_game.get_map_for_user(session["username"])
    map_name = _resolve_edit_map_name(current_game, battle_map, data)
    target_map = _edit_map_object(current_game, map_name)

    if x < 0 or y < 0 or x >= target_map.size[0] or y >= target_map.size[1]:
        return jsonify(
            {
                "success": False,
                "error": f"Coordinates out of bounds for {map_name} ({target_map.size[0]}x{target_map.size[1]})",
            }
        ), 400

    try:
        from_x = int(data["from_x"]) if data.get("from_x") is not None else None
        from_y = int(data["from_y"]) if data.get("from_y") is not None else None
    except (TypeError, ValueError):
        return jsonify({"success": False, "error": "from_x/from_y must be numbers"}), 400

    index_raw = data.get("index")
    try:
        index = int(index_raw) if index_raw is not None else None
    except (TypeError, ValueError):
        return jsonify({"success": False, "error": "index must be a number"}), 400

    try:
        move_map_item(
            current_game.game_session,
            map_name,
            item_id=str(data["item_id"]),
            kind=str(data["kind"]),
            x=x,
            y=y,
            token=data.get("token"),
            layer=data.get("layer"),
            source=data.get("source"),
            index=index,
            from_x=from_x,
            from_y=from_y,
        )
    except KeyError as exc:
        # Tokens placed at runtime (party via /add, spawns) have no YAML
        # entry; move the live token instead.
        moved, error = _move_live_entity(current_game, target_map, data, x, y)
        if not moved:
            return jsonify({"success": False, "error": error or str(exc)}), 400
        persisted = _persist_player_position(current_game, map_name, data, x, y)
        get_socketio().emit("message", {"type": "refresh_map"})
        return jsonify(
            {"success": True, "map": map_name, "item_id": data["item_id"], "x": x, "y": y, "persisted": persisted}
        )
    except (ValueError, IndexError) as exc:
        return jsonify({"success": False, "error": str(exc)}), 400
    except OSError as exc:
        return jsonify({"success": False, "error": f"Failed to write map YAML: {exc}"}), 500

    current_game.reload_map_by_name(map_name)
    get_socketio().emit("message", {"type": "refresh_map"})
    return jsonify(
        {
            "success": True,
            "map": map_name,
            "item_id": data["item_id"],
            "x": x,
            "y": y,
        }
    )


@edit_bp.route("/edit/remove", methods=["POST"])
def edit_remove():
    denied = _require_edit_dm()
    if denied:
        return denied

    if not request.is_json:
        return jsonify({"success": False, "error": "Request must be JSON"}), 400

    data = request.get_json() or {}
    required = ("item_id", "kind")
    if any(key not in data for key in required):
        return jsonify({"success": False, "error": "Missing required parameters"}), 400

    current_game = get_current_game()
    battle_map = current_game.get_map_for_user(session["username"])
    map_name = battle_map.name

    index_raw = data.get("index")
    try:
        index = int(index_raw) if index_raw is not None else None
    except (TypeError, ValueError):
        return jsonify({"success": False, "error": "index must be a number"}), 400

    x_raw = data.get("x")
    y_raw = data.get("y")
    try:
        x = int(x_raw) if x_raw is not None else None
        y = int(y_raw) if y_raw is not None else None
    except (TypeError, ValueError):
        return jsonify({"success": False, "error": "x/y must be numbers"}), 400

    try:
        removed = remove_map_item(
            current_game.game_session,
            map_name,
            item_id=str(data["item_id"]),
            kind=str(data["kind"]),
            token=data.get("token"),
            layer=data.get("layer"),
            source=data.get("source"),
            index=index,
            x=x,
            y=y,
        )
    except (KeyError, ValueError, IndexError) as exc:
        return jsonify({"success": False, "error": str(exc)}), 400
    except OSError as exc:
        return jsonify({"success": False, "error": f"Failed to write map YAML: {exc}"}), 500

    if removed.get("x") is not None and removed.get("y") is not None:
        apply_terrain_removal_to_live_map(battle_map, current_game.game_session, map_name, removed)
    current_game.reload_map_by_name(map_name)
    get_socketio().emit("message", {"type": "refresh_map"})
    return jsonify({"success": True, "map": map_name, "removed": removed})


@edit_bp.route("/edit/layer/place", methods=["POST"])
def edit_layer_place():
    denied = _require_edit_dm()
    if denied:
        return denied

    if not request.is_json:
        return jsonify({"success": False, "error": "Request must be JSON"}), 400

    data = request.get_json() or {}
    object_type = data.get("object_type")
    token = data.get("token")
    if not object_type and not token:
        return jsonify({"success": False, "error": "object_type or token is required"}), 400

    try:
        x = int(data["x"])
        y = int(data["y"])
    except (KeyError, TypeError, ValueError):
        return jsonify({"success": False, "error": "x and y coordinates are required"}), 400

    current_game = get_current_game()
    battle_map = current_game.get_map_for_user(session["username"])
    map_name = _resolve_edit_map_name(current_game, battle_map, data)
    target_map = _edit_map_object(current_game, map_name)

    if x < 0 or y < 0 or x >= target_map.size[0] or y >= target_map.size[1]:
        return jsonify(
            {
                "success": False,
                "error": f"Coordinates out of bounds for {map_name} ({target_map.size[0]}x{target_map.size[1]})",
            }
        ), 400

    extra_fields = data.get("fields") if isinstance(data.get("fields"), dict) else None
    try:
        placed = place_map_layer_item(
            current_game.game_session,
            map_name,
            object_type=str(object_type) if object_type else None,
            token=str(token) if token else None,
            layer=data.get("layer"),
            x=x,
            y=y,
            placement_id=data.get("id") or data.get("placement_id"),
            extra_fields=extra_fields,
        )
    except (KeyError, ValueError) as exc:
        return jsonify({"success": False, "error": str(exc)}), 400
    except OSError as exc:
        return jsonify({"success": False, "error": f"Failed to write map YAML: {exc}"}), 500

    if placed.get("placement_kind") != "object":
        apply_terrain_placement_to_live_map(target_map, current_game.game_session, map_name, placed)
    current_game.reload_map_by_name(map_name)
    get_socketio().emit("message", {"type": "refresh_map"})
    return jsonify({"success": True, "map": map_name, "placement": placed})


@edit_bp.route("/edit/place_entity", methods=["POST"])
def edit_place_entity():
    """Place an NPC or PC into the campaign map YAML (edit mode persistence).

    Accepts either:
      - { npc_type: 'goblin', x, y } for NPCs
      - { entity_uid: 'some_uid', x, y } for player characters
    """
    denied = _require_edit_dm()
    if denied:
        return denied

    if not request.is_json:
        return jsonify({"success": False, "error": "Request must be JSON"}), 400

    data = request.get_json() or {}
    npc_type = data.get("npc_type")
    entity_uid = data.get("entity_uid")

    if not npc_type and not entity_uid:
        return jsonify({"success": False, "error": "npc_type or entity_uid is required"}), 400

    try:
        x = int(data["x"])
        y = int(data["y"])
    except (KeyError, TypeError, ValueError):
        return jsonify({"success": False, "error": "x and y coordinates are required"}), 400

    current_game = get_current_game()
    battle_map = current_game.get_map_for_user(session["username"])
    map_name = _resolve_edit_map_name(current_game, battle_map, data)
    target_map = _edit_map_object(current_game, map_name)

    if x < 0 or y < 0 or x >= target_map.size[0] or y >= target_map.size[1]:
        return jsonify(
            {
                "success": False,
                "error": f"Coordinates out of bounds for {map_name} ({target_map.size[0]}x{target_map.size[1]})",
            }
        ), 400

    try:
        if npc_type:
            placed = place_npc_in_map(
                current_game.game_session,
                map_name,
                npc_type=str(npc_type),
                x=x,
                y=y,
                overrides=data.get("overrides"),
            )
        elif entity_uid:
            placed = place_player_in_map(
                current_game.game_session,
                map_name,
                entity_uid=str(entity_uid),
                x=x,
                y=y,
                sheet=data.get("sheet"),
            )
        else:
            return jsonify({"success": False, "error": "npc_type or entity_uid is required"}), 400
    except (KeyError, ValueError) as exc:
        return jsonify({"success": False, "error": str(exc)}), 400
    except OSError as exc:
        return jsonify({"success": False, "error": f"Failed to write map YAML: {exc}"}), 500

    current_game.reload_map_by_name(map_name)
    from_map = (placed or {}).get("from_map")
    if from_map and from_map != map_name:
        try:
            current_game.reload_map_by_name(from_map)
        except Exception:
            pass
    get_socketio().emit("message", {"type": "refresh_map"})
    return jsonify({"success": True, "map": map_name, "placement": placed})


@edit_bp.route("/edit/terrain/place", methods=["POST"])
def edit_terrain_place():
    denied = _require_edit_dm()
    if denied:
        return denied

    if not request.is_json:
        return jsonify({"success": False, "error": "Request must be JSON"}), 400

    data = request.get_json() or {}
    object_type = data.get("object_type")
    if not object_type:
        return jsonify({"success": False, "error": "object_type is required"}), 400

    try:
        x = int(data["x"])
        y = int(data["y"])
    except (KeyError, TypeError, ValueError):
        return jsonify({"success": False, "error": "x and y coordinates are required"}), 400

    current_game = get_current_game()
    battle_map = current_game.get_map_for_user(session["username"])
    map_name = _resolve_edit_map_name(current_game, battle_map, data)
    target_map = _edit_map_object(current_game, map_name)

    if x < 0 or y < 0 or x >= target_map.size[0] or y >= target_map.size[1]:
        return jsonify(
            {
                "success": False,
                "error": f"Coordinates out of bounds for {map_name} ({target_map.size[0]}x{target_map.size[1]})",
            }
        ), 400

    try:
        placed = place_map_terrain(
            current_game.game_session,
            map_name,
            object_type=str(object_type),
            x=x,
            y=y,
        )
    except (KeyError, ValueError) as exc:
        return jsonify({"success": False, "error": str(exc)}), 400
    except OSError as exc:
        return jsonify({"success": False, "error": f"Failed to write map YAML: {exc}"}), 500

    if placed.get("placement_kind") != "object":
        apply_terrain_placement_to_live_map(target_map, current_game.game_session, map_name, placed)
    current_game.reload_map_by_name(map_name)
    get_socketio().emit("message", {"type": "refresh_map"})
    return jsonify({"success": True, "map": map_name, "placement": placed})


@edit_bp.route("/edit/map_graph", methods=["GET"])
def edit_map_graph_view():
    denied = _require_edit_dm()
    if denied:
        return denied

    current_game = get_current_game()
    battle_map = current_game.get_map_for_user(session["username"])
    graph = build_campaign_map_graph(
        current_game,
        current_map_name=battle_map.name if battle_map is not None else None,
    )
    return render_template(
        "map_graph.html",
        title="Map Connections",
        graph=graph,
        current_map=graph.get("current_map"),
    )


@edit_bp.route("/edit/map_graph/data", methods=["GET"])
def edit_map_graph_data():
    denied = _require_edit_dm()
    if denied:
        return denied

    current_game = get_current_game()
    battle_map = current_game.get_map_for_user(session["username"])
    graph = build_campaign_map_graph(
        current_game,
        current_map_name=battle_map.name if battle_map is not None else None,
    )
    return jsonify({"success": True, **graph})


@edit_bp.route("/edit/map_graph/layout", methods=["POST"])
def edit_map_graph_layout():
    denied = _require_edit_dm()
    if denied:
        return denied

    data = request.get_json(silent=True) or {}
    positions = data.get("positions") if isinstance(data, dict) else None
    if not isinstance(positions, dict):
        return jsonify({"success": False, "error": "positions must be an object"}), 400

    from webapp.blueprints.helpers.map_graph import save_map_graph_layout

    try:
        saved = save_map_graph_layout(get_current_game().game_session, positions)
    except OSError as exc:
        return jsonify({"success": False, "error": f"Failed to write map graph layout: {exc}"}), 500
    return jsonify({"success": True, "positions": saved})
