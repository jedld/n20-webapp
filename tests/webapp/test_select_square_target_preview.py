"""GET /target hover previews for point-mode select_square spells.

Darkness asks for a point, and its select_square step declares
``preview_radius`` so the VTT highlights the spell's own round (Euclidean)
sphere footprint while aiming — not the old default 2x2 block. A plain
select_square with no size/slow-style) previews just the clicked 1x1 point.
"""

import json
import os
import sys
import unittest
from unittest.mock import Mock, patch

WEBAPP_DIR = os.path.join(os.path.dirname(__file__), '..', '..', 'webapp')
if WEBAPP_DIR not in sys.path:
    sys.path.insert(0, WEBAPP_DIR)

template_root = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..', 'templates'))
os.environ.setdefault('TEMPLATE_DIR', template_root)

from webapp.app import app  # noqa: E402
from natural20.battle import Battle  # noqa: E402
from natural20.event_manager import EventManager  # noqa: E402
from natural20.map import Map  # noqa: E402
from natural20.player_character import PlayerCharacter  # noqa: E402
from natural20.session import Session  # noqa: E402


class TestSelectSquareTargetPreview(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.session = Session(root_path='tests/fixtures', event_manager=EventManager())

    def setUp(self):
        self.battle_map = Map(self.session, 'battle_sim')  # 6x7 grid
        self.battle = Battle(self.session, self.battle_map)
        self.wizard = PlayerCharacter(self.session, {
            'name': 'Crysania', 'entity_uid': 'crysania', 'race': 'human',
            'classes': {'wizard': 5}, 'level': 5,
            'max_hp': 40, 'hp': 40, 'hit_die': 'inherit',
            'ability': {'str': 8, 'dex': 14, 'con': 12, 'int': 16, 'wis': 12, 'cha': 10},
            'saving_throw_proficiencies': ['int', 'wis'],
            'prepared_spells': ['darkness', 'slow'],
            'spellbook': ['darkness', 'slow'],
            'equipped': ['dagger'], 'inventory': [{'type': 'dagger', 'qty': 1}],
            'token': ['W'], 'group': 'a',
        })
        self.session.register_entity(self.wizard)
        self.battle_map.add(self.wizard, 1, 1)

        self.current_game = Mock()
        self.current_game.get_current_battle.return_value = None
        self.current_game.get_entity_by_uid = lambda uid: (
            self.wizard if uid == self.wizard.entity_uid else None)
        self.current_game.get_map_for_entity.return_value = self.battle_map
        self.current_game.get_map_for_user.return_value = self.battle_map
        self.current_game.game_session = self.session
        self.current_game.canonical_map_entity.side_effect = lambda entity: entity

    def _target(self, opts, x, y):
        client = app.test_client()
        with client.session_transaction() as sess:
            sess['username'] = 'dm'
        payload = json.dumps({
            'id': self.wizard.entity_uid,
            'x': x, 'y': y,
            'action_info': 'SpellAction',
            'opts': opts,
        })
        with patch('webapp.blueprints.battle.get_current_game', return_value=self.current_game), \
             patch('webapp.blueprints.battle.get_game_session', return_value=self.session):
            response = client.get('/target', query_string={'payload': payload})
        return response.get_json()

    @staticmethod
    def _disc(cx, cy, radius_sq):
        """Exact expected preview: Euclidean disc clipped to the 6x7 grid."""
        return {(cx + dx, cy + dy)
                for dx in range(-9, 10) for dy in range(-9, 10)
                if dx * dx + dy * dy <= radius_sq
                and 0 <= cx + dx < 6 and 0 <= cy + dy < 7}

    def test_darkness_point_previews_round_sphere(self):
        data = self._target({'spell': 'darkness', 'at_level': 2,
                             'action_type': 'cast', 'choice': 'point'}, 3, 3)
        self.assertTrue(data.get('valid_target'), data)
        squares = {tuple(s) for s in data.get('target_squares') or []}
        # Euclidean disc of radius 3 squares (15 ft), round shape clipped to
        # the map edge — the same footprint the cast then blacks out.
        self.assertEqual(squares, self._disc(3, 3, 9))
        self.assertIn((5, 3), squares)     # east edge (2 squares out)
        self.assertNotIn((0, 0), squares)  # diagonal corner outside (18 > 9)

    def test_darkness_preview_stays_15ft_at_higher_slot(self):
        # Darkness has no higher-level version: even when the slot resolution
        # bumps to a 3rd-level slot, the preview disc stays 15 ft.
        data = self._target({'spell': 'darkness', 'at_level': 3,
                             'action_type': 'cast', 'choice': 'point'}, 3, 3)
        self.assertTrue(data.get('valid_target'), data)
        squares = {tuple(s) for s in data.get('target_squares') or []}
        self.assertEqual(squares, self._disc(3, 3, 9))

    def test_plain_select_square_previews_single_point(self):
        # Slow uses a bare select_square (no size): the cursor is a 1x1
        # point, not the old 2x2 SE block.
        data = self._target({'spell': 'slow', 'at_level': 3,
                             'action_type': 'cast'}, 3, 3)
        squares = [tuple(s) for s in data.get('target_squares') or []]
        self.assertEqual(squares, [(3, 3)])


if __name__ == '__main__':
    unittest.main()
