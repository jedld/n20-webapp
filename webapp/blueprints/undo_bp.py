"""Takeback / rewind endpoints (natural20.undo journal).

The undo journal records a before-value for every piece of world state an
action touches; these endpoints replay that log backwards.

Routes
------
- ``GET  /undo/history`` (DM) — recent journaled steps (seq, kind, actor,
  label, round, size).
- ``GET  /undo/status``  (DM) — journal limits + count.
- ``POST /undo/turn``    (DM or the player whose turn is current) —
  the capstone feature: undo everything that happened since the current
  combatant's turn began (their own actions, reactions others made to
  them, start-of-turn ticks stay applied). Re-seeds the turn's
  deterministic dice stream afterwards so a redo replays the same rolls.
- ``POST /undo/last``    (DM) — step back one logical step (an action and
  its resolve/commit stages undo together).
- ``POST /undo/to``      (DM) — roll the battle back until the transaction
  with the given ``seq`` is the newest (exclusive: that one stays applied).

Concurrency: undos are refused while the game loop is mid-turn or a
reaction window is open (those hold live generators over half-resolved
actions). After a successful undo the world containers are already in
sync; we bump the render epoch and push ``initiative`` / ``turn`` /
``refresh_map`` so every client re-renders from server truth.
"""
from __future__ import annotations

import logging

from flask import Blueprint, jsonify, request, session

from natural20 import undo as journal_mod

from .helpers.runtime_state import get_current_game, get_socketio
from .helpers.auth_utils import user_role
from .helpers.template_globals import controller_of

undo_bp = Blueprint('undo', __name__)

logger = logging.getLogger(__name__)


def _username():
    return session.get('username')


def _is_dm():
    return 'dm' in (user_role() or [])


def _busy_reason(game, battle):
    """Why an undo is unsafe right now, or ``None`` when safe."""
    if battle is not None and getattr(battle, 'legendary_phase', None):
        return 'A legendary action window is open.'
    if getattr(game, 'waiting_for_reaction', False):
        return 'A reaction window is open.'
    if getattr(game, 'waiting_for_bardic_inspiration', False):
        return 'A bardic inspiration prompt is open.'
    running = getattr(game, 'is_game_loop_running', None) or \
        getattr(game, 'game_loop_task_running', None)
    if running and running():
        return 'The game loop is busy.'
    return None


def _emit_undo_refresh(game, undone, note=None):
    """Re-sync every client with the rewound world state."""
    battle = game.get_current_battle()
    socketio = get_socketio()
    game.bump_render_epoch()
    socketio.emit('message', {
        'type': 'initiative',
        'message': {'index': battle.current_turn_index if battle else None},
    })
    socketio.emit('message', {'type': 'turn', 'message': {}})
    socketio.emit('message', {'type': 'refresh_map'})
    socketio.emit('message', {
        'type': 'undo_applied',
        'message': {
            'undone': undone or [],
            'note': note,
        },
    })


@undo_bp.route('/undo/status', methods=['GET'])
def undo_status():
    if not _is_dm():
        return jsonify(error='Forbidden'), 403
    journal = journal_mod.get_journal()
    return jsonify({
        'enabled': journal.enabled,
        'limit': journal.limit,
        'count': len(journal.transactions),
        'oldest_seq': journal.oldest_seq(),
    })


@undo_bp.route('/undo/history', methods=['GET'])
def undo_history():
    if not _is_dm():
        return jsonify(error='Forbidden'), 403
    limit = min(int(request.args.get('limit', 50) or 50), 200)
    journal = journal_mod.get_journal()
    return jsonify({
        'history': journal.history(limit=limit),
        'oldest_seq': journal.oldest_seq(),
    })


@undo_bp.route('/undo/turn', methods=['POST'])
def undo_turn():
    """Rewind the battle to the exact moment the current turn began."""
    game = get_current_game()
    battle = game.get_current_battle()
    if battle is None or not getattr(battle, 'started', False):
        return jsonify(status='error', message='No battle in progress.'), 409

    busy = _busy_reason(game, battle)
    if busy:
        return jsonify(status='error', message=busy), 409

    current = battle.current_turn()
    if current is None:
        return jsonify(status='error', message='No current turn.'), 409

    username = _username()
    if not _is_dm() and not controller_of(current.entity_uid, username):
        return jsonify(
            status='error',
            message='You can only rewind during your own turn.',
        ), 403

    result = journal_mod.get_journal().rewind_to_turn_start(battle)
    if result.get('status') == 'no_anchor':
        return jsonify(status='error',
                       message='Turn history is no longer rewindable.'), 409

    # Redo determinism: after the rewind, re-seed the turn's dice stream so
    # replaying the same choices lands on the same rolls.
    try:
        battle.resync_turn_dice()
    except Exception:  # pragma: no cover - defensive
        logger.debug('turn dice resync failed', exc_info=True)

    undone = result.get('undone', [])
    logger.info('undo_turn by %s: %d step(s) rewound', username, len(undone))
    _emit_undo_refresh(game, undone,
                       note=f'Rewound {len(undone)} step(s) to the start of '
                            f'{current.name}’s turn.')
    return jsonify(status='ok', undone=undone,
                   current_turn=str(current.entity_uid))


@undo_bp.route('/undo/last', methods=['POST'])
def undo_last():
    """DM: step the world back exactly one logical action."""
    if not _is_dm():
        return jsonify(error='Only DMs can undo arbitrary steps'), 403
    game = get_current_game()
    battle = game.get_current_battle()

    busy = _busy_reason(game, battle)
    if busy:
        return jsonify(status='error', message=busy), 409

    result = journal_mod.get_journal().undo_last()
    if result.get('status') == 'empty':
        return jsonify(status='empty', message='Nothing to undo.'), 200

    if battle is not None:
        try:
            battle.resync_turn_dice()
        except Exception:  # pragma: no cover - defensive
            pass
    _emit_undo_refresh(game, result.get('undone', []))
    return jsonify(result)


@undo_bp.route('/undo/to', methods=['POST'])
def undo_to():
    """DM: roll back to just after the transaction with seq ``seq``."""
    if not _is_dm():
        return jsonify(error='Only DMs can undo arbitrary steps'), 403
    game = get_current_game()
    battle = game.get_current_battle()

    busy = _busy_reason(game, battle)
    if busy:
        return jsonify(status='error', message=busy), 409

    payload = request.get_json(silent=True) or {}
    seq = payload.get('seq')
    try:
        seq = int(seq)
    except (TypeError, ValueError):
        return jsonify(status='error', message='seq must be an integer'), 400

    journal = journal_mod.get_journal()
    oldest = journal.oldest_seq()
    if oldest is not None and seq < oldest:
        return jsonify(status='error',
                       message=f'That far back is outside the undo window '
                               f'(oldest step is {oldest}).'), 409

    result = journal.undo_to(seq)
    if result.get('status') == 'empty':
        return jsonify(status='empty', message='Nothing to undo.'), 200

    if battle is not None:
        try:
            battle.resync_turn_dice()
        except Exception:  # pragma: no cover - defensive
            pass
    _emit_undo_refresh(game, result.get('undone', []))
    return jsonify(result)
