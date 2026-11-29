"""POST /action round-trip for Chain Lightning.

The caster is asked for ONE primary target (select_target num 1); the
leaping bolts (up to three, within 30 ft of the primary, nearest first)
are auto-selected by the engine, so both the 2D and 3D VTT clients can
complete the cast with a single click.
"""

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
from natural20.actions.spell_action import SpellAction  # noqa: E402
from natural20.battle import Battle  # noqa: E402
from natural20.die_roll import DieRoll  # noqa: E402
from natural20.event_manager import EventManager  # noqa: E402
from natural20.map import Map  # noqa: E402
from natural20.player_character import PlayerCharacter  # noqa: E402
from natural20.session import Session  # noqa: E402
from natural20.spell.extensions.save_check import SaveCheck  # noqa: E402


class TestChainLightningRoute(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.session = Session(root_path='tests/fixtures', event_manager=EventManager())

    def setUp(self):
        # Open 10x8 field so the 30-ft (6-square) jump ring around the
        # primary fits, with a decoy outside it.
        self.battle_map = Map(self.session, None, name='chain_route_test',
                              properties={'map': {'base': ['..........'
                                                           for _row in range(8)]}})
        self.battle = Battle(self.session, self.battle_map)
        self.wizard = PlayerCharacter(self.session, {
            'name': 'Zagyg', 'entity_uid': 'zagyg', 'race': 'human',
            'classes': {'wizard': 11}, 'level': 11,
            'max_hp': 60, 'hp': 60, 'hit_die': 'inherit',
            'ability': {'str': 8, 'dex': 14, 'con': 12, 'int': 18, 'wis': 12, 'cha': 10},
            'saving_throw_proficiencies': ['int', 'wis'],
            'prepared_spells': ['chain_lightning'],
            'spellbook': ['chain_lightning'],
            'equipped': ['dagger'], 'inventory': [{'type': 'dagger', 'qty': 1}],
            'token': ['W'], 'group': 'a',
        })
        self.session.register_entity(self.wizard)
        self.battle_map.add(self.wizard, 0, 0)
        self.battle.add(self.wizard, 'a', add_to_initiative=True)
        self.skeletons = {}
        for x, y in [(8, 6), (7, 6), (8, 4), (6, 5), (1, 4)]:
            npc = self.session.npc('skeleton', {'name': f'Skeleton {x},{y}'})
            self.battle_map.add(npc, x, y)
            self.battle.add(npc, 'b', add_to_initiative=True)
            self.skeletons[(x, y)] = npc
        self.battle.start()
        self.wizard.reset_turn(self.battle)
        self.wizard.spell_slots.setdefault('wizard', {})[6] = 1
        self.wizard.properties.setdefault('casted_level_spells', {})

        self.current_game = Mock()
        self.current_game.get_current_battle.return_value = self.battle
        self.current_game.get_entity_by_uid = lambda uid: (
            self.wizard if uid == self.wizard.entity_uid else None)
        self.current_game.get_map_for_entity.return_value = self.battle_map
        self.current_game.game_session = self.session
        self.current_game.canonical_map_entity.side_effect = lambda entity: entity
        self.committed = []

        def commit(_username, action, _pov):
            self.committed.append(action)
            return {'status': 'ok'}

        self.current_game.commit_and_update.side_effect = commit

    def _post(self, opts, target=None):
        client = app.test_client()
        with client.session_transaction() as sess:
            sess['username'] = 'dm'
        with patch('webapp.blueprints.battle.get_current_game', return_value=self.current_game), \
             patch('webapp.blueprints.battle.get_game_session', return_value=self.session), \
             patch('webapp.blueprints.battle.entities_controlled_by',
                   return_value=[self.wizard.entity_uid]):
            payload = {'id': self.wizard.entity_uid, 'action': 'SpellAction', 'opts': opts}
            if target is not None:
                payload['target'] = target
            response = client.post('/action', json=payload)
        return response.get_json()

    def test_route_asks_for_a_single_primary_target(self):
        payload = self._post({'spell': 'chain_lightning', 'at_level': 6,
                              'action_type': 'cast'})
        self.assertEqual(payload.get('type'), 'select_target', payload)
        self.assertEqual(payload.get('total_targets'), 1, payload)
        # Enemies are offered immediately (no broken 4-pick flow). Single
        # selection responses carry valid_targets (uid -> coords); the
        # target_hints list only appears for multi-pick flows.
        self.assertEqual(set(payload.get('valid_targets') or {}),
                         {npc.entity_uid for npc in self.skeletons.values()})
        self.assertEqual(self.committed, [])

    def test_single_target_click_casts_and_leaps_bolts(self):
        primary = self.skeletons[(8, 6)]
        payload = self._post({'spell': 'chain_lightning', 'at_level': 6,
                              'action_type': 'cast'},
                             target=primary.entity_uid)
        self.assertEqual(payload.get('status'), 'ok', payload)
        self.assertEqual(len(self.committed), 1)
        action = self.committed[0]
        self.assertIsInstance(action, SpellAction)

        with patch.object(SaveCheck, 'make') as mock_save, \
                patch.object(DieRoll, 'roll') as mock_roll:
            mock_save.return_value = Mock(passed=False, roll=Mock(result=lambda: 8))
            mock_roll.return_value = DieRoll([5] * 10, 0, 6)
            action.resolve(self.session, self.battle_map, {'battle': self.battle})

        hits = {id(e['target']) for e in action.result
                if isinstance(e, dict) and e.get('type') == 'spell_damage'}
        # Primary + the three creatures within 30 ft of it; the decoy at
        # (1,4) is 35 ft from the primary and is never bolted.
        self.assertEqual(hits, {id(self.skeletons[sq])
                                for sq in [(8, 6), (7, 6), (8, 4), (6, 5)]})
        self.assertNotIn(id(self.skeletons[(1, 4)]), hits)


if __name__ == '__main__':
    unittest.main()
