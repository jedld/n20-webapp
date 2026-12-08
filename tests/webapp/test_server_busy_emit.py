"""The VTT shows a global "server is working" badge from ``server_busy``
socket broadcasts wired to the game-loop task slot (docs/UI_RESPONSIVENESS.md).
"""
import threading
import time
from unittest.mock import MagicMock

from webapp.utils import GameManagement


def _minimal_gm():
    gm = GameManagement.__new__(GameManagement)
    gm.logger = MagicMock()
    gm.socketio = MagicMock()
    gm._game_loop_task_guard = threading.Lock()
    gm._game_loop_task_running = False
    gm._game_loop_task_token = 0
    gm._game_loop_task_started = 0.0
    gm.dm_turn_hold = None
    gm.waiting_for_reaction = False
    gm.get_current_battle = MagicMock(return_value=None)
    return gm


def _emitted(gm):
    return [c.args[1] for c in gm.socketio.emit.call_args_list]


def busy_emits(gm):
    return [m for m in _emitted(gm) if m.get('type') == 'server_busy']


def test_begin_and_end_broadcast_busy_then_idle():
    gm = _minimal_gm()

    token = gm._begin_game_loop_task()
    assert token is not None
    # Contended claim: no additional broadcast.
    assert gm._begin_game_loop_task() is None

    gm._end_game_loop_task(token)

    assert busy_emits(gm) == [
        {'type': 'server_busy', 'message': {'busy': True, 'reason': 'game_loop'}},
        {'type': 'server_busy', 'message': {'busy': False, 'reason': 'game_loop'}},
    ]


def test_superseded_end_does_not_broadcast_idle():
    """A revived loop owns the slot; the wedged task finishing late must not
    tell clients the server went idle while the new task still runs."""
    gm = _minimal_gm()
    token = gm._begin_game_loop_task()
    revived = gm._revive_stalled_game_loop_task()

    gm._end_game_loop_task(token)  # superseded — no idle broadcast
    assert busy_emits(gm) == [
        {'type': 'server_busy', 'message': {'busy': True, 'reason': 'game_loop'}},
    ]

    gm._end_game_loop_task(revived)
    assert busy_emits(gm)[-1] == {
        'type': 'server_busy', 'message': {'busy': False, 'reason': 'game_loop'}
    }


def test_end_without_running_task_is_quiet():
    gm = _minimal_gm()
    gm._end_game_loop_task(None)
    assert busy_emits(gm) == []


def test_schedule_and_background_flow_brackets_busy():
    gm = _minimal_gm()
    assert gm.schedule_game_loop(battle_start=True) is True
    kwargs = gm.socketio.start_background_task.call_args.kwargs
    assert busy_emits(gm) == [
        {'type': 'server_busy', 'message': {'busy': True, 'reason': 'game_loop'}},
    ]
    # The background wrapper's finally block releases the slot.
    gm._end_game_loop_task(kwargs['token'])
    assert busy_emits(gm)[-1]['message']['busy'] is False
