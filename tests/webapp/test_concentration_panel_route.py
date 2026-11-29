"""Concentration panel round-trips for GET /actions and POST /action.

When the action bar opens for an entity that is concentrating, the rendered
fragment carries a `concentration-panel` dock on the right showing the spell
label plus a Dismiss button (`DropConcentrationAction`). The button posts
through the generic /action path with opts.action_type=drop_concentration;
applying the committed action clears the caster's concentration and removes
the spell's map object (Darkness point mode here).
"""

import os
import sys
import unittest
from contextlib import ExitStack
from unittest.mock import Mock, patch

WEBAPP_DIR = os.path.join(os.path.dirname(__file__), '..', '..', 'webapp')
if WEBAPP_DIR not in sys.path:
    sys.path.insert(0, WEBAPP_DIR)

template_root = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..', 'templates'))
os.environ.setdefault('TEMPLATE_DIR', template_root)

from webapp.app import app  # noqa: E402
from natural20.actions.drop_concentration_action import DropConcentrationAction  # noqa: E402
from natural20.actions.spell_action import SpellAction  # noqa: E402
from natural20.battle import Battle  # noqa: E402
from natural20.event_manager import EventManager  # noqa: E402
from natural20.map import Map  # noqa: E402
from natural20.player_character import PlayerCharacter  # noqa: E402
from natural20.session import Session  # noqa: E402
from natural20.spell.objects.darkness import Darkness  # noqa: E402


class TestConcentrationPanelRoute(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.session = Session(root_path='tests/fixtures', event_manager=EventManager())

    def setUp(self):
        self.battle_map = Map(self.session, 'battle_sim')
        self.battle = Battle(self.session, self.battle_map)
        self.wizard = PlayerCharacter(self.session, {
            'name': 'Crysania', 'entity_uid': 'crysania', 'race': 'human',
            'classes': {'wizard': 5}, 'level': 5,
            'max_hp': 40, 'hp': 40, 'hit_die': 'inherit',
            'ability': {'str': 8, 'dex': 14, 'con': 12, 'int': 16, 'wis': 12, 'cha': 10},
            'saving_throw_proficiencies': ['int', 'wis'],
            'prepared_spells': ['darkness'],
            'spellbook': ['darkness'],
            'equipped': ['dagger'], 'inventory': [{'type': 'dagger', 'qty': 1}],
            'token': ['W'], 'group': 'a',
        })
        self.session.register_entity(self.wizard)
        self.battle_map.add(self.wizard, 1, 1)
        self.battle.add(self.wizard, 'a', add_to_initiative=True)
        self.battle.start()
        self.wizard.reset_turn(self.battle)
        self.wizard.spell_slots.setdefault('wizard', {})[2] = 1
        self.wizard.properties.setdefault('casted_level_spells', {})

        self.current_game = Mock()
        self.current_game.get_current_battle.return_value = self.battle
        self.current_game.get_entity_by_uid = lambda uid: (
            self.wizard if uid == self.wizard.entity_uid else None)
        self.current_game.get_map_for_entity.return_value = self.battle_map
        self.current_game.get_map_for_user.return_value = self.battle_map
        self.current_game.game_session = self.session
        self.current_game.canonical_map_entity.side_effect = lambda entity: entity
        self.committed = []

        def commit(_username, action, _pov):
            self.committed.append(action)
            return {'status': 'ok'}

        self.current_game.commit_and_update.side_effect = commit

    def _cast_darkness(self):
        """Real engine cast so the concentration + Darkness object are real."""
        action = (
            SpellAction.build(self.session, self.wizard)
            ['next'](['darkness', 1])
            ['next']('point')
            ['next']((4, 4))
        )
        action.at_level = 2
        self.battle.action(action)
        self.battle.commit(action)
        self.assertIsNotNone(self.wizard.current_concentration())

    def _enter_patches(self, stack):
        stack.enter_context(patch('webapp.blueprints.battle.get_current_game',
                                  return_value=self.current_game))
        stack.enter_context(patch('webapp.blueprints.battle.get_game_session',
                                  return_value=self.session))
        stack.enter_context(patch('webapp.blueprints.helpers.action_bar.get_current_game',
                                  return_value=self.current_game))
        stack.enter_context(patch('webapp.blueprints.helpers.action_bar.get_game_session',
                                  return_value=self.session))
        stack.enter_context(patch('webapp.blueprints.helpers.auth_utils.roles_for_username',
                                  return_value=['dm']))

    def _get_actions_html(self):
        client = app.test_client()
        with client.session_transaction() as sess:
            sess['username'] = 'dm'
            sess['role'] = ['dm']
        with ExitStack() as stack:
            self._enter_patches(stack)
            response = client.get('/actions', query_string={'id': self.wizard.entity_uid})
        return response

    def test_panel_shown_when_concentrating(self):
        self._cast_darkness()
        response = self._get_actions_html()
        self.assertEqual(response.status_code, 200)
        html = response.data.decode()
        self.assertIn('concentration-panel', html)
        self.assertIn('DropConcentrationAction', html)
        self.assertIn('Darkness', html)

    def test_panel_hidden_without_concentration(self):
        self.assertIsNone(self.wizard.current_concentration())
        response = self._get_actions_html()
        self.assertEqual(response.status_code, 200)
        html = response.data.decode()
        self.assertNotIn('concentration-panel', html)
        self.assertNotIn('DropConcentrationAction', html)

    def test_dismiss_button_posts_and_clears_concentration(self):
        self._cast_darkness()
        darkness_objects = [e for e in self.battle_map.entities if isinstance(e, Darkness)]
        self.assertEqual(len(darkness_objects), 1)

        client = app.test_client()
        with client.session_transaction() as sess:
            sess['username'] = 'dm'
            sess['role'] = ['dm']
        with ExitStack() as stack:
            self._enter_patches(stack)
            response = client.post('/action', json={
                'id': self.wizard.entity_uid,
                'action': 'DropConcentrationAction',
                'opts': {'action_type': 'drop_concentration'},
            })
        payload = response.get_json()
        self.assertEqual(payload.get('status'), 'ok', payload)
        self.assertEqual(len(self.committed), 1)
        action = self.committed[0]
        self.assertIsInstance(action, DropConcentrationAction)

        # Commit is mocked in these route tests; resolve + apply the action
        # the way Battle.commit would, and check the concentration is gone.
        action.resolve(self.session, self.battle_map, {'battle': self.battle})
        item = next(item for item in action.result
                    if isinstance(item, dict) and item.get('type') == 'drop_concentration')
        DropConcentrationAction.apply(self.battle, item, self.session)
        self.assertIsNone(self.wizard.current_concentration())
        self.assertEqual(
            [e for e in self.battle_map.entities if isinstance(e, Darkness)], [])

    def test_can_gate_follows_concentration_state(self):
        self.assertFalse(DropConcentrationAction.can(self.wizard, self.battle))
        self._cast_darkness()
        self.assertTrue(DropConcentrationAction.can(self.wizard, self.battle))


if __name__ == '__main__':
    unittest.main()
