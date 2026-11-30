"""Takeback HTTP endpoints (webapp.blueprints.undo_bp).

Covers authorization (DM-only history/last/to; the current combatant's
player may rewind their own turn), busy guards (game loop, reaction
window, legendary phase), the ``no_anchor`` refusal when the journal
evicted the turn boundary, and the socket refresh emitted after an undo.
The journal used here is the real ``natural20.undo`` one over real
journal containers, so the restore path is exercised end to end.
"""

from __future__ import annotations

import threading

import pytest
from flask import Flask

from natural20 import undo as journal
from webapp.blueprints import undo_bp as undo_mod


def _battle(current_uid='pc-1', started=True, turn_seq=4):
    class _Entity:
        entity_uid = current_uid
        name = 'Hero'

    entity = _Entity()

    class _Battle:
        def __init__(self):
            self.started = started
            self.turn_seq = turn_seq
            self.current_turn_index = 0
            self.legendary_phase = None
            self.resynced = 0
            self.round = 1

        def current_turn(self):
            return entity if self.started else None

        def resync_turn_dice(self):
            self.resynced += 1

    return _Battle(), entity


def _game(battle, *, running=False, reaction=False):
    emits = []

    class _Game:
        def __init__(self):
            self.waiting_for_reaction = reaction
            self.waiting_for_bardic_inspiration = False

        def get_current_battle(self):
            return battle

        def is_game_loop_running(self):
            return running

        def bump_render_epoch(self):
            pass

    socketio = type('SO', (), {'emit': lambda self, *a, **k: emits.append(a)})()
    game = _Game()
    game._emits = emits
    return game, socketio


def _client(monkeypatch, *, role=('dm',), username='dm', game=None,
            battle=None, controller_ok=True):
    battle = battle or _battle()[0]
    game, socketio = _game(battle) if game is None else (game[0], game[1])
    monkeypatch.setattr(undo_mod, 'get_current_game', lambda: game)
    monkeypatch.setattr(undo_mod, 'get_socketio', lambda: socketio)
    monkeypatch.setattr(undo_mod, 'user_role', lambda: list(role))
    monkeypatch.setattr(undo_mod, 'controller_of',
                        lambda uid, user: controller_ok)
    app = Flask(__name__)
    app.secret_key = 'test'
    app.register_blueprint(undo_mod.undo_bp)
    client = app.test_client()
    with client.session_transaction() as sess:
        sess['username'] = username
    return client, game, battle, socketio


def setup_function(_):
    journal.get_journal().clear()


def test_status_and_history_are_dm_only(monkeypatch):
    client, *_ = _client(monkeypatch, role=('player',), username='alice')
    assert client.get('/undo/status').status_code == 403
    assert client.get('/undo/history').status_code == 403

    client, *_ = _client(monkeypatch)
    status = client.get('/undo/status').get_json()
    assert status['enabled'] is True and status['limit'] == journal.DEFAULT_LIMIT
    hist = client.get('/undo/history').get_json()
    assert hist['history'] == []


def test_undo_turn_by_the_current_player_rewinds_the_turn(monkeypatch):
    battle, entity = _battle()
    client, game, battle, socketio = _client(
        monkeypatch, role=('player',), username='alice', battle=battle)

    # Open the real turn boundary, then a mutation after it.
    state = journal.JDict({'hp': 10})
    token = ('turn', id(battle), battle.turn_seq)
    with journal.transaction(kind='turn_boundary', label='start_turn',
                             token=token, battle=battle, force=True):
        pass
    with journal.transaction(kind='action', label='attack',
                             token=('action', 'a1')):
        state['hp'] = 3

    resp = client.post('/undo/turn')
    assert resp.status_code == 200
    body = resp.get_json()
    assert body['status'] == 'ok'
    assert state['hp'] == 10                 # world restored
    assert battle.resynced == 1              # dice stream re-seeded
    kinds = [m[0] for m in game._emits] if hasattr(game, '_emits') else []
    messages = [m[1]['type'] for m in game._emits]
    assert 'undo_applied' in messages
    assert 'refresh_map' in messages

    # A second rewind is a no-op (anchor still stands, nothing after it).
    resp = client.post('/undo/turn')
    assert resp.status_code == 200
    assert resp.get_json()['undone'] == []


def test_undo_turn_refused_for_other_players(monkeypatch):
    battle, _ = _battle()
    client, *_ = _client(monkeypatch, role=('player',), username='mallory',
                         battle=battle, controller_ok=False)
    token = ('turn', id(battle), battle.turn_seq)
    with journal.transaction(kind='turn_boundary', token=token,
                             battle=battle, force=True):
        pass
    resp = client.post('/undo/turn')
    assert resp.status_code == 403


def test_undo_turn_busy_guards(monkeypatch):
    # Game loop running
    battle, _ = _battle()
    game, socketio = _game(battle, running=True)
    client, *_ = _client(monkeypatch, battle=battle, game=(game, socketio))
    resp = client.post('/undo/turn')
    assert resp.status_code == 409
    assert 'game loop' in resp.get_json()['message']

    # Reaction window open
    battle, _ = _battle()
    game, socketio = _game(battle, reaction=True)
    client, *_ = _client(monkeypatch, battle=battle, game=(game, socketio))
    resp = client.post('/undo/turn')
    assert resp.status_code == 409

    # Legendary phase open
    battle, _ = _battle()
    battle.legendary_phase = 'npc-1'
    client, *_ = _client(monkeypatch, battle=battle)
    resp = client.post('/undo/turn')
    assert resp.status_code == 409


def test_undo_turn_without_battle_or_anchor(monkeypatch):
    # No battle at all.
    battle, _ = _battle(started=False)
    client, *_ = _client(monkeypatch, battle=battle)
    resp = client.post('/undo/turn')
    assert resp.status_code == 409

    # Battle started but no journaled turn boundary → refuse, no partial undo.
    battle, _ = _battle()
    client, *_ = _client(monkeypatch, battle=battle)
    state = journal.JDict({'hp': 10})
    with journal.transaction(kind='action', token=('action', 'x')):
        state['hp'] = 4
    resp = client.post('/undo/turn')
    assert resp.status_code == 409
    assert 'rewindable' in resp.get_json()['message']
    assert state['hp'] == 4      # untouched: refusal is atomic


def test_undo_last_is_dm_only_and_steps_one_logical_action(monkeypatch):
    battle, _ = _battle()
    client, *_ = _client(monkeypatch, role=('player',), username='alice',
                         battle=battle)
    assert client.post('/undo/last').status_code == 403

    client, *_ = _client(monkeypatch, battle=battle)
    state = journal.JDict({'hp': 10})
    with journal.transaction(kind='action', label='attack one',
                             token=('action', 'a1')):
        state['hp'] = 7
    with journal.transaction(kind='action', label='attack two',
                             token=('action', 'a2')):
        state['hp'] = 4
    resp = client.post('/undo/last')
    assert resp.status_code == 200
    assert state['hp'] == 7
    body = resp.get_json()
    assert [t['label'] for t in body['undone']] == ['attack two']

    # Empty journal -> empty status, not an error.
    journal.get_journal().clear()
    resp = client.post('/undo/last')
    assert resp.status_code == 200
    assert resp.get_json()['status'] == 'empty'


def test_undo_to_rolls_back_a_range(monkeypatch):
    battle, _ = _battle()
    client, *_ = _client(monkeypatch, battle=battle)
    state = journal.JDict({'hp': 10})
    seqs = []
    for i, hp in enumerate((8, 6, 3), start=1):
        with journal.transaction(kind='action', label=f'step{i}',
                                 token=('action', f'a{i}')):
            state['hp'] = hp
        seqs.append(journal.get_journal().transactions[-1].seq)

    resp = client.post('/undo/to', json={'seq': seqs[1]})
    assert resp.status_code == 200
    assert state['hp'] == 6        # step3 undone; step2 stays applied

    # Out-of-window seq is refused.
    resp = client.post('/undo/to', json={'seq': 0})
    assert resp.status_code == 409

    # Non-integer seq -> 400.
    resp = client.post('/undo/to', json={'seq': 'oops'})
    assert resp.status_code == 400


def test_history_lists_recent_steps(monkeypatch):
    battle, _ = _battle()
    client, *_ = _client(monkeypatch, battle=battle)
    state = journal.JDict({'hp': 10})
    with journal.transaction(kind='action', label='goblin attack',
                             actor=None, token=('action', 'g1')):
        state['hp'] = 5
    hist = client.get('/undo/history').get_json()['history']
    assert len(hist) == 1
    entry = hist[0]
    assert entry['label'] == 'goblin attack'
    assert entry['kind'] == 'action'
    assert entry['changes'] >= 1


# ---------------------------------------------------------------------------
# MCP tool surface: dm.undo
# ---------------------------------------------------------------------------

def _mcp_context(battle):
    from unittest.mock import MagicMock

    from webapp.mcp import MCPContext, build_default_registry

    game, _socketio = _game(battle)
    ctx = MCPContext(
        game_session_getter=lambda: MagicMock(),
        current_game_getter=lambda: game,
    )
    return ctx, build_default_registry()


def _unwrap(env):
    assert env['isError'] is False, env
    return env['content'][0]['json']


def test_mcp_dm_undo_list_and_last(monkeypatch):
    battle, _ = _battle()
    ctx, registry = _mcp_context(battle)
    state = journal.JDict({'hp': 10})
    with journal.transaction(kind='action', label='bite',
                             token=('action', 'b1')):
        state['hp'] = 2

    listing = _unwrap(registry.call('dm.undo', {'op': 'list'}, context=ctx))
    assert listing['history'] and listing['enabled'] is True

    result = _unwrap(registry.call('dm.undo', {'op': 'last'}, context=ctx))
    assert result['status'] == 'ok'
    assert state['hp'] == 10

    # Nothing left: empty, not an error.
    result = _unwrap(registry.call('dm.undo', {'op': 'last'}, context=ctx))
    assert result['status'] == 'empty'


def test_mcp_dm_undo_turn_refuses_without_anchor_and_when_busy(monkeypatch):
    battle, _ = _battle()
    ctx, registry = _mcp_context(battle)
    env = registry.call('dm.undo', {'op': 'turn'}, context=ctx)
    assert env['isError'] is True
    assert 'rewindable' in env['content'][0]['text'] or 'No battle' in env['content'][0]['text']

    # Reaction window open → refused.
    from unittest.mock import MagicMock

    from webapp.mcp import MCPContext
    game, _sock = _game(battle, reaction=True)
    ctx_busy = MCPContext(game_session_getter=lambda: MagicMock(),
                          current_game_getter=lambda: game)
    env = registry.call('dm.undo', {'op': 'turn'}, context=ctx_busy)
    assert env['isError'] is True
    assert 'reaction window' in env['content'][0]['text']

