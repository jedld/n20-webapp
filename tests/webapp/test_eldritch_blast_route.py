"""POST /action round-trip for Eldritch Blast with Repelling Blast.

Issue #34 Q4: with the invocation the cast opens with a push-choice menu
(Push 10 ft / Push 5 ft / No push) before the targets, and the chosen value
rides on the action as ``push_choice_ft``. The falsy 0 ("No push") must
survive the route's ``choice is not None`` gate instead of re-asking.
"""

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import yaml

WEBAPP_DIR = os.path.join(os.path.dirname(__file__), '..', '..', 'webapp')
if WEBAPP_DIR not in sys.path:
    sys.path.insert(0, WEBAPP_DIR)

template_root = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..', 'templates'))
os.environ.setdefault('TEMPLATE_DIR', template_root)

from webapp.app import app  # noqa: E402
from natural20.actions.spell_action import SpellAction  # noqa: E402
from natural20.battle import Battle  # noqa: E402
from natural20.die_roll import DieRoll  # noqa: E402
from natural20.event_manager import EventManager  # noqa: E402
from natural20.map import Map  # noqa: E402
from natural20.player_character import PlayerCharacter  # noqa: E402
from natural20.session import Session  # noqa: E402


class TestEldritchBlastRoute(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # A temporary 5e-2024 campaign: the warlock overlay carries the
        # cantrip_riders (agonizing_blast damage, repelling_blast push).
        tmp = Path(tempfile.mkdtemp())
        (tmp / 'maps').mkdir(exist_ok=True)
        rows = ['.' * 16 for _ in range(16)]
        (tmp / 'maps' / 'field.yml').write_text(yaml.safe_dump({
            'name': 'Field', 'description': 'open field',
            'map': {'illumination': 1.0, 'base': rows, 'meta': rows},
            'legend': {}}))
        (tmp / 'game.yml').write_text(yaml.safe_dump({
            'name': 'EB Route Fixture', 'ruleset': '5e-2024',
            'starting_map': 'maps/field'}))
        (tmp / 'index.json').write_text(json.dumps({
            'tile_size': 70, 'title': 't', 'logins': [],
            'default_controllers': [], 'expansion_packs': {}}))
        cls.session = Session(root_path=str(tmp), event_manager=EventManager())

    def setUp(self):
        self.battle_map = Map(self.session, 'maps/field')
        self.battle = Battle(self.session, self.battle_map)
        self.warlock = PlayerCharacter(self.session, {
            'name': 'Vaios', 'entity_uid': 'vaios', 'race': 'human',
            'classes': {'warlock': 11}, 'level': 11,
            'max_hp': 70, 'hp': 70, 'hit_die': 'inherit',
            'ability': {'str': 8, 'dex': 14, 'con': 14, 'int': 10, 'wis': 10, 'cha': 20},
            'saving_throw_proficiencies': ['wis', 'cha'],
            'eldritch_invocations': ['agonizing_blast', 'repelling_blast'],
            'cantrips': ['eldritch_blast'],
            'token': ['W'], 'group': 'a',
        })
        self.session.register_entity(self.warlock)
        self.battle_map.add(self.warlock, 2, 5)
        self.battle.add(self.warlock, 'a', add_to_initiative=True)
        # One sturdy goblin so all three beams land and push in sequence.
        self.goblin = self.session.npc('goblin', {'name': 'Fodder'})
        self.goblin.attributes['hp'] = 100
        self.battle_map.add(self.goblin, 6, 5)
        self.battle.add(self.goblin, 'b', add_to_initiative=True)
        self.battle.start(combat_order=[self.warlock, self.goblin])
        self.warlock.reset_turn(self.battle)
        self.goblin.reset_turn(self.battle)

        self.current_game = Mock()
        self.current_game.get_current_battle.return_value = self.battle
        self.current_game.get_entity_by_uid = lambda uid: (
            self.warlock if uid == self.warlock.entity_uid else None)
        self.current_game.get_map_for_entity.return_value = self.battle_map
        self.current_game.game_session = self.session
        self.current_game.canonical_map_entity.side_effect = lambda entity: entity
        self.committed = []

        def commit(_username, action, _pov):
            self.committed.append(action)
            return {'status': 'ok'}

        self.current_game.commit_and_update.side_effect = commit

    def _post(self, choice=None, target=None):
        client = app.test_client()
        with client.session_transaction() as sess:
            sess['username'] = 'dm'
        with patch('webapp.blueprints.battle.get_current_game', return_value=self.current_game), \
             patch('webapp.blueprints.battle.get_game_session', return_value=self.session), \
             patch('webapp.blueprints.battle.entities_controlled_by',
                   return_value=[self.warlock.entity_uid]):
            payload = {'id': self.warlock.entity_uid, 'action': 'SpellAction',
                       'opts': {'spell': 'eldritch_blast', 'at_level': 0,
                                'action_type': 'cast'}}
            if choice is not None:
                payload['choice'] = choice
            if target is not None:
                payload['target'] = target
            response = client.post('/action', json=payload)
        return response.get_json()

    def _resolve_and_commit(self, action):
        with patch.object(PlayerCharacter, 'ranged_spell_attack',
                          lambda self, battle=None, props=None,
                          advantage=False, disadvantage=False: DieRoll.roll('30')):
            action.resolve(self.session, self.battle_map, {'battle': self.battle})
        self.battle.commit(action)

    def test_cast_opens_with_the_push_menu(self):
        payload = self._post()
        self.assertEqual(payload.get('type'), 'select_choice', payload)
        param = payload['param'][0]
        self.assertEqual(param['type'], 'select_choice')
        self.assertEqual(param['choices'],
                         [['Push 10 ft', 10], ['Push 5 ft', 5], ['No push', 0]])
        self.assertEqual(self.committed, [])

    def test_no_push_choice_moves_to_target_selection(self):
        # The client posts the menu answer at the top level (jQuery turns
        # data-choice="0" into the number 0); 0 must count as an answer.
        payload = self._post(choice=0)
        self.assertEqual(payload.get('type'), 'select_target', payload)
        # Level 11 warlock: three beams to aim.
        self.assertEqual(payload.get('total_targets'), 3, payload)
        self.assertEqual(set(payload.get('valid_targets') or {}),
                         {self.goblin.entity_uid})

    def test_choice_zero_commits_without_push(self):
        payload = self._post(choice=0, target=[self.goblin.entity_uid])
        self.assertEqual(payload.get('status'), 'ok', payload)
        self.assertEqual(len(self.committed), 1)
        action = self.committed[0]
        self.assertIsInstance(action, SpellAction)
        self.assertEqual(action.push_choice_ft, 0)

        self._resolve_and_commit(action)

        pushes = [r for r in action.result
                  if isinstance(r, dict) and r.get('type') == 'cantrip_push']
        self.assertEqual(pushes, [])
        # The goblin keeps its square.
        self.assertEqual(list(self.battle_map.position_of(self.goblin)), [6, 5])

    def test_full_push_choice_shoves_each_beam(self):
        payload = self._post(choice=10, target=[self.goblin.entity_uid])
        self.assertEqual(payload.get('status'), 'ok', payload)
        action = self.committed[0]
        self.assertEqual(action.push_choice_ft, 10)

        self._resolve_and_commit(action)

        pushes = [r for r in action.result
                  if isinstance(r, dict) and r.get('type') == 'cantrip_push']
        # Three beams, each carrying the invocation's full 10 ft.
        self.assertEqual(len(pushes), 3)
        self.assertTrue(all(p['distance'] == 10 for p in pushes))
        # 10 ft = 2 squares per beam, away from the warlock to the west.
        self.assertEqual(list(self.battle_map.position_of(self.goblin)), [12, 5])

    def test_half_push_choice_shoves_one_square_per_beam(self):
        payload = self._post(choice=5, target=[self.goblin.entity_uid])
        self.assertEqual(payload.get('status'), 'ok', payload)
        action = self.committed[0]
        self.assertEqual(action.push_choice_ft, 5)

        self._resolve_and_commit(action)

        pushes = [r for r in action.result
                  if isinstance(r, dict) and r.get('type') == 'cantrip_push']
        self.assertEqual(len(pushes), 3)
        self.assertTrue(all(p['distance'] == 5 for p in pushes))
        # 5 ft = 1 square per beam.
        self.assertEqual(list(self.battle_map.position_of(self.goblin)), [9, 5])


if __name__ == '__main__':
    unittest.main()