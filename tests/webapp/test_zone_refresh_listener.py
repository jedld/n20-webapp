"""``zone_changed`` -> coalesced ``refresh_map`` listener
(webapp/blueprints/helpers/effects.py).

Persistent-zone tiles (spell zones, battle-script barriers) appear and
disappear on engine ticks with no action flow behind them; without a
refresh_map push (and its render-epoch bump) clients keep a stale map
until a browser reload."""
import time

from webapp.blueprints.helpers import effects


class _StubSocketIO:
    def __init__(self):
        self.tasks = []
        self.emitted = []

    def start_background_task(self, fn):
        self.tasks.append(fn)

    def emit(self, event, *args, **kwargs):
        self.emitted.append((event, args[0] if args else None))


def test_zone_changed_emits_refresh_map(monkeypatch):
    sio = _StubSocketIO()
    monkeypatch.setattr(effects, 'get_socketio', lambda: sio)
    monkeypatch.setattr(time, 'sleep', lambda s: None)
    monkeypatch.setattr(effects, '_zone_refresh_in_flight', False)

    effects._on_zone_changed({'event': 'zone_changed', 'phase': 'created'})

    assert len(sio.tasks) == 1
    sio.tasks[0]()  # run the coalescing flush inline
    assert sio.emitted == [('message', {'type': 'refresh_map'})]
    assert effects._zone_refresh_in_flight is False


def test_zone_changed_bursts_coalesce(monkeypatch):
    """A barrier script raises several zones in one step: one refresh push."""
    sio = _StubSocketIO()
    monkeypatch.setattr(effects, 'get_socketio', lambda: sio)
    monkeypatch.setattr(time, 'sleep', lambda s: None)
    monkeypatch.setattr(effects, '_zone_refresh_in_flight', False)

    for phase in ('created', 'created', 'created'):
        effects._on_zone_changed({'event': 'zone_changed', 'phase': phase})

    assert len(sio.tasks) == 1, 'burst of zone events must coalesce into one push'
    sio.tasks[0]()
    assert sio.emitted == [('message', {'type': 'refresh_map'})]


def test_zone_changed_without_socketio_is_safe(monkeypatch):
    monkeypatch.setattr(effects, 'get_socketio', lambda: None)
    monkeypatch.setattr(effects, '_zone_refresh_in_flight', False)
    effects._on_zone_changed({'event': 'zone_changed', 'phase': 'dismissed'})
    assert effects._zone_refresh_in_flight is False
