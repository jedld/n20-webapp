"""Action-type resolution utilities extracted from app.py.

Provides ``action_type_to_class()`` and ``resolve_requested_action_type()``
so blueprints don't need to import the entire app module.
"""

from natural20.actions.second_wind_action import SecondWindAction
from natural20.actions.dodge_action import DodgeAction
from natural20.actions.disengage_action import DisengageAction, DisengageBonusAction
from natural20.actions.dash import DashAction, DashBonusAction
from natural20.actions.prone_action import ProneAction
from natural20.actions.spell_action import SpellAction
from natural20.actions.stand_action import StandAction
from natural20.actions.mount_action import MountAction, DismountAction, MountCommandAction
from natural20.actions.attack_action import AttackAction, TwoWeaponAttackAction, LinkedAttackAction
from natural20.actions.action_surge_action import ActionSurgeAction
from natural20.actions.drop_concentration_action import DropConcentrationAction
from natural20.actions.shove_action import ShoveAction, PushAction
from natural20.actions.hide_action import HideAction, HideBonusAction
from natural20.actions.first_aid_action import FirstAidAction
from natural20.actions.grapple_action import GrappleAction, DropGrappleAction
from natural20.actions.escape_grapple_action import EscapeGrappleAction
from natural20.actions.use_item_action import UseItemAction
from natural20.actions.interact_action import InteractAction
from natural20.actions.look_action import LookAction
from natural20.actions.help_action import HelpAction, HelpBonusAction
from natural20.actions.find_familiar_action import FindFamiliarAction
from natural20.actions.summon_familiar_action import SummonFamiliarAction
from natural20.actions.mage_hand_action import MageHandAction
from natural20.actions.lay_on_hands_action import LayOnHandsAction
from natural20.actions.flurry_of_blows_action import FlurryOfBlowsAction
from natural20.actions.patient_defense_action import PatientDefenseAction
from natural20.actions.step_of_the_wind_action import StepOfTheWindAction
from natural20.actions.feline_agility_action import FelineAgilityAction
from natural20.actions.martial_arts_bonus_attack_action import MartialArtsBonusAttackAction
from natural20.actions.hew_attack_action import HewAttackAction
from natural20.actions.bardic_inspiration_action import BardicInspirationAction
from natural20.actions.wild_shape_action import WildShapeAction, RevertWildShapeAction, WildShapeAttackAction
from natural20.actions.rage_action import RageAction, EndRageAction, RecklessAttackAction
from natural20.actions.pickpocket_action import PickpocketAction, PickpocketBonusAction
from natural20.actions.ready_action import ReadyAction
from natural20.actions.shell_defense_action import ShellDefenseAction, EmergenceAction
from natural20.actions.summon_creatures_action import SummonCreaturesAction, DismissSummonsAction
from natural20.actions.npc_area_action import NpcAreaAction
from natural20.actions.post_attack_teleport_action import PostAttackTeleportAction
from natural20.actions.call_lightning_bolt_action import CallLightningBoltAction
from natural20.actions.aura_of_vitality_heal_action import AuraOfVitalityHealAction
from natural20.actions.clouds_jaunt_action import CloudsJauntAction
from natural20.actions.large_form_action import LargeFormAction


_ACTION_TYPE_MAP = {
    'SecondWindAction': SecondWindAction,
    'DodgeAction': DodgeAction,
    'DisengageAction': DisengageAction,
    'DisengageBonusAction': DisengageBonusAction,
    'DashAction': DashAction,
    'DashBonusAction': DashBonusAction,
    'ProneAction': ProneAction,
    'SpellAction': SpellAction,
    'StandAction': StandAction,
    'MountAction': MountAction,
    'DismountAction': DismountAction,
    'MountCommandAction': MountCommandAction,
    'TwoWeaponAttackAction': TwoWeaponAttackAction,
    'ActionSurgeAction': ActionSurgeAction,
    'DropConcentrationAction': DropConcentrationAction,
    'ShoveAction': ShoveAction,
    'PushAction': PushAction,
    'HideAction': HideAction,
    'HideBonusAction': HideBonusAction,
    'FirstAidAction': FirstAidAction,
    'GrappleAction': GrappleAction,
    'DropGrappleAction': DropGrappleAction,
    'EscapeGrappleAction': EscapeGrappleAction,
    'UseItemAction': UseItemAction,
    'InteractAction': InteractAction,
    'LookAction': LookAction,
    'LinkedAttackAction': LinkedAttackAction,
    'HelpAction': HelpAction,
    'HelpBonusAction': HelpBonusAction,
    'FindFamiliarAction': FindFamiliarAction,
    'SummonFamiliarAction': SummonFamiliarAction,
    'MageHandAction': MageHandAction,
    'LayOnHandsAction': LayOnHandsAction,
    'FlurryOfBlowsAction': FlurryOfBlowsAction,
    'PatientDefenseAction': PatientDefenseAction,
    'StepOfTheWindAction': StepOfTheWindAction,
    'FelineAgilityAction': FelineAgilityAction,
    'MartialArtsBonusAttackAction': MartialArtsBonusAttackAction,
    'HewAttackAction': HewAttackAction,
    'BardicInspirationAction': BardicInspirationAction,
    'WildShapeAction': WildShapeAction,
    'RevertWildShapeAction': RevertWildShapeAction,
    'WildShapeAttackAction': WildShapeAttackAction,
    'RageAction': RageAction,
    'EndRageAction': EndRageAction,
    'RecklessAttackAction': RecklessAttackAction,
    'ReadyAction': ReadyAction,
    'PickpocketAction': PickpocketAction,
    'PickpocketBonusAction': PickpocketBonusAction,
    'ShellDefenseAction': ShellDefenseAction,
    'EmergenceAction': EmergenceAction,
    'SummonCreaturesAction': SummonCreaturesAction,
    'DismissSummonsAction': DismissSummonsAction,
    'NpcAreaAction': NpcAreaAction,
    'PostAttackTeleportAction': PostAttackTeleportAction,
    'CallLightningBoltAction': CallLightningBoltAction,
    'AuraOfVitalityHealAction': AuraOfVitalityHealAction,
    'CloudsJauntAction': CloudsJauntAction,
    'LargeFormAction': LargeFormAction,
}


def attack_from_options(session, entity, action_type, opts):
    """Rebuild the attack offered by the action bar for preview or commit."""
    if action_type == 'LinkedAttackAction':
        # Spiritual Weapon uses its caster's Bonus Action. It isn't an
        # off-hand strike and doesn't depend on a prior Light weapon attack.
        action = LinkedAttackAction(session, entity, 'attack')
        action.as_bonus_action = True
    elif action_type == 'TwoWeaponAttackAction':
        action = TwoWeaponAttackAction(session, entity, 'two_weapon_attack')
    else:
        action = AttackAction(session, entity, 'attack')
        action.stow_after = opts.get('stow_after')
    action.using = opts.get('using')
    action.npc_action = opts.get('npc_action')
    action.thrown = opts.get('thrown', False)
    return action


def apply_knock_unconscious_opt(action, opts):
    """Copy the 5e knockout toggle (and the NPC grapple-instead option) from a
    request payload onto an action."""
    if action is None or not opts:
        return
    if opts.get('grapple_instead') and hasattr(action, 'grapple_instead'):
        npc_action = getattr(action, 'npc_action', None)
        if isinstance(npc_action, dict) and npc_action.get('grapple_instead'):
            action.grapple_instead = True
    if not opts.get('knock_unconscious'):
        return
    if hasattr(action, 'knock_unconscious'):
        action.knock_unconscious = True


def action_type_to_class(action_type):
    """Map an action type string to its Python class.

    Raises ``ValueError`` for unknown types.
    """
    cls = _ACTION_TYPE_MAP.get(action_type)
    if cls is None:
        from natural20.utils.class_feature_registry import action_class_named
        cls = action_class_named(action_type)
    if cls is None:
        raise ValueError(f"Unknown action type {action_type}")
    return cls


def resolve_requested_action_type(entity, session, battle, battle_map, action_class, requested_action_type):
    """Return the concrete action type to use.

    If ``requested_action_type`` is provided it wins.  Otherwise we look
    through the entity's available actions for the first match of
    ``action_class``.
    """
    if requested_action_type:
        return requested_action_type

    try:
        available_actions = entity.available_actions(
            session,
            battle,
            auto_target=False,
            map=battle_map,
        )
        for available_action in available_actions:
            if isinstance(available_action, action_class) and available_action.action_type:
                return available_action.action_type
    except Exception:
        pass

    return None


def resolve_use_item_name(opts):
    """Return the equipment slug for a UseItemAction request payload."""
    if not opts:
        return None
    for key in ('name', 'image'):
        value = opts.get(key)
        if value:
            return str(value)
    return None


def validate_targets(action, entity, target, current_map, battle=None):
    if battle:
        valid_targets = battle.valid_targets_for(entity, action)
        if isinstance(target, list):
            for t in target:
                if t not in valid_targets:
                    raise ValueError(f"Invalid target {t} ({current_map.entity_by_uid(t)})")
        else:
            if target not in valid_targets:
                raise ValueError(f"Invalid target {target}")


def process_action_hash(action):
    return action.to_h()


def canonicalize_action_entities(game, action, battle=None):
    """Rewrite action source/target to the map's live entity instances."""
    if action is None or game is None:
        return action
    source = getattr(action, 'source', None)
    if source is not None:
        canonical_source = game.canonical_map_entity(source)
        if canonical_source is not None:
            action.source = canonical_source
    target = getattr(action, 'target', None)
    if isinstance(target, list):
        action.target = [
            game.canonical_map_entity(t) if hasattr(t, 'entity_uid') else t
            for t in target
        ]
    elif hasattr(target, 'entity_uid'):
        canonical_target = game.canonical_map_entity(target)
        if canonical_target is not None:
            action.target = canonical_target
    return action
