"""Unit tests for the map.html simple-tile fast path (helpers/tile_markup)."""

import os
import sys
import unittest

WEBAPP_DIR = os.path.join(os.path.dirname(__file__), '..', '..', 'webapp')
if WEBAPP_DIR not in sys.path:
    sys.path.insert(0, WEBAPP_DIR)

template_root = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..', 'templates'))
os.environ.setdefault('TEMPLATE_DIR', template_root)

from webapp.blueprints.helpers.tile_markup import premark_simple_tiles  # noqa: E402


def _plain_tile(x=1, y=2, **over):
    tile = {
        'x': x, 'y': y, 'id': '', 'light': 1.0, 'terrain_tooltip': '',
        'line_of_sight': True, 'difficult': False, 'blocked': False,
        'door': False, 'elevation_ft': 0.0, 'conversation_languages': [],
        'has_darkvision': False, 'darkvision_color': '', 'opacity': 0.0,
        'objects': [], 'ground_items': [], 'name': '',
    }
    tile.update(over)
    return tile


class TileMarkupFastPath(unittest.TestCase):
    def test_plain_tile_is_marked(self):
        tile = _plain_tile()
        marked = premark_simple_tiles([[[tile]]], 50)
        self.assertEqual(marked, 1)
        self.assertIn('class="tile"', tile['_markup'])
        self.assertIn('data-coords-x="1"', tile['_markup'])
        self.assertIn('data-coords-y="2"', tile['_markup'])
        self.assertIn('style="top: 150px; left: 100px; width: 50px; height: 50px;"',
                      tile['_markup'])
        self.assertIn('brightness-overlay', tile['_markup'])
        self.assertIn('floating-text-bar', tile['_markup'])
        self.assertNotIn('fog-of-war', tile['_markup'])

    def test_fog_tile_includes_fog_overlay(self):
        tile = _plain_tile(line_of_sight=False)
        premark_simple_tiles([[[tile]]], 50)
        self.assertIn('fog-of-war', tile['_markup'])

    def test_special_tiles_keep_the_jinja_path(self):
        cases = {
            'under_overlay': _plain_tile(under_overlay=True),
            'peek_through': _plain_tile(peek_through=True),
            'detect_magic_sense': _plain_tile(detect_magic_sense=True),
            'magical_darkness': _plain_tile(magical_darkness=True),
            'objects': _plain_tile(objects=[{'id': 'x'}]),
            'ground_items': _plain_tile(ground_items=['potion.png']),
            'magical_auras': _plain_tile(magical_auras=[{'school': 'evocation'}]),
            'unseen_presence': _plain_tile(unseen_presence={'kind': 'auditory'}),
            'quick_interact': _plain_tile(quick_interact=[{'kind': 'attack'}]),
            'pov_self_quick_interact': _plain_tile(pov_self_quick_interact=[{}]),
            'elevation_edges': _plain_tile(elevation_edges=2),
            'entity': _plain_tile(entity='token.png'),
            'entity_none': _plain_tile(entity=None),
        }
        grid = [list(cases.values())]
        marked = premark_simple_tiles([grid], 50)
        self.assertEqual(marked, 0)
        for name, tile in cases.items():
            self.assertNotIn('_markup', tile, name)

    def test_door_tile_skipped_only_when_highlighting(self):
        tile_on = _plain_tile(door=True)
        self.assertEqual(premark_simple_tiles([[[tile_on]]], 50, highlight_doors=True), 0)
        tile_off = _plain_tile(door=True)
        self.assertEqual(premark_simple_tiles([[[tile_off]]], 50, highlight_doors=False), 1)

    def test_markup_is_safe_and_escapes_values(self):
        tile = _plain_tile(name='<b>Gruk</b>', id='uid-1')
        premark_simple_tiles([[[tile]]], 50)
        markup = tile['_markup']
        self.assertNotIn('<b>', markup)
        self.assertIn('&lt;b&gt;Gruk&lt;/b&gt;', markup)

    def test_optional_attributes(self):
        tile = _plain_tile(world_x=12.5, world_y=3.5, stack_layer_map='upper',
                           ramp=True, elevation_ft=5.0)
        premark_simple_tiles([[[tile]]], 50)
        markup = tile['_markup']
        self.assertIn('data-world-x="12.5"', markup)
        self.assertIn('data-world-y="3.5"', markup)
        self.assertIn('data-stack-layer-map="upper"', markup)
        self.assertIn('data-ramp="True"', markup)
        self.assertIn('data-elevation="5.0"', markup)


if __name__ == '__main__':
    unittest.main()
