"""GET /reaction_step and POST /reaction_step/skip — the VTT prompt routes
for reaction step windows (Mantle of Inspiration, natural20/utils/reaction_steps)."""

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


class _FakeBattle:
    """Duck-typed battle with one combatant holding a step window."""

    def __init__(self, entity, state):
        self.entities = {entity: state}
        self._by_uid = {state_uid(entity): entity}

    def entity_state_for(self, entity):
        return self.entities.get(entity)

    def entity_by_uid(self, uid):
        return self._by_uid.get(uid)


def state_uid(entity):
    return entity.entity_uid


def _fake_entity(uid='ally-1', name='Ally'):
    entity = Mock()
    entity.entity_uid = uid
    entity.name = name
    entity.token_image.return_value = 'ally.webp'
    entity.speed.return_value = 30
    return entity


class TestReactionStepRoutes(unittest.TestCase):
    def setUp(self):
        self.entity = _fake_entity()
        self.state = {'reaction': 1,
                      'reaction_step': {'kind': 'mantle_step', 'feet': 30,
                                        'source_uid': 'bard-1'}}
        self.battle = _FakeBattle(self.entity, self.state)
        self.current_game = Mock()
        self.current_game.get_current_battle.return_value = self.battle
        self.current_game.get_entity_by_uid.return_value = self.entity

    def _client(self):
        client = app.test_client()
        with client.session_transaction() as sess:
            sess['username'] = 'dm'
        return client

    def test_get_prompt_renders_for_windowed_creature(self):
        with patch('webapp.blueprints.battle.get_current_game', return_value=self.current_game):
            resp = self._client().get('/reaction_step')
        self.assertEqual(resp.status_code, 200)
        body = resp.data.decode()
        self.assertIn('reaction-step-prompt', body)
        self.assertIn(self.entity.entity_uid, body)
        self.assertIn('30 ft', body)

    def test_get_prompt_empty_when_no_window(self):
        self.state.pop('reaction_step')
        with patch('webapp.blueprints.battle.get_current_game', return_value=self.current_game):
            resp = self._client().get('/reaction_step')
        self.assertEqual(resp.data, b'')

    def test_get_prompt_empty_without_battle(self):
        self.current_game.get_current_battle.return_value = None
        with patch('webapp.blueprints.battle.get_current_game', return_value=self.current_game):
            resp = self._client().get('/reaction_step')
        self.assertEqual(resp.data, b'')

    def test_skip_closes_the_window(self):
        with patch('webapp.blueprints.battle.get_current_game', return_value=self.current_game):
            resp = self._client().post('/reaction_step/skip',
                                       json={'entity_uid': self.entity.entity_uid})
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.get_json().get('status'), 'ok')
        self.assertNotIn('reaction_step', self.state)

    def test_skip_without_window_is_rejected(self):
        self.state.pop('reaction_step')
        with patch('webapp.blueprints.battle.get_current_game', return_value=self.current_game):
            resp = self._client().post('/reaction_step/skip',
                                       json={'entity_uid': self.entity.entity_uid})
        self.assertEqual(resp.status_code, 409)

    def test_get_prompt_silent_while_async_offer_pending(self):
        """A pending reaction_step prompt (GET/POST /reaction owns the UI):
        the passive GET /reaction_step must not double-prompt."""
        handler = Mock()
        handler.reaction_type = 'reaction_step'
        self.current_game.waiting_for_reaction = [self.entity, handler, None, []]
        with patch('webapp.blueprints.battle.get_current_game', return_value=self.current_game):
            resp = self._client().get('/reaction_step')
        self.assertEqual(resp.data, b'')

    def test_reaction_step_move_helper_builds_step_action(self):
        """POST /reaction reaction=step-move builds the flagged step move."""
        import json
        from webapp.blueprints.battle import _reaction_step_move
        with patch('webapp.blueprints.battle.get_game_session', return_value=Mock()):
            move = _reaction_step_move(self.entity,
                                       json.dumps([[5, 2], [4, 2], [3, 2]]))
        self.assertIsNotNone(move)
        self.assertTrue(move.reaction_move)
        self.assertTrue(move.ignore_opportunity_attacks)
        self.assertTrue(move.as_reaction)
        self.assertEqual(move.move_path, [[5, 2], [4, 2], [3, 2]])

    def test_reaction_step_move_helper_rejects_bad_paths(self):
        from webapp.blueprints.battle import _reaction_step_move
        for bad in (None, '', 'not json', '[[1]]', '[[1,2]]', '[[x,y],[1,2]]'):
            self.assertIsNone(_reaction_step_move(self.entity, bad))


if __name__ == '__main__':
    unittest.main()
