"""Tests for action bar rendering and batch loading."""

import os
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

import yaml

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


class TestActionBarRoutes(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.session = Session(root_path='tests/fixtures', event_manager=EventManager())

    def setUp(self):
        self.battle_map = Map(self.session, 'battle_sim')
        self.battle = Battle(self.session, self.battle_map)
        self.fighter = PlayerCharacter.load(self.session, 'high_elf_fighter.yml')
        self.wolf = self.session.npc('wolf')
        self.battle.add(self.fighter, 'a', position='spawn_point_1')
        self.battle.add(self.wolf, 'b', position='spawn_point_2')
        self.battle_map.move_to(self.fighter, 0, 0, self.battle)
        self.battle_map.move_to(self.wolf, 1, 0, self.battle)
        self.battle.start()

        self.current_game = Mock()
        self.current_game.get_current_battle.return_value = self.battle
        self.current_game.get_map_for_user.return_value = self.battle_map
        self.current_game.get_entity_by_uid = lambda uid: {
            self.fighter.entity_uid: self.fighter,
            self.wolf.entity_uid: self.wolf,
        }.get(uid)
        self.current_game.get_map_for_entity.return_value = self.battle_map

    def test_actions_batch_returns_sections_for_multiple_entities(self):
        client = app.test_client()
        with client.session_transaction() as sess:
            sess['username'] = 'dm'

        with patch('webapp.blueprints.helpers.action_bar.get_current_game', return_value=self.current_game), \
             patch('webapp.blueprints.helpers.action_bar.get_game_session', return_value=self.session), \
             patch('webapp.blueprints.helpers.action_bar.entity_owners', return_value=['dm']):
            response = client.get(
                '/actions/batch',
                query_string={
                    'ids': f'{self.fighter.entity_uid},{self.wolf.entity_uid}',
                },
            )

        self.assertEqual(response.status_code, 200)
        payload = response.get_json()
        self.assertIn('sections', payload)
        self.assertEqual(len(payload['sections']), 2)
        for section in payload['sections']:
            self.assertIn('id', section)
            self.assertTrue(section.get('html') or section.get('error'))

    def test_actions_helper_computes_interact_and_other_actions_once(self):
        from webapp.blueprints.helpers.action_bar import _action_template_context

        with patch.object(self.fighter, 'available_actions', wraps=self.fighter.available_actions) as available_actions:
            _action_template_context(self.fighter, self.battle, self.battle_map, is_dm=True)
            self.assertEqual(available_actions.call_count, 2)
            interact_call = available_actions.call_args_list[0].kwargs
            other_call = available_actions.call_args_list[1].kwargs
            self.assertTrue(interact_call.get('interact_only'))
            self.assertTrue(other_call.get('except_interact'))

    def test_action_template_context_skips_spells_for_ground_objects(self):
        from natural20.item_library.common import Ground
        from webapp.blueprints.helpers.action_bar import _action_template_context

        ground = Ground(self.session, self.battle_map, {
            'name': 'loot_pile',
            'entity_uid': 'ground-loot-1',
            'type': 'ground',
        })

        with patch('webapp.blueprints.helpers.action_bar.get_game_session', return_value=self.session):
            ctx = _action_template_context(ground, None, self.battle_map, is_dm=True)

        self.assertEqual(ctx['castable_spells_by_level'], {})
        self.assertEqual(ctx['spell_tab_groups'], [])

    def test_action_template_context_handles_null_inventory_objects(self):
        from natural20.item_library.door_object import DoorObject
        from webapp.blueprints.helpers.action_bar import _action_template_context

        door = DoorObject(self.session, self.battle_map, {
            'name': 'tavern_suite_door',
            'entity_uid': 'tavern_suite_door',
            'type': 'door',
        })

        with patch('webapp.blueprints.helpers.action_bar.get_game_session', return_value=self.session):
            ctx = _action_template_context(door, None, self.battle_map, is_dm=True)

        self.assertEqual(ctx['usable_items'], [])

    def test_actions_batch_handles_null_inventory_objects(self):
        from natural20.item_library.door_object import DoorObject

        door = DoorObject(self.session, self.battle_map, {
            'name': 'tavern_suite_door',
            'entity_uid': 'tavern_suite_door',
            'type': 'door',
        })

        current_game = Mock()
        current_game.get_current_battle.return_value = None
        current_game.get_map_for_user.return_value = self.battle_map
        current_game.get_entity_by_uid = lambda uid: door if uid == 'tavern_suite_door' else None
        current_game.get_map_for_entity.return_value = self.battle_map

        client = app.test_client()
        with client.session_transaction() as sess:
            sess['username'] = 'dm'

        with patch('webapp.blueprints.helpers.action_bar.get_current_game', return_value=current_game), \
             patch('webapp.blueprints.helpers.action_bar.get_game_session', return_value=self.session), \
             patch('webapp.blueprints.helpers.action_bar.entity_owners', return_value=['dm']):
            response = client.get(
                '/actions/batch',
                query_string={'ids': 'tavern_suite_door'},
            )

        self.assertEqual(response.status_code, 200)
        payload = response.get_json()
        self.assertEqual(len(payload['sections']), 1)
        self.assertTrue(payload['sections'][0].get('html'))

    def test_fighter_action_bar_includes_knockout_toggle(self):
        from webapp.blueprints.helpers.action_bar import _action_template_context

        self.battle.set_current_turn(self.fighter)
        self.fighter.reset_turn(self.battle)

        with patch('webapp.blueprints.helpers.action_bar.get_game_session', return_value=self.session):
            ctx = _action_template_context(self.fighter, self.battle, self.battle_map, is_dm=True)

        self.assertTrue(
            ctx['has_melee_knockout'],
            'expected a melee attack eligible for knockout on the fighter action bar',
        )

        client = app.test_client()
        with client.session_transaction() as sess:
            sess['username'] = 'dm'

        with patch('webapp.blueprints.helpers.action_bar.get_current_game', return_value=self.current_game), \
             patch('webapp.blueprints.helpers.action_bar.get_game_session', return_value=self.session), \
             patch('webapp.blueprints.helpers.action_bar.entity_owners', return_value=['dm']):
            response = client.get(
                '/actions/batch',
                query_string={'ids': self.fighter.entity_uid},
            )

        self.assertEqual(response.status_code, 200)
        html = response.get_json()['sections'][0]['html']
        self.assertIn('knockout-toggle', html)
        self.assertIn('data-can-knock-unconscious="1"', html)

    def test_action_buttons_show_labels_without_changing_action_payloads(self):
        self.battle.set_current_turn(self.fighter)
        self.fighter.reset_turn(self.battle)
        client = app.test_client()
        with client.session_transaction() as sess:
            sess['username'] = 'dm'

        with patch('webapp.blueprints.helpers.action_bar.get_current_game', return_value=self.current_game), \
             patch('webapp.blueprints.helpers.action_bar.get_game_session', return_value=self.session), \
             patch('webapp.blueprints.helpers.action_bar.entity_owners', return_value=['dm']):
            response = client.get('/actions/batch', query_string={'ids': self.fighter.entity_uid})

        self.assertEqual(response.status_code, 200)
        html = response.get_json()['sections'][0]['html']
        self.assertRegex(
            html,
            r"data-action-type=\"AttackAction\"[\s\S]*?data-action-opts='[^']+'"
            r'[\s\S]*?</button>\s*<span class="action-bar-action-label"'
            r' aria-hidden="true">[^<]+</span>',
        )

    def test_item_and_spell_icons_have_visible_fallbacks(self):
        from flask import render_template

        with app.test_request_context():
            item_html = render_template(
                '_usable_item_buttons.html',
                usable_items=[{'name': 'potion', 'label': 'Healing Potion', 'image': 'potion'}],
                use_item_action=Mock(),
                item_descriptor=lambda item: 'item-key',
                entity=self.fighter,
            )
            spell_html = render_template(
                '_spell_tab.html',
                entity=self.fighter,
                entity_x=0,
                entity_y=0,
                spell_descriptor=lambda name, level: f'{name}:{level}',
                spell_tab_groups=[{
                    'level': 0, 'label': 'Cantrips', 'slots': [],
                    'spells': [{
                        'name': 'light', 'label': 'Light', 'base_level': 0,
                        'cast_options': [{'at_level': 0, 'label': 'Cantrip'}],
                    }],
                }],
            )

        for html, label in ((item_html, 'Healing Potion'), (spell_html, 'Light')):
            self.assertIn("this.nextElementSibling.style.display='flex'", html)
            self.assertIn(f'<span class="action-image-fallback">{label}</span>', html)
        self.assertIn('<span class="action-bar-action-label" aria-hidden="true">Healing Potion</span>', item_html)
        self.assertRegex(
            spell_html,
            r'<div class="action-bar-action-wrap action-bar-action-cell"[\s\S]*?'
            r'<div class="action-bar-spell-card-label" aria-hidden="true">Light</div>'
            r'[\s\S]*?class="action-bar-pin-btn"',
        )

    def test_action_bar_preferences_persist_to_character_profile(self):
        from pathlib import Path

        client = app.test_client()
        with client.session_transaction() as sess:
            sess['username'] = 'dm'

        with tempfile.TemporaryDirectory() as temp_dir:
            profile_path = Path(temp_dir) / 'fighter.yml'
            profile_path.write_text(
                yaml.safe_dump({
                    'entity_uid': self.fighter.entity_uid,
                    'name': self.fighter.name,
                    'action_bar': {'favorites': ['old_action']},
                }),
                encoding='utf-8',
            )
            config = {
                'favorites': ['attack:longsword'],
                'button_order': {'common': ['attack:longsword']},
                'tab_order': ['common', 'actions'],
            }
            with patch('webapp.blueprints.helpers.action_bar.get_current_game', return_value=self.current_game), \
                 patch('webapp.blueprints.navigation.get_current_game', return_value=self.current_game), \
                 patch('webapp.blueprints.navigation.controller_of', return_value=True), \
                 patch('webapp.blueprints.navigation._action_bar_profile_path', return_value=profile_path):
                response = client.post(
                    '/action-bar/preferences',
                    json={'entity_uid': self.fighter.entity_uid, 'action_bar': config},
                )

            self.assertEqual(response.status_code, 200)
            saved = yaml.safe_load(profile_path.read_text(encoding='utf-8'))
            self.assertEqual(saved['action_bar']['favorites'], config['favorites'])
            self.assertEqual(saved['action_bar']['button_order'], config['button_order'])
            self.assertEqual(self.fighter.properties['action_bar'], saved['action_bar'])

    def test_instruct_button_renders_in_tab_nav_row(self):
        """Instruct sits in the tab row (like Common/All/Spells), not inside
        the Common panel: it stays visible on every tab and is never clipped
        by the collapsed bar when a full combat action list fills Common."""
        client = app.test_client()
        with client.session_transaction() as sess:
            sess['username'] = 'dm'

        fake_provider = Mock()
        with patch('webapp.blueprints.helpers.action_bar.get_current_game', return_value=self.current_game), \
             patch('webapp.blueprints.helpers.action_bar.get_game_session', return_value=self.session), \
             patch('webapp.blueprints.helpers.action_bar.entity_owners', return_value=['dm']), \
             patch('webapp.blueprints.helpers.instruction_follow.instruction_decision_provider',
                   return_value=fake_provider):
            response = client.get(
                '/actions/batch',
                query_string={'ids': self.fighter.entity_uid},
            )

        self.assertEqual(response.status_code, 200)
        html = response.get_json()['sections'][0]['html']
        self.assertIn('action-instruction', html)
        # The button must appear inside <nav class="action-bar-tab-nav">,
        # i.e. before the first tab panel opens.
        nav_at = html.find('action-bar-tab-nav')
        btn_at = html.find('class="action-instruction"')
        first_panel_at = html.find('<section class="action-bar-tab-panel"')
        self.assertGreater(nav_at, -1)
        self.assertGreater(btn_at, nav_at)
        self.assertLess(btn_at, first_panel_at)


if __name__ == '__main__':
    unittest.main()
