"""Regression tests for POST /action attack targeting."""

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


class TestAttackActionRoute(unittest.TestCase):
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
        self.current_game.get_entity_by_uid = lambda uid: {
            self.fighter.entity_uid: self.fighter,
            self.wolf.entity_uid: self.wolf,
        }.get(uid)
        self.current_game.get_map_for_entity.return_value = self.battle_map
        self.current_game.commit_and_update.return_value = {'status': 'ok'}
        self.current_game.game_session = self.session
        self.current_game.canonical_map_entity.side_effect = lambda entity: entity

    def test_attack_with_coords_uses_entity_at_fallback(self):
        """AttackAction must not IndexError when entities_at is empty but a token exists."""
        client = app.test_client()
        wx, wy = self.battle_map.position_of(self.wolf)

        with client.session_transaction() as sess:
            sess['username'] = 'dm'

        with patch('webapp.blueprints.battle.get_current_game', return_value=self.current_game), \
             patch('webapp.blueprints.battle.get_game_session', return_value=self.session), \
             patch('webapp.blueprints.battle.entities_controlled_by', return_value=[self.fighter.entity_uid]):
            with patch.object(self.battle_map, 'entities_at', return_value=[]):
                response = client.post(
                    '/action',
                    json={
                        'id': self.fighter.entity_uid,
                        'action': 'AttackAction',
                        'opts': {'using': 'rapier', 'action_type': 'attack'},
                        'target': {'x': wx, 'y': wy},
                    },
                )

        self.assertEqual(response.status_code, 200)
        self.current_game.commit_and_update.assert_called_once()
        payload = response.get_json()
        self.assertNotEqual(payload.get('status'), 'error')

    def test_attack_applies_knock_unconscious_opt(self):
        captured = []

        def capture(_username, action, _pov):
            captured.append(action)
            return {'status': 'ok'}

        self.current_game.commit_and_update.side_effect = capture
        client = app.test_client()
        wx, wy = self.battle_map.position_of(self.wolf)

        with client.session_transaction() as sess:
            sess['username'] = 'dm'

        with patch('webapp.blueprints.battle.get_current_game', return_value=self.current_game), \
             patch('webapp.blueprints.battle.get_game_session', return_value=self.session), \
             patch('webapp.blueprints.battle.entities_controlled_by', return_value=[self.fighter.entity_uid]):
            response = client.post(
                '/action',
                json={
                    'id': self.fighter.entity_uid,
                    'action': 'AttackAction',
                    'opts': {
                        'using': 'rapier',
                        'action_type': 'attack',
                        'knock_unconscious': True,
                    },
                    'target': {'x': wx, 'y': wy},
                },
            )

        self.assertEqual(response.status_code, 200)
        self.assertTrue(captured)
        self.assertTrue(captured[0].knock_unconscious)

    def test_spiritual_weapon_attack_keeps_its_linked_action(self):
        from natural20.actions.attack_action import LinkedAttackAction
        from natural20.spell.objects.spiritual_weapon import SpiritualWeapon

        weapon = SpiritualWeapon(self.session, self.fighter, 'spiritual_weapon', '', {})
        self.battle_map.place((0, 1), weapon)
        weapon.reset_turn(self.battle)
        self.battle.set_current_turn(self.fighter)
        self.fighter.reset_turn(self.battle)
        self.current_game.get_entity_by_uid = lambda uid: {
            weapon.entity_uid: weapon,
            self.fighter.entity_uid: self.fighter,
            self.wolf.entity_uid: self.wolf,
        }.get(uid)
        offered = next(a for a in weapon.available_actions(self.session, self.battle)
                       if isinstance(a, LinkedAttackAction))
        client = app.test_client()
        with client.session_transaction() as sess:
            sess['username'] = 'dm'

        with patch('webapp.blueprints.battle.get_current_game', return_value=self.current_game), \
             patch('webapp.blueprints.battle.get_game_session', return_value=self.session), \
             patch('webapp.blueprints.battle.entities_controlled_by', return_value=[weapon.entity_uid]):
            response = client.post('/action', json={
                'id': weapon.entity_uid,
                'action': type(offered).__name__,
                'opts': {'npc_action': offered.npc_action, 'action_type': offered.action_type},
                'target': {'x': 1, 'y': 0},
            })

        self.assertEqual(response.status_code, 200)
        self.current_game.commit_and_update.assert_called_once()
        submitted = self.current_game.commit_and_update.call_args.args[1]
        self.assertIsInstance(submitted, LinkedAttackAction)
        self.assertTrue(submitted.as_bonus_action)
        self.assertFalse(submitted.second_hand())
        self.assertIs(submitted.target, self.wolf)
        from natural20.die_roll import DieRoll
        submitted.attack_roll = DieRoll([1], 0, 20)
        self.battle.action(submitted)
        self.battle.commit(submitted)
        self.assertEqual(self.fighter.total_bonus_actions(self.battle), 0)
        self.assertEqual(self.fighter.total_actions(self.battle), 1)

    def test_two_weapon_attack_stays_an_off_hand_attack(self):
        from natural20.actions.attack_action import TwoWeaponAttackAction
        from webapp.blueprints.helpers.action_utils import attack_from_options
        original = TwoWeaponAttackAction(self.session, self.fighter, 'two_weapon_attack')
        original.using = 'dagger'
        original.thrown = True
        submitted = attack_from_options(self.session, self.fighter, type(original).__name__, original.to_h())
        self.assertIsInstance(submitted, TwoWeaponAttackAction)
        self.assertTrue(submitted.second_hand())
        self.assertEqual(submitted.to_h(), original.to_h())

    def test_attack_stows_the_weapon_named_by_the_button(self):
        # SRD 5.2.1 p. 177. The sword and shield fill the fighter's hands.
        # The carried spear makes the stow attack available.
        self.fighter.properties['equipped'] = ['rapier', 'shield', 'leather_armor']
        self.fighter.add_item('spear')
        self.battle.set_current_turn(self.fighter)
        self.fighter.reset_turn(self.battle)
        offered = next(a for a in self.fighter.available_actions(self.session, self.battle, auto_target=False)
                       if getattr(a, 'stow_after', None) == 'rapier')
        client = app.test_client()
        with client.session_transaction() as sess:
            sess['username'] = 'dm'

        with patch('webapp.blueprints.battle.get_current_game', return_value=self.current_game), \
             patch('webapp.blueprints.battle.get_game_session', return_value=self.session), \
             patch('webapp.blueprints.battle.entities_controlled_by', return_value=[self.fighter.entity_uid]):
            response = client.post('/action', json={
                'id': self.fighter.entity_uid,
                'action': type(offered).__name__,
                'opts': offered.to_h(),
                'target': {'x': 1, 'y': 0},
            })

        self.assertEqual(response.status_code, 200)
        self.current_game.commit_and_update.assert_called_once()
        submitted = self.current_game.commit_and_update.call_args.args[1]
        self.assertEqual(submitted.stow_after, 'rapier')
        self.battle.action(submitted)
        self.battle.commit(submitted)
        self.assertNotIn('rapier', self.fighter.properties['equipped'])
        self.assertEqual(self.fighter.item_count('rapier'), 1)


if __name__ == '__main__':
    unittest.main()
