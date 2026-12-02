"""GET /reaction and POST /end_turn around pending async reaction windows.

A 500 from GET /reaction left the reaction modal unrendered while combat
waited forever for an input nobody was ever shown (End Turn "does nothing").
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


class TestReactionEndpoint(unittest.TestCase):
    def setUp(self):
        self.current_game = Mock()
        self.current_game.get_current_battle.return_value = None
        self.current_game.dm_turn_hold = None
        self.current_game.waiting_for_reaction = False
        self.current_game.waiting_for_reaction_input.return_value = False

    def _client(self):
        client = app.test_client()
        with client.session_transaction() as sess:
            sess['username'] = 'dm'
        return client

    def test_get_reaction_without_pending_returns_empty_200(self):
        with patch('webapp.blueprints.battle.get_current_game', return_value=self.current_game):
            resp = self._client().get('/reaction')
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.data, b'')

    def test_get_reaction_with_stale_bool_marker_returns_empty_200(self):
        # clear_reaction_input leaves a truthy-cleared False marker behind in
        # some flows; indexing it used to raise TypeError.
        self.current_game.waiting_for_reaction_input.return_value = True
        with patch('webapp.blueprints.battle.get_current_game', return_value=self.current_game):
            resp = self._client().get('/reaction')
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.data, b'')

    def test_end_turn_rejected_while_reaction_pending(self):
        self.current_game.waiting_for_reaction = [Mock(), Mock(), None, []]
        with patch('webapp.blueprints.battle.get_current_game', return_value=self.current_game):
            resp = self._client().post('/end_turn', json={})
        self.assertEqual(resp.status_code, 409)
        payload = resp.get_json()
        self.assertEqual(payload.get('status'), 'error')
        self.assertIn('reaction', payload.get('message', '').lower())

    def test_post_reaction_chains_next_simultaneous_prompt(self):
        """Answering one prompt while the replay re-raises the next keeps
        combat parked on the FIRST re-raised prompt and broadcasts it, so
        the client queue shows prompt #2 without a page refresh."""
        from natural20.action import AsyncReactionHandler

        game = Mock()
        battle = Mock()
        game.get_current_battle.return_value = battle
        game.game_state_lock = __import__('threading').RLock()

        first_entity = Mock()
        first_entity.entity_uid = 'npc-first'
        triggered_action = Mock()
        triggered_action.uid = 'act-move'
        handler = AsyncReactionHandler(first_entity, iter([]), triggered_action,
                                       'opportunity_attack')
        game.waiting_for_reaction = [first_entity, handler, handler.resolve(), []]
        game.waiting_for_reaction_input.return_value = game.waiting_for_reaction

        # The replay of the triggering action raises the second defender's
        # opportunity attack (both were provoked by the same move).
        second_entity = Mock()
        second_entity.entity_uid = 'npc-second'
        second_oa = Mock()
        second_oa.uid = 'oa-second'
        second_handler = AsyncReactionHandler(
            second_entity,
            iter([(battle, second_entity, [second_oa])]),
            triggered_action,
            'opportunity_attack',
        )
        battle.action.side_effect = second_handler

        socketio = Mock()
        with patch('webapp.blueprints.battle.get_current_game', return_value=game), \
                patch('webapp.blueprints.battle.get_socketio', return_value=socketio):
            resp = self._client().post('/reaction', data={'reaction': 'no-reaction'})

        self.assertEqual(resp.status_code, 200)
        # The queue parked on the second prompt, not the answered first.
        self.assertIsInstance(game.waiting_for_reaction, list)
        self.assertEqual(game.waiting_for_reaction[0].entity_uid, 'npc-second')
        emits = [c.args[1] for c in socketio.emit.call_args_list]
        reaction_emits = [m for m in emits if m.get('type') == 'reaction']
        self.assertEqual(len(reaction_emits), 1)
        self.assertEqual(reaction_emits[0]['message']['id'], 'npc-second')

    def test_post_reaction_replay_without_new_prompt_broadcasts_dismiss(self):
        """If answering a prompt resolves the action with no further window,
        every client is told to drop the stale prompt (otherwise viewers
        keep an unanswerable modal over the map)."""
        from natural20.action import AsyncReactionHandler

        game = Mock()
        battle = Mock()
        game.get_current_battle.return_value = battle
        game.game_state_lock = __import__('threading').RLock()

        entity = Mock()
        entity.entity_uid = 'npc-a'
        triggered_action = Mock()
        triggered_action.uid = 'act-move'
        handler = AsyncReactionHandler(entity, iter([]), triggered_action,
                                       'opportunity_attack')
        game.waiting_for_reaction = [entity, handler, handler.resolve(), []]
        game.waiting_for_reaction_input.return_value = game.waiting_for_reaction

        socketio = Mock()
        with patch('webapp.blueprints.battle.get_current_game', return_value=game), \
                patch('webapp.blueprints.battle.get_socketio', return_value=socketio):
            resp = self._client().post('/reaction', data={'reaction': 'no-reaction'})

        self.assertEqual(resp.status_code, 200)
        game.clear_reaction_input.assert_called_once()
        game.schedule_after_reaction.assert_called_once()
        emits = [c.args[1] for c in socketio.emit.call_args_list]
        self.assertIn('dismiss_reaction', [m.get('type') for m in emits])


if __name__ == '__main__':
    unittest.main()
