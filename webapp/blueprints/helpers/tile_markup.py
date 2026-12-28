"""Fast-path pre-rendered tile markup for the ``map.html`` tile grid.

``JsonRenderer`` already computes every display field per square; for the
majority of tiles (plain floor: no objects, entities, markers, elevation
edges or highlight flags) the per-tile Jinja loop in ``map.html`` only
echoes those fields back.  Pre-rendering those tiles with Python string
formatting is an order of magnitude cheaper than evaluating the Jinja
conditionals per tile (a 40x30 map spent ~640 ms in Jinja per ``/update``),
and ``map.html`` then just echoes ``tile['_markup']`` when present.

Eligibility is deliberately conservative: anything special (objects,
entities, fog overlays beyond ``fog-of-war``, magical darkness, auras,
unseen-presence markers, elevation edge overlays, peek-through /
detect-magic / door-highlight classes, quick-interact hooks) keeps the
full Jinja path.
"""

from markupsafe import Markup, escape as _escape


def _is_simple_tile(tile, highlight_doors):
    """True when ``_markup`` below reproduces the full Jinja branch."""
    if tile.get('under_overlay'):
        return False
    if tile.get('detect_magic_sense') or tile.get('peek_through'):
        return False
    if highlight_doors and tile.get('door') and tile.get('line_of_sight'):
        return False
    if tile.get('magical_darkness'):
        return False
    if tile.get('objects') or tile.get('ground_items'):
        return False
    if tile.get('magical_auras') or tile.get('unseen_presence'):
        return False
    if tile.get('quick_interact') or tile.get('pov_self_quick_interact'):
        return False
    if tile.get('elevation_edges'):
        # Edge overlay / elevation badge markup — keep the Jinja path.
        return False
    if 'entity' in tile:
        # Matches ``{% if tile['entity'] is undefined %}``: any tile that
        # carries an entity key takes the entity branch in the template.
        return False
    return True


def _simple_tile_markup(tile, tile_size_px):
    """Full ``<div class="tile">`` for a tile that passes _is_simple_tile.

    Missing keys render like Jinja's default ``Undefined`` (empty string).
    """
    esc = _escape
    top = tile['y'] * tile_size_px + tile_size_px
    left = tile['x'] * tile_size_px + tile_size_px
    out = [
        '<div class="tile"',
        f' data-light="{tile.get("light", "")}"',
        f' data-tooltip="{tile.get("terrain_tooltip", "")}"',
        f' data-coords-x="{tile.get("x", "")}"',
        f' data-coords-y="{tile.get("y", "")}"',
    ]
    world_x = tile.get('world_x')
    if world_x is not None:
        out.append(f' data-world-x="{esc(world_x)}"')
    world_y = tile.get('world_y')
    if world_y is not None:
        out.append(f' data-world-y="{esc(world_y)}"')
    stack_layer_map = tile.get('stack_layer_map')
    if stack_layer_map:
        out.append(f' data-stack-layer-map="{esc(stack_layer_map)}"')
    if tile.get('stack_overlay_entity'):
        out.append(' data-stack-overlay-entity="1"')
    out.extend([
        f' data-coords-id="{esc(tile.get("id", ""))}"',
        f' data-difficult="{tile.get("difficult", "")}"',
        f' data-blocked="{tile.get("blocked", False)}"',
        f' data-door="{tile.get("door", False)}"',
        f' data-elevation="{tile.get("elevation_ft", 0)}"',
    ])
    if tile.get('ramp'):
        out.append(' data-ramp="True"')
    out.extend([
        f' data-conversation-languages="{tile.get("conversation_languages", "")}"',
        f' data-darkvision="{tile.get("has_darkvision", "")}"',
        f' data-darkvision-color="{tile.get("darkvision_color", "")}"',
        f' style="top: {top}px; left: {left}px;'
        f' width: {tile_size_px}px; height: {tile_size_px}px;">',
    ])
    if not tile.get('line_of_sight'):
        out.append(
            f'<div class="fog-of-war" style="width: {tile_size_px}px;'
            f' height: {tile_size_px}px;"></div>'
        )
    out.append(
        f'<div class="brightness-overlay" style="opacity: {tile.get("opacity", "")};"></div>'
    )
    out.append(
        '<div style="position: relative;">'
        f'<div style="width: {tile_size_px}px; height: {tile_size_px}px;"></div>'
        '<div class="popover-menu" style="display: none;">'
        '<ul><li>Info</li></ul></div>'
        '<div class="floating-text-bar" '
        'style="background-color: white; color: black;">'
        f'{esc(tile.get("name", ""))}</div></div>'
    )
    out.append('</div>')
    return Markup(''.join(out))


def premark_simple_tiles(tile_layers, tile_size_px, highlight_doors=False):
    """Annotate eligible tiles with ``_markup`` in place.

    ``tile_layers`` is the ``tiles`` list handed to ``map.html`` (a list of
    layer grids, each a list of rows of tile dicts). Mutates the tile dicts
    only; callers pass the render output, never engine-owned state.
    """
    marked = 0
    for grid in tile_layers or []:
        for row in grid or []:
            for tile in row or []:
                if _is_simple_tile(tile, highlight_doors):
                    tile['_markup'] = _simple_tile_markup(tile, tile_size_px)
                    marked += 1
    return marked
