"""Rich combat-log payload tests (log_markup sidecars in SocketIOOutputLogger).

See docs/COMBAT_LOG_MARKUP.md.
"""
import os
import sys


WEBAPP_DIR = os.path.join(os.path.dirname(__file__), '..', '..', 'webapp')
if WEBAPP_DIR not in sys.path:
    sys.path.insert(0, WEBAPP_DIR)

from natural20.utils import log_markup

from utils import SocketIOOutputLogger


class FakeSocketIO:
    def __init__(self):
        self.calls = []

    def emit(self, event_name, payload, to=None, **kwargs):
        self.calls.append({'event_name': event_name, 'payload': payload, 'to': to})


class _Roll:
    def __init__(self, expr='d20(20) + 5', total=25, nat20=False, nat1=False):
        self._expr, self._total = expr, total
        self._nat20, self._nat1 = nat20, nat1

    def __str__(self):
        return self._expr

    def describe(self):
        return self._expr

    def result(self):
        return self._total

    def nat_20(self):
        return self._nat20

    def nat_1(self):
        return self._nat1


def _log(entry_msg, event=None, visibility=None):
    """Log one message through a bare (no-game) logger, return (entry, payload)."""
    socketio = FakeSocketIO()
    logger = SocketIOOutputLogger(socketio)
    logger.log(entry_msg, event=event, visibility=visibility)
    entry = logger.get_visible_entries()[0]
    payloads = [c['payload'] for c in socketio.calls if c['payload'].get('type') == 'console']
    return logger, entry, payloads[0]


def test_plain_message_and_rich_sidecars():
    token = log_markup.roll(_Roll(nat20=True), 'd20(20) + 5 = 25', crit=True, kind='attack')
    msg = log_markup.entity(type('E', (), {'entity_uid': 'g1', 'label': lambda self: 'Goblin', 'is_npc': lambda self: True})())
    logger, entry, payload = _log(
        f"{msg} attacked with {token}.",
        event={'event': 'attacked', 'critical': True},
        visibility='public',
    )
    # message stays plain text with the legacy timestamp prefix
    assert entry['message'].endswith(': Goblin attacked with d20(20) + 5 = 25.')
    assert '\u27e6' not in entry['message']
    # html carries escaped spans; the line shows the total, not the formula
    assert 'class="log-ent"' in entry['html']
    assert 'class="log-roll"' in entry['html']
    assert '>25</span>' in entry['html']
    assert 'd20(20) + 5 = 25' not in entry['html'].split('>', 1)[-1]
    assert '\u27e6' not in entry['html']
    # plain message still has the historical full roll text
    assert 'd20(20) + 5 = 25' in entry['message']
    # line class for critical hits
    assert 'log-crit-hit' in entry['line_class']
    # the emitted payload carries the rich fields (backward compatible)
    assert payload['type'] == 'console'
    assert payload['message'] == entry['message']
    assert payload['html'] == entry['html']
    assert payload['timestamp'] == entry['timestamp']
    assert payload['line_class'] == entry['line_class']


def test_move_event_gets_path_sidecar():
    event = {
        'event': 'move',
        'position': [[1, 2], [2, 2], [3, 2]],
        'move_cost': 2,
        'feet_per_grid': 5,
        'map': 'tavern',
    }
    logger, entry, payload = _log('Moved.', event=event, visibility='public')
    assert entry['rich']['kind'] == 'move'
    assert entry['rich']['path']['squares'] == [[1, 2], [2, 2], [3, 2]]
    assert entry['rich']['path']['feet'] == 10
    assert entry['rich']['path']['map'] == 'tavern'
    assert payload['rich']['path']['squares'] == [[1, 2], [2, 2], [3, 2]]
    assert entry['line_class'] == 'log-move'


def test_critical_fail_line_class():
    event = {'event': 'miss', 'attack_roll': _Roll('d20(1) + 5', 6, nat1=True)}
    _, entry, _ = _log('Missed.', event=event, visibility='public')
    assert 'log-crit-fail' in entry['line_class']


def test_xss_payload_is_escaped_in_html():
    _, entry, _ = _log('<script>alert(1)</script> says hi', visibility='public')
    assert '<script>' not in entry['html']
    assert '&lt;script&gt;' in entry['html']


def test_persistence_metadata_roundtrip(tmp_path):
    from natural20.campaign_log_db import CampaignLogDB

    db = CampaignLogDB(str(tmp_path / 'log.sqlite'))
    socketio = FakeSocketIO()
    logger = SocketIOOutputLogger(socketio)
    logger.configure_persistence(lambda: db)
    token = log_markup.roll(_Roll(), 'd20(15) + 5 = 20', kind='damage')
    logger.log('Took ' + token + ' damage.', event={'event': 'damage'}, visibility='public')

    snapshot = db.combat_log_snapshot(10)
    assert len(snapshot) == 1
    restored = snapshot[0]
    assert '\u27e6' not in restored['message']
    assert restored['line_class'] == 'log-damage'
    assert 'class="log-roll"' in restored['html']
    assert '>25</span>' in restored['html']

    # Restoring into a fresh logger keeps the rich fields
    fresh = SocketIOOutputLogger(FakeSocketIO())
    fresh.restore_log_snapshot(snapshot)
    entry = fresh.get_visible_entries()[0]
    assert entry['line_class'] == 'log-damage'
    assert 'class="log-roll"' in entry['html']
