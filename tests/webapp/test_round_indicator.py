"""Round indicator in the battle turn-order panel (templates/battle.html).

D&D 5e counts combat rounds starting at 1, while the engine's ``battle.round``
is 0-based during the first pass of the initiative order (see the
"player round 1 (battle.round == 0)" semantics in natural20/scripting).
The badge shown in #turn-order therefore renders ``round + 1`` for every
role (DM and players alike)."""
import os
import sys

WEBAPP_DIR = os.path.join(os.path.dirname(__file__), '..', '..', 'webapp')
if WEBAPP_DIR not in sys.path:
    sys.path.insert(0, WEBAPP_DIR)

template_root = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..', 'templates'))
os.environ.setdefault('TEMPLATE_DIR', template_root)

from webapp.app import app  # noqa: E402
import webapp.blueprints.battle as battle_module  # noqa: E402


class _FakeBattle:
    """Minimal battle stand-in: empty roster, one round number to display."""

    def __init__(self, round_number):
        self.round = round_number
        self.current_turn_index = 0
        self.combat_order = []
        self.legendary_phase = None
        self.entities = {}

    def current_turn(self):
        return None


class _StubGame:
    def __init__(self, battle):
        self._battle = battle
        self.dm_turn_hold = None
        self.game_session = None

    def get_current_battle(self):
        return self._battle

    def dm_ends_ai_turns(self):
        return False

    def ai_turn_delay(self):
        return 0.6


def _render(**ctx):
    ctx.setdefault('username', 'tester')
    ctx.setdefault('role', ['player'])
    return app.jinja_env.get_template('battle.html').render(**ctx)


class TestRoundIndicatorTemplate:
    def test_first_round_shows_one(self):
        html = _render(battle=_FakeBattle(0), current_turn_index=0, battle_round=0)
        assert 'round-indicator' in html
        assert 'round-indicator-number">1<' in html

    def test_rounds_are_one_based(self):
        html = _render(battle=_FakeBattle(3), current_turn_index=2, battle_round=3)
        assert 'round-indicator-number">4<' in html

    def test_falls_back_to_battle_round_context(self):
        # The initial page include of battle.html from index.html does not
        # pass battle_round; the template reads battle.round directly.
        html = _render(battle=_FakeBattle(2))
        assert 'round-indicator-number">3<' in html

    def test_badge_visible_to_players_and_dms(self):
        for role in (['player'], ['dm']):
            html = _render(battle=_FakeBattle(0), battle_round=0, role=role)
            assert 'round-indicator' in html
            assert 'Round' in html


class TestTurnOrderRoute:
    def _get(self, monkeypatch, battle, username='player', role=['player']):
        monkeypatch.setattr(battle_module, 'get_current_game', lambda: _StubGame(battle))
        client = app.test_client()
        with client.session_transaction() as sess:
            sess['username'] = username
        response = client.get('/turn_order')
        assert response.status_code == 200
        return response.get_data(as_text=True)

    def test_turn_order_shows_round_one_at_battle_start(self, monkeypatch):
        html = self._get(monkeypatch, _FakeBattle(0))
        assert 'round-indicator' in html
        assert 'round-indicator-number">1<' in html

    def test_turn_order_round_advances_for_players(self, monkeypatch):
        html = self._get(monkeypatch, _FakeBattle(1))
        assert 'round-indicator-number">2<' in html

    def test_turn_order_round_visible_to_dm(self, monkeypatch):
        html = self._get(monkeypatch, _FakeBattle(2), username='dm', role=['dm'])
        assert 'round-indicator-number">3<' in html


class TestGetTurnRoute:
    """GET /turn must survive an active battle with no seeded turn.

    Right after combatants are added (before Battle.start() rolls initiative,
    or while a client poll races setup) battle.current_turn() is None. The
    route used to dereference it and answer 500 AttributeError.
    """

    def _get(self, monkeypatch, battle, username='player'):
        monkeypatch.setattr(battle_module, 'get_current_game', lambda: _StubGame(battle))
        client = app.test_client()
        with client.session_transaction() as sess:
            sess['username'] = username
        return client.get('/turn')

    def test_turn_without_current_turn_returns_empty_ok(self, monkeypatch):
        # Empty combat_order -> current_turn() is None (same as _FakeBattle).
        response = self._get(monkeypatch, _FakeBattle(0))
        assert response.status_code == 200
        assert response.get_data(as_text=True).strip() == ''

    def test_turn_without_current_turn_ok_for_dm(self, monkeypatch):
        response = self._get(monkeypatch, _FakeBattle(0), username='dm')
        assert response.status_code == 200
