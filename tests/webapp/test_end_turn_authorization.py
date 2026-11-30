"""POST /end_turn authorization and single-shot turn transitions.

Ending a turn advances initiative, so the request must be tied to the combatant
whose turn it is. Previously any logged-in player could post /end_turn (or just
click the stale button a few times while the turn dock re-rendered) and burn
through every other combatant's turns, one click at a time.
"""

import os
import sys
import threading
import unittest
from unittest.mock import MagicMock, patch

WEBAPP_DIR = os.path.join(os.path.dirname(__file__), '..', '..', 'webapp')
if WEBAPP_DIR not in sys.path:
    sys.path.insert(0, WEBAPP_DIR)

template_root = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..', 'templates'))
os.environ.setdefault('TEMPLATE_DIR', template_root)

from webapp.app import app  # noqa: E402
from webapp.utils import GameManagement  # noqa: E402


class _Entity:
    """Small stand-in for a battle entity (has the bits controller_of reads)."""

    def __init__(self, uid, label=None):
        self.entity_uid = uid
        self.owner = None
        self._label = label or uid.replace('-', ' ').title()

    def label(self):
        return self._label


def _game(battle, controllers=None):
    """A GameManagement with real turn-transition bookkeeping, no campaign."""
    entities = [_Entity('pc-1'), _Entity('pc-2'), _Entity('npc-dragon')]
    gm = GameManagement.__new__(GameManagement)
    gm.logger = MagicMock()
    gm.socketio = MagicMock()
    gm.battle = battle
    gm.dm_turn_hold = None
    gm.waiting_for_reaction = False
    gm.waiting_for_user = False
    gm.end_turn_state = False
    gm.game_state_lock = threading.RLock()
    gm._game_loop_task_guard = threading.Lock()
    gm._game_loop_task_running = False
    gm._game_loop_task_token = 0
    gm._game_loop_task_started = 0.0
    gm._turn_transition_in_flight = False
    gm.get_current_battle = MagicMock(return_value=battle)
    gm.get_entity_by_uid = MagicMock(
        side_effect=lambda uid: next((e for e in entities if e.entity_uid == uid), None)
    )
    gm.push_end_of_turn_animations = MagicMock()
    gm.begin_legendary_phase = MagicMock(return_value=False)
    gm.advance_legendary_phase = MagicMock()
    gm.end_current_battle = MagicMock()
    # Scheduling really claims the loop task slot, so a second click while the
    # loop is advancing turns is rejected by the transition guard.
    gm.schedule_continue_game_loop = MagicMock(side_effect=gm._try_begin_game_loop_task)
    return gm


def _battle(current, legendary_phase=None):
    battle = MagicMock()
    battle.legendary_phase = legendary_phase
    battle.current_turn.return_value = current
    battle.current_turn_index = 0
    battle.battle_ends.return_value = False
    return battle


CONTROLLERS = [
    {'entity_uid': 'pc-1', 'controllers': ['alice']},
    {'entity_uid': 'pc-2', 'controllers': ['bob']},
    {'entity_uid': 'npc-dragon', 'controllers': ['bob']},
]

LOGINS = [
    {'name': 'alice', 'role': ['player']},
    {'name': 'bob', 'role': ['player']},
    {'name': 'dm', 'role': ['dm']},
]


def _client(username):
    client = app.test_client()
    with client.session_transaction() as sess:
        sess['username'] = username
    return client


class TestEndTurnAuthorization(unittest.TestCase):
    def _post_end_turn(self, username, game):
        with patch('webapp.blueprints.battle.get_current_game', return_value=game), \
                patch('webapp.blueprints.helpers.template_globals.get_controllers',
                      return_value=CONTROLLERS), \
                patch('webapp.blueprints.helpers.auth_utils.get_logins', return_value=LOGINS):
            return _client(username).post('/end_turn', json={})

    def test_other_player_cannot_end_someone_elses_turn(self):
        """Bob clicking End Turn on Alice's turn changes nothing."""
        battle = _battle(_Entity('pc-1'))
        game = _game(battle)

        resp = self._post_end_turn('bob', game)

        self.assertEqual(resp.status_code, 403)
        self.assertEqual(resp.get_json()['status'], 'error')
        self.assertIn("pc 1's turn", resp.get_json()['message'].lower())
        battle.end_turn.assert_not_called()
        battle.next_turn.assert_not_called()

    def test_controlling_player_ends_their_own_turn(self):
        battle = _battle(_Entity('pc-1'))
        game = _game(battle)

        resp = self._post_end_turn('alice', game)

        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.get_json()['status'], 'ok')
        battle.end_turn.assert_called_once()
        battle.next_turn.assert_called_once()
        game.schedule_continue_game_loop.assert_called_once()
        # The transition slot is released for the next legitimate turn.
        self.assertFalse(game._turn_transition_in_flight)

    def test_repeat_clicks_cannot_skip_several_turns(self):
        """The double-click / slow-network retry case: one transition only."""
        battle = _battle(_Entity('pc-1'))
        game = _game(battle)

        first = self._post_end_turn('alice', game)
        second = self._post_end_turn('alice', game)

        self.assertEqual(first.status_code, 200)
        self.assertEqual(second.status_code, 409)
        self.assertIn('ending', second.get_json()['message'].lower())
        battle.end_turn.assert_called_once()
        battle.next_turn.assert_called_once()
        self.assertFalse(game._turn_transition_in_flight)

    def test_dm_may_end_any_turn(self):
        battle = _battle(_Entity('pc-1'))
        game = _game(battle)

        resp = self._post_end_turn('dm', game)

        self.assertEqual(resp.status_code, 200)
        battle.end_turn.assert_called_once()

    def test_no_battle_returns_409_instead_of_failing(self):
        game = _game(_battle(_Entity('pc-1')))
        game.get_current_battle = MagicMock(return_value=None)

        resp = self._post_end_turn('alice', game)

        self.assertEqual(resp.status_code, 409)

    def test_other_player_cannot_close_a_legendary_action(self):
        battle = _battle(_Entity('pc-1'), legendary_phase='npc-dragon')
        game = _game(battle)

        resp = self._post_end_turn('alice', game)

        self.assertEqual(resp.status_code, 409)
        game.advance_legendary_phase.assert_not_called()

    def test_legendary_controller_closes_the_window(self):
        battle = _battle(_Entity('pc-1'), legendary_phase='npc-dragon')
        game = _game(battle)

        resp = self._post_end_turn('bob', game)

        self.assertEqual(resp.status_code, 200)
        game.advance_legendary_phase.assert_called_once()


class TestNextTurnIsDmOnly(unittest.TestCase):
    def _post_next_turn(self, username, game):
        with patch('webapp.blueprints.battle.get_current_game', return_value=game), \
                patch('webapp.blueprints.helpers.auth_utils.get_logins', return_value=LOGINS):
            return _client(username).post('/next_turn', json={})

    def test_player_cannot_force_the_next_turn(self):
        battle = _battle(_Entity('pc-1'))
        game = _game(battle)

        resp = self._post_next_turn('alice', game)

        self.assertEqual(resp.status_code, 403)
        battle.next_turn.assert_not_called()

    def test_dm_can(self):
        battle = _battle(_Entity('pc-1'))
        game = _game(battle)

        resp = self._post_next_turn('dm', game)

        self.assertEqual(resp.status_code, 200)


if __name__ == '__main__':
    unittest.main()
