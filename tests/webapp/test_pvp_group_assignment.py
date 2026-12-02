"""Group dropdowns follow the campaign's factions, not a hard-coded a/b/c.

PvP campaigns author factions in ``game.yml`` ``groups:`` and place PCs on
factions through map ``player:`` ``group:`` entries (see dnd_pvp: a/b/c/d).
The initiative panel (add.html) and the in-battle dropdown (battle.html)
must offer exactly the campaign groups and pre-select each entity's
authored group (``entity.group``, set by ``Map.add``). A hard-coded
default that puts every PC in Group A — or a dropdown that cannot even
name faction 'd' — registers opposing PCs under one battle group, so
``Battle.allies()`` is True between them and hostile spells/attacks are
rejected with "The target must be an enemy".
"""

import os
import sys
import unittest
from unittest.mock import patch

WEBAPP_DIR = os.path.join(os.path.dirname(__file__), '..', '..', 'webapp')
if WEBAPP_DIR not in sys.path:
    sys.path.insert(0, WEBAPP_DIR)

template_root = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..', 'templates'))
os.environ.setdefault('TEMPLATE_DIR', template_root)

from flask import render_template  # noqa: E402
from webapp.app import app  # noqa: E402

from webapp.blueprints.helpers import template_globals  # noqa: E402


class _Session:
    def __init__(self, groups):
        self._groups = groups

    def groups(self):
        return self._groups


class TestCampaignGroupOptions(unittest.TestCase):
    def test_uses_campaign_groups_including_extra_factions(self):
        with patch.object(template_globals, 'get_game_session',
                          return_value=_Session({'a': {'enemies': ['b']},
                                                 'b': {'enemies': ['a']},
                                                 'c': {},
                                                 'd': {}})):
            options = template_globals.campaign_group_options()
        self.assertEqual([o['value'] for o in options], ['a', 'b', 'c', 'd'])
        self.assertEqual(options[3]['label'], 'Group D')

    def test_falls_back_to_classic_three(self):
        with patch.object(template_globals, 'get_game_session',
                          return_value=_Session({})):
            options = template_globals.campaign_group_options()
        self.assertEqual([o['value'] for o in options], ['a', 'b', 'c'])

    def test_survives_missing_session(self):
        def _boom():
            raise RuntimeError('no session yet')
        with patch.object(template_globals, 'get_game_session', _boom):
            options = template_globals.campaign_group_options()
        self.assertEqual([o['value'] for o in options], ['a', 'b', 'c'])

    def test_flavor_labels_only_apply_to_the_abc_fallback(self):
        with patch.object(template_globals, 'get_game_session',
                          return_value=_Session({})):
            options = template_globals.campaign_group_options(flavor_labels=True)
        self.assertEqual(options[1]['label'], 'Group B - Enemies of PCs')
        with patch.object(template_globals, 'get_game_session',
                          return_value=_Session({'a': {}, 'b': {}})):
            options = template_globals.campaign_group_options(flavor_labels=True)
        self.assertEqual(options[1]['label'], 'Group B')


class _Entity:
    def __init__(self, uid, name='Hero'):
        self.entity_uid = uid
        self.name = name

    def label(self):
        return self.name

    def token_image(self):
        return 'default_token.png'

    def dead(self):
        return False


class TestInitiativePanelRendering(unittest.TestCase):
    def _render(self, template, **ctx):
        with app.test_request_context():
            return render_template(template, **ctx)

    def test_add_html_preselects_the_entitys_authored_group(self):
        with patch.object(template_globals, 'get_game_session',
                          return_value=_Session({'a': {}, 'b': {}, 'c': {}, 'd': {}})):
            html = self._render('add.html', entity=_Entity('pc-1'), is_pc=True,
                                entity_group='d', default_controller='manual')
        self.assertIn('<option value="d" selected>Group D</option>', html)
        # The other PC was NOT defaulted on top of it.
        self.assertNotIn('value="a" selected', html)

    def test_add_html_adds_an_option_for_a_group_outside_the_campaign_list(self):
        with patch.object(template_globals, 'get_game_session',
                          return_value=_Session({})):  # fallback a/b/c only
            html = self._render('add.html', entity=_Entity('npc-1'), is_pc=False,
                                entity_group='d', default_controller='ai')
        self.assertIn('<option value="d" selected>Group D</option>', html)

    def test_battle_html_offers_and_selects_all_campaign_groups(self):
        ent = _Entity('pc-1')

        class _Battle:
            combat_order = [ent]
            round = 0
            legendary_phase = None
            entities = {ent: {'group': 'd'}}

            def current_turn(self):
                return ent

            def controller_for(self, entity):
                return None

        with patch.object(template_globals, 'get_game_session',
                          return_value=_Session({'a': {}, 'b': {}, 'c': {}, 'd': {}})):
            html = self._render('battle.html', battle=_Battle(),
                                username='dm', role='dm',
                                current_turn_index=0)
        self.assertIn('value="d" selected', html)
        # A previous hard-coded loop only rendered Ga/Gb/Gc.
        self.assertIn('GD', html)


if __name__ == '__main__':
    unittest.main()
