"""Parity of the /action known-target fast path with Battle.valid_targets_for.

The /action route validates a concrete attack target directly
(``_known_attack_target_valid``) instead of building the whole
``valid_targets_for`` list; both decisions must agree for every candidate.
"""

import os
import sys
import unittest

WEBAPP_DIR = os.path.join(os.path.dirname(__file__), '..', '..', 'webapp')
if WEBAPP_DIR not in sys.path:
    sys.path.insert(0, WEBAPP_DIR)

template_root = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..', 'templates'))
os.environ.setdefault('TEMPLATE_DIR', template_root)

from natural20.actions.attack_action import AttackAction  # noqa: E402
from natural20.battle import Battle  # noqa: E402
from natural20.event_manager import EventManager  # noqa: E402
from natural20.map import Map  # noqa: E402
from natural20.player_character import PlayerCharacter  # noqa: E402
from natural20.session import Session  # noqa: E402

from webapp.blueprints.battle import _known_attack_target_valid  # noqa: E402


class KnownAttackTargetParity(unittest.TestCase):
    def setUp(self):
        self.session = Session(root_path='tests/fixtures', event_manager=EventManager())
        self.battle_map = Map(self.session, 'tests/fixtures/battle_sim.yml')
        self.battle = Battle(self.session, self.battle_map)

        self.fighter = PlayerCharacter.load(self.session, 'high_elf_fighter.yml')
        self.ally = PlayerCharacter.load(self.session, 'high_elf_fighter.yml')
        self.goblin = self.session.npc('goblin', {'name': 'Gruk'})
        self.far_goblin = self.session.npc('goblin', {'name': 'Snark'})

        self.battle.add(self.fighter, 'a', position=(1, 1), token='F')
        self.battle.add(self.ally, 'a', position=(0, 1), token='A')
        self.battle.add(self.goblin, 'b', position=(2, 1), token='g')
        self.battle.add(self.far_goblin, 'b', position=(5, 5), token='G')
        for e in (self.fighter, self.ally, self.goblin, self.far_goblin):
            e.reset_turn(self.battle)
        self.battle.start()
        self.battle.set_current_turn(self.fighter)

        self.weapon = next(
            item for item in self.fighter.properties.get('equipped', [])
            if (self.session.load_weapon(item) or {}).get('type') == 'melee_attack'
        )
        self.action = AttackAction(self.session, self.fighter, 'attack')
        self.action.using = self.weapon

    def _parity(self, candidate):
        in_list = candidate in self.battle.valid_targets_for(
            self.fighter, self.action, include_objects=True)
        direct = _known_attack_target_valid(self.fighter, self.action, candidate, self.battle)
        self.assertEqual(direct, in_list,
                         f'parity mismatch for {candidate}')
        return in_list

    def test_adjacent_enemy_is_valid(self):
        self.assertTrue(self._parity(self.goblin))

    def test_self_is_invalid(self):
        self.assertFalse(self._parity(self.fighter))

    def test_ally_is_invalid_for_attack(self):
        self.assertFalse(self._parity(self.ally))

    def test_out_of_range_enemy_is_invalid(self):
        self.assertFalse(self._parity(self.far_goblin))

    def test_unseen_enemy_is_invalid(self):
        self.goblin.statuses.append('invisible')
        self.assertFalse(self._parity(self.goblin))

    def test_dead_enemy_is_invalid(self):
        self.goblin.make_dead()
        self.assertFalse(self._parity(self.goblin))

    def test_longbow_reaches_the_far_goblin(self):
        longbow_action = AttackAction(self.session, self.fighter, 'attack')
        longbow_action.using = 'longbow'
        in_list = self.far_goblin in self.battle.valid_targets_for(
            self.fighter, longbow_action, include_objects=True)
        direct = _known_attack_target_valid(self.fighter, longbow_action,
                                            self.far_goblin, self.battle)
        self.assertEqual(direct, in_list)


if __name__ == '__main__':
    unittest.main()
