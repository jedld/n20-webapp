"""Layered AI configuration (``.ai.yaml``) for providers, combat, conversation and tasks.

Resolution order (first hit wins):

1. ``<campaign>/.ai.yaml``      — campaign specific (default save target)
2. legacy campaign settings     — ``game.yml`` blocks / ``index.json`` (only where they existed)
3. ``webapp/.ai.yaml``          — installation-wide defaults (``N20_AI_CONFIG_PATH`` overrides the path)
4. environment variables        — ``LLM_PROVIDER``, ``NPC_*``, ``BATTLE_*``, ``N20_NPC_*`` …

Per-entity settings (``npcs``) are keyed by ``entity_uid`` or NPC type and fall
back to the ``sidekicks`` block (in-party sidekicks only) and then to the
general ``combat`` / ``conversation`` / ``tasks`` defaults. See ``docs/AI_CONFIG.md``.
"""

from __future__ import annotations

import copy
import logging
import os
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, Optional, Tuple

import yaml

logger = logging.getLogger(__name__)

AI_CONFIG_FILENAME = '.ai.yaml'
CONFIG_VERSION = 1
SECRET_MASK = '********'

PROVIDER_NAMES = ('llama_cpp', 'ollama', 'openai', 'anthropic', 'jev', 'mock')
RESERVED_PROFILES = ('dm', 'npc', 'battle')
CONTROLLER_KINDS = ('ai', 'llm', 'hybrid', 'manual')
SCOPES = ('campaign', 'webapp')

_PROFILE_STR_KEYS = ('provider', 'base_url', 'model', 'api_key', 'api_key_env', 'label')
_PROFILE_INT_KEYS = ('context_window', 'timeout', 'max_tokens')
_ENTITY_SECTIONS = {
    'combat': {'controller': 'controller', 'provider': 'profile',
               'strategist_provider': 'profile', 'strategist': 'strategist_mode',
               'agent': 'profile'},
    'conversation': {'provider': 'profile'},
    'tasks': {'enabled': 'bool', 'provider': 'profile'},
}
_GLOBAL_SECTIONS = {
    'combat': {'npc_controller': 'controller', 'llm_provider': 'profile',
               'strategist_provider': 'profile', 'strategist': 'strategist_mode',
               'npc_agent': 'profile', 'force_llm': 'bool'},
    'conversation': {'enabled': 'bool', 'provider': 'profile'},
    'tasks': {
        'provider': 'profile',
        'autonomous_loops': 'bool',
        'background_llm': 'bool',
        'environment_ticks': 'bool',
        'goal_turn_seconds': 'int',
    },
}
# Per-entity key -> general default it falls back to.
_ENTITY_FALLBACK = {
    ('combat', 'controller'): ('combat', 'npc_controller'),
    ('combat', 'provider'): ('combat', 'llm_provider'),
    ('combat', 'agent'): ('combat', 'npc_agent'),
    ('combat', 'strategist'): ('combat', 'strategist'),
    ('conversation', 'provider'): ('conversation', 'provider'),
    ('tasks', 'provider'): ('tasks', 'provider'),
}
# Named agent bundles (the ``agents:`` top-level section): one place where a
# controller kind + provider profiles + standing directives are packaged and
# then referenced by name from npcs/sidekicks/the battle UI (like opencode /
# openclaw agent configs).
_AGENT_STR_KEYS = ('label', 'provider', 'strategist_provider', 'strategist', 'directives')

# ``combat.strategist``: how much planning the hybrid strategist does.
# ``auto`` (default) follows each creature's intelligence score
# (natural20.utils.combat_intelligence tiers: a wolf gets no plan at all).
_STRATEGIST_ALWAYS = ('always', 'on', 'yes', 'force', 'forced')
_STRATEGIST_OFF = ('off', 'never', 'no', 'disable', 'disabled')
STRATEGIST_MODES = ('auto', 'always', 'off')

_ENV_PROVIDER_VARS = {
    'llama_cpp': ('LLAMA_CPP_BASE_URL', 'LLAMA_CPP_MODEL', 'LLAMA_CPP_API_KEY'),
    'ollama': ('OLLAMA_BASE_URL', 'OLLAMA_MODEL', None),
    'openai': ('OPENAI_BASE_URL', 'OPENAI_MODEL', 'OPENAI_API_KEY'),
    'anthropic': (None, 'ANTHROPIC_MODEL', 'ANTHROPIC_API_KEY'),
    'jev': ('TYPESAFE_BASE_URL', 'TYPESAFE_MODEL', 'TYPESAFE_API_KEY'),
    'mock': (None, None, None),
}
_DISABLED = frozenset({'0', 'false', 'no', 'off', 'disabled'})


def normalize_provider_name(name: Any) -> Optional[str]:
    value = str(name or '').strip().lower().replace('.', '_').replace('-', '_')
    if value in ('llamacpp',):
        value = 'llama_cpp'
    return value or None


def webapp_config_path() -> Path:
    override = os.environ.get('N20_AI_CONFIG_PATH')
    if override and override.strip():
        return Path(override).expanduser()
    return Path(__file__).resolve().parent / AI_CONFIG_FILENAME


def campaign_config_path(campaign_root: Optional[str]) -> Optional[Path]:
    if not campaign_root:
        return None
    return Path(campaign_root) / AI_CONFIG_FILENAME


def _load_yaml(path: Optional[Path]) -> Dict[str, Any]:
    if path is None or not path.is_file():
        return {}
    try:
        with path.open(encoding='utf-8') as fh:
            data = yaml.safe_load(fh) or {}
    except (OSError, yaml.YAMLError) as exc:
        logger.error("[AI config] Failed to read %s: %s", path, exc)
        return {}
    return data if isinstance(data, dict) else {}


def deep_merge(base: Dict[str, Any], override: Dict[str, Any]) -> Dict[str, Any]:
    merged = copy.deepcopy(base)
    for key, value in (override or {}).items():
        if value is None:
            continue
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = deep_merge(merged[key], value)
        else:
            merged[key] = copy.deepcopy(value)
    return merged


def _dig(data: Dict[str, Any], dotted: str) -> Any:
    node: Any = data
    for part in dotted.split('.'):
        if not isinstance(node, dict) or part not in node:
            return None
        node = node[part]
    return node


def _coerce(kind: str, value: Any) -> Any:
    if value is None or value == '':
        return None
    if kind == 'bool':
        if isinstance(value, bool):
            return value
        return str(value).strip().lower() not in _DISABLED
    if kind == 'int':
        try:
            return int(value)
        except (TypeError, ValueError):
            return None
    if kind == 'controller':
        value = str(value).strip().lower()
        if value.startswith('agent:'):
            return value if value[len('agent:'):].strip() else None
        return value if value in CONTROLLER_KINDS else None
    if kind == 'strategist_mode':
        value = str(value).strip().lower()
        if value in _STRATEGIST_ALWAYS:
            return 'always'
        if value in _STRATEGIST_OFF:
            return 'off'
        if value in ('auto', 'default', 'intelligence', ''):
            return 'auto'
        return None
    if kind == 'profile':
        value = str(value).strip()
        return value or None
    return value


def _sanitize_profile(raw: Any) -> Dict[str, Any]:
    if not isinstance(raw, dict):
        return {}
    out: Dict[str, Any] = {}
    for key in _PROFILE_STR_KEYS:
        value = raw.get(key)
        if value is None or str(value).strip() == '':
            continue
        out[key] = str(value).strip()
    if 'provider' in out:
        out['provider'] = normalize_provider_name(out['provider'])
        if out['provider'] not in PROVIDER_NAMES:
            raise ValueError(f"Unknown provider {raw.get('provider')!r}; expected one of {', '.join(PROVIDER_NAMES)}")
    for key in _PROFILE_INT_KEYS:
        value = _coerce('int', raw.get(key))
        if value is not None:
            out[key] = value
    if 'enabled' in raw and raw.get('enabled') is not None:
        out['enabled'] = _coerce('bool', raw.get('enabled'))
    return out


def _sanitize_section(raw: Any, schema: Dict[str, str]) -> Dict[str, Any]:
    if not isinstance(raw, dict):
        return {}
    out = {}
    for key, kind in schema.items():
        value = _coerce(kind, raw.get(key))
        if value is not None:
            out[key] = value
    return out


def _sanitize_entity(raw: Any) -> Dict[str, Any]:
    if not isinstance(raw, dict):
        return {}
    out = {}
    for section, schema in _ENTITY_SECTIONS.items():
        cleaned = _sanitize_section(raw.get(section), schema)
        if cleaned:
            out[section] = cleaned
    return out


def _sanitize_agent(raw: Any) -> Dict[str, Any]:
    """Validate one ``agents:`` bundle: controller kind + profile references +
    free-text label/directives. Profiles are reference names, resolved later
    against ``providers:`` (unknown names simply inherit the default chain)."""
    if not isinstance(raw, dict):
        return {}
    out: Dict[str, Any] = {}
    for key in _AGENT_STR_KEYS:
        value = raw.get(key)
        if value is None or str(value).strip() == '':
            continue
        out[key] = str(value).strip()
    if raw.get('controller') not in (None, ''):
        controller = _coerce('controller', raw.get('controller'))
        if controller is None:
            raise ValueError(
                f"Unknown agent controller {raw.get('controller')!r}; "
                f"expected one of {', '.join(CONTROLLER_KINDS)}")
        out['controller'] = controller
    return out


def sanitize_layer(raw: Any) -> Dict[str, Any]:
    """Validate a layer payload; unknown keys are dropped, bad provider names raise."""
    if not isinstance(raw, dict):
        return {}
    out: Dict[str, Any] = {'version': CONFIG_VERSION}
    providers = {}
    for name, profile in (raw.get('providers') or {}).items():
        name = str(name or '').strip()
        cleaned = _sanitize_profile(profile)
        if name and cleaned:
            providers[name] = cleaned
    if providers:
        out['providers'] = providers
    agents = {}
    for name, definition in (raw.get('agents') or {}).items():
        name = str(name or '').strip()
        cleaned = _sanitize_agent(definition)
        if name and cleaned:
            agents[name] = cleaned
    if agents:
        out['agents'] = agents
    for section, schema in _GLOBAL_SECTIONS.items():
        cleaned = _sanitize_section(raw.get(section), schema)
        if cleaned:
            out[section] = cleaned
    sidekicks = _sanitize_entity(raw.get('sidekicks'))
    if sidekicks:
        out['sidekicks'] = sidekicks
    npcs = {}
    for key, settings in (raw.get('npcs') or {}).items():
        key = str(key or '').strip()
        cleaned = _sanitize_entity(settings)
        if key and cleaned:
            npcs[key] = cleaned
    if npcs:
        out['npcs'] = npcs
    return out


def mask_layer(layer: Dict[str, Any]) -> Dict[str, Any]:
    masked = copy.deepcopy(layer or {})
    for profile in (masked.get('providers') or {}).values():
        if isinstance(profile, dict) and profile.get('api_key'):
            profile['api_key'] = SECRET_MASK
    return masked


def _restore_masked_secrets(new_layer: Dict[str, Any], old_layer: Dict[str, Any]) -> None:
    old_providers = (old_layer or {}).get('providers') or {}
    for name, profile in (new_layer.get('providers') or {}).items():
        if profile.get('api_key') == SECRET_MASK:
            previous = (old_providers.get(name) or {}).get('api_key')
            if previous:
                profile['api_key'] = previous
            else:
                profile.pop('api_key', None)


def _env_enabled(name: str, default: str = '1') -> bool:
    return os.environ.get(name, default).strip().lower() not in _DISABLED


def _env_profile(provider: Optional[str], *, prefix: str = '') -> Dict[str, Any]:
    provider = normalize_provider_name(provider) or 'llama_cpp'
    url_var, model_var, key_var = _ENV_PROVIDER_VARS.get(provider, (None, None, None))

    def first(*names):
        for name in names:
            if name and os.environ.get(name):
                return os.environ.get(name)
        return None

    up = provider.upper()
    base_url = first(f'{prefix}BASE_URL' if prefix else None, f'{prefix}{up}_BASE_URL' if prefix else None, url_var)
    model = first(f'{prefix}MODEL' if prefix else None, f'{prefix}{up}_MODEL' if prefix else None, model_var,
                  'TYPESAFE_DEFAULT_MODEL' if provider == 'jev' else None)
    api_key = first(f'{prefix}API_KEY' if prefix else None, f'{prefix}{up}_API_KEY' if prefix else None, key_var)
    profile = {'provider': provider}
    if base_url:
        profile['base_url'] = base_url
    if model:
        profile['model'] = model
    profile['api_key_set'] = bool(api_key)
    return profile


def env_summary() -> Dict[str, Any]:
    """Read-only view of what environment variables configure (shown as fallbacks in the UI)."""
    providers = {'dm': _env_profile(os.environ.get('LLM_PROVIDER', 'llama_cpp'))}
    if _env_enabled('NPC_LLM_ENABLED'):
        providers['npc'] = _env_profile(os.environ.get('NPC_LLM_PROVIDER', 'ollama'), prefix='NPC_')
    battle = os.environ.get('BATTLE_LLM_PROVIDER', '').strip()
    if battle:
        providers['battle'] = _env_profile(battle, prefix='BATTLE_TYPESAFE_')
    return {
        'providers': providers,
        'combat': {
            'force_llm': _env_enabled('NPC_LLM_COMBAT_ENABLED', '0'),
        },
        'conversation': {'enabled': _env_enabled('NPC_LLM_ENABLED')},
        'tasks': {
            'autonomous_loops': _env_enabled('N20_NPC_LOOPS'),
            'background_llm': _env_enabled('N20_NPC_BACKGROUND_LLM'),
            'environment_ticks': _env_enabled('N20_NPC_ENV_TICKS'),
            'goal_turn_seconds': int(os.environ.get('NPC_GOAL_TURN_SECONDS', '6') or 6),
        },
    }


class AiConfig:
    """Campaign + webapp ``.ai.yaml`` layers with merge, lookup and save helpers."""

    def __init__(self, campaign_root: Optional[str] = None, *, webapp_path: Optional[Path] = None,
                 game_session: Any = None):
        self.campaign_root = campaign_root
        self.game_session = game_session
        self.paths = {
            'campaign': campaign_config_path(campaign_root),
            'webapp': Path(webapp_path) if webapp_path else webapp_config_path(),
        }
        self._lock = threading.RLock()
        self.reload()

    def reload(self) -> None:
        with self._lock:
            self.layers = {scope: _load_yaml(path) for scope, path in self.paths.items()}
            self.merged = deep_merge(self.layers['webapp'], self.layers['campaign'])

    # -- generic lookup -------------------------------------------------
    def get(self, dotted: str, default: Any = None) -> Any:
        value = _dig(self.merged, dotted)
        return default if value is None else value

    def source_of(self, dotted: str) -> Optional[str]:
        for scope in ('campaign', 'webapp'):
            if _dig(self.layers.get(scope) or {}, dotted) is not None:
                return scope
        return None

    def resolve(self, dotted: str, *, legacy: Optional[Callable[[], Any]] = None,
                env: Optional[Callable[[], Any]] = None, default: Any = None) -> Tuple[Any, str]:
        """campaign .ai.yaml -> legacy campaign setting -> webapp .ai.yaml -> env -> default."""
        value = _dig(self.layers.get('campaign') or {}, dotted)
        if value is not None:
            return value, 'campaign'
        if legacy is not None:
            value = legacy()
            if value is not None:
                return value, 'legacy'
        value = _dig(self.layers.get('webapp') or {}, dotted)
        if value is not None:
            return value, 'webapp'
        if env is not None:
            value = env()
            if value is not None:
                return value, 'env'
        return default, 'default'

    # -- provider profiles ---------------------------------------------
    def profile(self, name: str) -> Optional[Dict[str, Any]]:
        profile = (self.merged.get('providers') or {}).get(name)
        if not isinstance(profile, dict) or not profile.get('provider'):
            return None
        profile = dict(profile)
        env_name = profile.get('api_key_env')
        if env_name and not profile.get('api_key') and os.environ.get(env_name):
            profile['api_key'] = os.environ.get(env_name)
        return profile

    def profile_names(self) -> list:
        names = list(RESERVED_PROFILES)
        for name in (self.merged.get('providers') or {}):
            if name not in names:
                names.append(name)
        return names

    # -- named agent bundles --------------------------------------------
    def agent(self, name: str) -> Optional[Dict[str, Any]]:
        definition = (self.merged.get('agents') or {}).get(name)
        return dict(definition) if isinstance(definition, dict) else None

    def agent_names(self) -> list:
        return list((self.merged.get('agents') or {}).keys())

    def agent_for_entity(self, entity) -> Tuple[Optional[str], Optional[Dict[str, Any]], str]:
        """``(agent_name, definition, source)`` for *entity*.

        Resolution: per-NPC ``combat.agent`` -> sidekick default -> campaign
        default ``combat.npc_agent``.
        """
        name, source = self.entity_setting(entity, 'combat', 'agent')
        if not name:
            return None, None, source
        name = str(name).strip()
        definition = self.agent(name)
        return (name, definition, source) if definition else (name, None, source)

    # -- per-entity settings -------------------------------------------
    def _entity_keys(self, entity) -> Iterable[str]:
        uid = getattr(entity, 'entity_uid', None)
        if uid:
            yield str(uid)
        npc_type = getattr(entity, 'npc_type', None)
        if npc_type:
            yield str(npc_type)

    def _is_sidekick(self, entity) -> bool:
        if self.game_session is None:
            return False
        try:
            from natural20.sidekick import is_in_party_sidekick
            return bool(is_in_party_sidekick(self.game_session, entity))
        except Exception:
            return False

    def entity_setting(self, entity, section: str, key: str) -> Tuple[Any, str]:
        """Per-NPC value -> sidekick defaults -> general default. Returns ``(value, source)``."""
        npcs = self.merged.get('npcs') or {}
        for entity_key in self._entity_keys(entity):
            value = _dig(npcs.get(entity_key) or {}, f'{section}.{key}')
            if value is not None:
                return value, f'npc:{entity_key}'
        if entity is not None and self._is_sidekick(entity):
            value = _dig(self.merged.get('sidekicks') or {}, f'{section}.{key}')
            if value is not None:
                return value, 'sidekicks'
        fallback = _ENTITY_FALLBACK.get((section, key))
        if fallback:
            value = _dig(self.merged, '.'.join(fallback))
            if value is not None:
                return value, 'default'
        return None, 'unset'

    # -- persistence ----------------------------------------------------
    def masked(self) -> Dict[str, Dict[str, Any]]:
        return {scope: mask_layer(layer) for scope, layer in self.layers.items()}

    def save_layer(self, scope: str, raw: Dict[str, Any]) -> Dict[str, Any]:
        if scope not in SCOPES:
            raise ValueError(f"scope must be one of {', '.join(SCOPES)}")
        path = self.paths.get(scope)
        if path is None:
            raise ValueError('No campaign is loaded; save to the webapp scope instead')
        layer = sanitize_layer(raw)
        with self._lock:
            _restore_masked_secrets(layer, self.layers.get(scope) or {})
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(path.suffix + '.tmp')
            with tmp.open('w', encoding='utf-8') as fh:
                fh.write('# Natural20 AI configuration (managed by the DM Console > AI Settings panel).\n')
                fh.write('# May contain API keys: keep it out of version control or use api_key_env.\n')
                yaml.safe_dump(layer, fh, sort_keys=False, default_flow_style=False)
            os.replace(tmp, path)
            try:
                os.chmod(path, 0o600)
            except OSError:
                pass
            self.reload()
        return layer


# ---------------------------------------------------------------------------
# Active config + runtime application
# ---------------------------------------------------------------------------

_active: Optional[AiConfig] = None
_profile_cache: Dict[str, Tuple[Dict[str, Any], Any]] = {}
_cache_lock = threading.Lock()


def get_ai_config() -> Optional[AiConfig]:
    return _active


def set_ai_config(config: Optional[AiConfig]) -> None:
    global _active
    _active = config
    with _cache_lock:
        _profile_cache.clear()


def provider_config_from_profile(profile: Dict[str, Any], *, role: str) -> Tuple[str, Dict[str, Any]]:
    provider = normalize_provider_name(profile.get('provider'))
    config: Dict[str, Any] = {}
    for key in ('base_url', 'model', 'api_key', 'context_window', 'timeout', 'max_tokens'):
        if profile.get(key) not in (None, ''):
            config[key] = profile[key]
    if provider == 'llama_cpp':
        config.setdefault('api_key', 'llama-cpp')
        if role in ('npc', 'task') and 'max_tokens' not in config:
            config['max_tokens'] = 320
    if role in ('npc', 'task') and 'timeout' not in config:
        from webapp.blueprints.helpers.llm_init import npc_llm_request_timeout
        config['timeout'] = npc_llm_request_timeout(provider)
    return provider, config


def _apply_context_limit(provider, role: str) -> None:
    try:
        from webapp.llm_context_budget import apply_context_limit_to_provider
        apply_context_limit_to_provider(provider, role=role)
    except Exception:
        logger.debug("[AI config] context limit not applied for %s", role, exc_info=True)


def apply_provider_role(handler, config: Optional[AiConfig], role: str) -> bool:
    """(Re)initialize one handler slot from ``.ai.yaml`` or, when unset, from env vars."""
    from webapp.blueprints.helpers import llm_init

    profile = config.profile(role) if config is not None else None
    if role == 'dm':
        if profile is not None:
            name, provider_config = provider_config_from_profile(profile, role='dm')
            if handler.initialize_provider(name, provider_config):
                _apply_context_limit(handler.current_provider, 'dm')
                return True
            logger.warning("[AI config] dm profile (%s) failed; falling back to env vars", name)
        return bool(llm_init.configure_llm_handler_from_environment(handler))
    if role == 'npc':
        handler.npc_provider = None
        if profile is not None:
            if profile.get('enabled') is False:
                return False
            name, provider_config = provider_config_from_profile(profile, role='npc')
            if handler.initialize_npc_provider(name, provider_config):
                if handler.npc_provider is not None:
                    _apply_context_limit(handler.npc_provider, 'npc')
                return True
            logger.warning("[AI config] npc profile (%s) failed; falling back to env vars", name)
        elif config is not None and config.get('conversation.enabled') is False:
            return False
        return bool(llm_init.configure_npc_provider_from_environment(handler))
    if role == 'battle':
        handler.battle_provider = None
        if profile is not None:
            if profile.get('enabled') is False:
                return False
            name, provider_config = provider_config_from_profile(profile, role='battle')
            if handler.initialize_battle_provider(name, provider_config):
                return True
            logger.warning("[AI config] battle profile (%s) failed; falling back to env vars", name)
        return bool(llm_init.configure_battle_provider_from_environment(handler))
    raise ValueError(f'Unknown provider role {role!r}')


def provider_for_profile(handler, name: Optional[str]):
    """Provider instance for a profile name (reserved slots or a cached custom profile)."""
    if handler is None or not name:
        return None
    if name == 'dm':
        return getattr(handler, 'current_provider', None)
    if name == 'npc':
        return getattr(handler, 'npc_provider', None) or getattr(handler, 'current_provider', None)
    if name == 'battle':
        fn = getattr(handler, 'battle_llm_provider', None)
        return fn() if callable(fn) else getattr(handler, 'current_provider', None)
    config = get_ai_config()
    profile = config.profile(name) if config is not None else None
    if profile is None or profile.get('enabled') is False:
        return None
    with _cache_lock:
        cached = _profile_cache.get(name)
        if cached is not None and cached[0] == profile:
            return cached[1]
    provider_name, provider_config = provider_config_from_profile(profile, role='task')
    try:
        provider = handler._instantiate_provider(provider_name)
        if not provider.initialize(provider_config):
            logger.error("[AI config] Profile %r (%s) failed to initialize", name, provider_name)
            return None
    except Exception as exc:
        logger.error("[AI config] Profile %r could not be created: %s", name, exc)
        return None
    with _cache_lock:
        _profile_cache[name] = (profile, provider)
    return provider


def entity_combat_controller(entity) -> Optional[str]:
    """Effective controller kind for *entity*.

    Precedence: explicit per-NPC ``combat.controller`` -> the referenced
    agent bundle's ``controller`` -> the campaign default
    ``combat.npc_controller``.
    """
    config = get_ai_config()
    if config is None or entity is None:
        return None
    value, source = config.entity_setting(entity, 'combat', 'controller')
    if is_controller_spec(value) and source not in ('default', 'unset'):
        return value
    _name, definition, _source = config.agent_for_entity(entity)
    if definition and definition.get('controller') in CONTROLLER_KINDS:
        return definition['controller']
    return value if is_controller_spec(value) else None


def combat_llm_provider_for(handler, entity=None):
    """Provider for an ``llm`` combat controller: per-NPC profile -> agent
    bundle ``provider`` -> combat default -> battle slot -> DM slot."""
    config = get_ai_config()
    profile = None
    if config is not None:
        if entity is not None:
            profile, source = config.entity_setting(entity, 'combat', 'provider')
            if source in ('default', 'unset'):
                # Nothing explicit for this NPC: an agent bundle's provider
                # takes precedence over the global combat default.
                _name, definition, _s = config.agent_for_entity(entity)
                profile = (definition or {}).get('provider') or profile
        else:
            profile = config.get('combat.llm_provider')
    provider = provider_for_profile(handler, profile) if profile else None
    if provider is not None:
        return provider
    fn = getattr(handler, 'battle_llm_provider', None)
    if callable(fn):
        return fn()
    return getattr(handler, 'current_provider', None)


def _resolve_restored_combat_provider(entity):
    """``LlmMcpController.provider_resolver``: rebinds controllers loaded from a save."""
    try:
        from webapp.blueprints.helpers.runtime_state import get_llm_handler
        handler = get_llm_handler()
    except Exception:
        return None
    if handler is None:
        return None
    return combat_llm_provider_for(handler, entity)


def strategist_llm_provider_for(handler, entity=None):
    """Generative provider for a ``hybrid`` combat controller's strategist.

    Per-NPC ``strategist_provider`` profile -> agent bundle
    ``strategist_provider`` -> ``combat.strategist_provider`` -> the DM
    provider. A JEV provider is never used here: JEV executes the hybrid
    controller's decisions but cannot write plans (its ``send_message`` only
    returns a note).
    """
    if handler is None:
        return None
    config = get_ai_config()
    if config is not None and entity is not None:
        profile, _source = config.entity_setting(entity, 'combat', 'strategist_provider')
    else:
        profile = None
    if not profile and config is not None and entity is not None:
        _name, definition, _s = config.agent_for_entity(entity)
        profile = (definition or {}).get('strategist_provider')
    if not profile and config is not None:
        profile = config.get('combat.strategist_provider')
    provider = provider_for_profile(handler, profile) if profile else None
    if provider is None:
        provider = getattr(handler, 'current_provider', None)
    if provider is not None:
        try:
            from webapp.llm_handler import JevProvider
            if isinstance(provider, JevProvider):
                return None
        except Exception:
            pass
    return provider


def _resolve_restored_strategist_provider(entity):
    """``HybridStrategistController.strategist_resolver``: rebind after a save."""
    try:
        from webapp.blueprints.helpers.runtime_state import get_llm_handler
        handler = get_llm_handler()
    except Exception:
        return None
    return strategist_llm_provider_for(handler, entity)


def strategist_mode_for(entity=None) -> str:
    """Hybrid planner mode: ``auto`` (follows the creature's INT tier),
    ``always`` (plan for every creature) or ``off`` (JEV executes with its own
    heuristics). Per-NPC ``combat.strategist`` -> agent bundle ``strategist``
    -> ``combat.strategist`` -> ``auto``."""
    config = get_ai_config()
    if config is None:
        return 'auto'
    mode = None
    if entity is not None:
        value, source = config.entity_setting(entity, 'combat', 'strategist')
        if source not in ('default', 'unset'):
            mode = value
        if not mode:
            _name, definition, _s = config.agent_for_entity(entity)
            mode = (definition or {}).get('strategist')
    mode = mode or config.get('combat.strategist')
    coerced = _coerce('strategist_mode', mode)
    return coerced if coerced in STRATEGIST_MODES else 'auto'


def stamp_strategist_mode(controller, entity=None) -> None:
    """Apply the configured ``combat.strategist`` mode to a hybrid controller.

    The entity's own YAML ``strategist:`` key still wins over the campaign
    ``auto`` default (engine-side precedence)."""
    if controller is None or not hasattr(controller, 'strategist_mode'):
        return
    mode = strategist_mode_for(entity)
    if mode in STRATEGIST_MODES:
        controller.strategist_mode = mode


def build_llm_combat_controller(game_session, handler, entity=None, kind='llm'):
    """Build an ``llm`` or ``hybrid`` combat controller with the right providers.

    - ``llm``: one provider for decisions (per-NPC profile -> agent bundle ->
      combat default -> battle provider -> DM provider), as before.
    - ``hybrid``: that same executor provider (typically JEV) plus a
      generative strategist provider for turn plans.

    When *entity* has a configured agent bundle, its directives and profile
    references are stamped onto the controller (``agent_name`` /
    ``agent_persona`` + ``state['agent_profile']``) so they survive saves.
    """
    from natural20.llm_controller import LlmMcpController, HybridStrategistController
    provider = combat_llm_provider_for(handler, entity) if handler is not None else None
    controller = None
    if (kind or '').lower() == 'hybrid':
        strategist = strategist_llm_provider_for(handler, entity)
        controller = HybridStrategistController(
            game_session, llm_provider=provider, strategist_provider=strategist)
    else:
        controller_class = LlmMcpController
        utils_module = sys.modules.get('webapp.utils')
        if utils_module is not None:
            controller_class = getattr(utils_module, 'LlmMcpController', controller_class)
        controller = controller_class(game_session, llm_provider=provider)
    stamp_agent_identity_for_entity(controller, entity)
    stamp_strategist_mode(controller, entity)
    return controller


# ---------------------------------------------------------------------- #
# Named agent bundles (``agents:`` in .ai.yaml)                           #
# ---------------------------------------------------------------------- #

def parse_controller_spec(spec) -> Tuple[str, Optional[str]]:
    """``'agent:<name>'`` -> ``('agent', name)``; otherwise ``('kind', kind)``."""
    value = str(spec or '').strip().lower()
    if value.startswith('agent:'):
        return 'agent', value[len('agent:'):].strip()
    return 'kind', value


def is_controller_spec(spec) -> bool:
    """True for ``manual``/``ai``/``llm``/``hybrid`` or ``agent:<configured>``."""
    kind_or_agent, value = parse_controller_spec(spec)
    if kind_or_agent == 'kind':
        return value in CONTROLLER_KINDS
    if not value:
        return False
    config = get_ai_config()
    return bool(config and config.agent(value))


def stamp_agent_identity(controller, agent_name: str, definition: Dict[str, Any]) -> None:
    """Record the agent bundle on the controller for display, prompt context
    (``agent_persona`` -> JEV / strategist context) and save-restore.

    The engine controller persists these attributes (``to_dict``) and rebinds
    profile references through ``profile_resolver`` after a load."""
    if controller is None or not agent_name:
        return
    controller.agent_name = agent_name
    controller.agent_persona = str((definition or {}).get('directives') or '').strip() or None
    controller.agent_profile = (str(definition['provider'])
                                if (definition or {}).get('provider') else None)
    controller.agent_strategist_profile = (str(definition['strategist_provider'])
                                           if (definition or {}).get('strategist_provider') else None)


def stamp_agent_identity_for_entity(controller, entity) -> None:
    """Stamp the entity's configured agent bundle (campaign ``combat.npc_agent``
    or per-NPC ``combat.agent``) onto a controller built by kind."""
    config = get_ai_config()
    if config is None or controller is None or entity is None:
        return
    name, definition, _source = config.agent_for_entity(entity)
    if definition:
        stamp_agent_identity(controller, name, definition)


def build_combat_controller_from_agent(game_session, handler, entity, agent_name):
    """Build the controller packaged by a named ``agents:`` bundle.

    Returns ``None`` when the bundle is unknown or asks for ``manual`` (the
    caller keeps its own web/manual controller logic). The controller carries
    ``agent_name`` / ``agent_persona`` and its profile references in
    ``state`` so a save/restore rebinds to the same profiles.
    """
    config = get_ai_config()
    definition = config.agent(agent_name) if config else None
    if not definition:
        return None
    kind = (definition.get('controller') or 'llm').lower()
    if kind == 'manual':
        return None
    if kind == 'ai':
        from natural20.generic_controller import GenericController
        controller = GenericController(game_session)
    else:
        provider = None
        if handler is not None and definition.get('provider'):
            provider = provider_for_profile(handler, definition['provider'])
        if provider is None:
            provider = combat_llm_provider_for(handler, entity) if handler is not None else None
        if kind == 'hybrid':
            from natural20.llm_controller import HybridStrategistController
            strategist = None
            if handler is not None and definition.get('strategist_provider'):
                strategist = provider_for_profile(handler, definition['strategist_provider'])
            if strategist is None:
                strategist = strategist_llm_provider_for(handler, entity)
            controller = HybridStrategistController(
                game_session, llm_provider=provider, strategist_provider=strategist)
        else:
            from natural20.llm_controller import LlmMcpController
            controller_class = LlmMcpController
            utils_module = sys.modules.get('webapp.utils')
            if utils_module is not None:
                controller_class = getattr(utils_module, 'LlmMcpController', controller_class)
            controller = controller_class(game_session, llm_provider=provider)
    stamp_agent_identity(controller, agent_name, definition)
    bundle_mode = _coerce('strategist_mode', definition.get('strategist'))
    if hasattr(controller, 'strategist_mode'):
        controller.strategist_mode = bundle_mode or strategist_mode_for(entity)
    return controller


def build_combat_controller_for_spec(game_session, handler, entity, spec):
    """Build a combat controller from a UI/MCP spec string.

    Accepted: ``manual`` | ``ai`` | ``llm`` | ``hybrid`` | ``agent:<name>``.
    Returns ``None`` for ``manual``/unknown agents so callers keep their
    existing manual-controller handling.
    """
    kind_or_agent, value = parse_controller_spec(spec)
    if kind_or_agent == 'agent':
        return build_combat_controller_from_agent(game_session, handler, entity, value)
    if value == 'ai':
        from natural20.generic_controller import GenericController
        controller = GenericController(game_session)
        stamp_agent_identity_for_entity(controller, entity)
        return controller
    if value in ('llm', 'hybrid'):
        return build_llm_combat_controller(game_session, handler, entity, kind=value)
    return None


def _resolve_saved_agent_profile(profile_name):
    """``LlmMcpController.profile_resolver``: rebind an agent bundle's profile
    after a save (profile names, not live providers, are persisted)."""
    try:
        from webapp.blueprints.helpers.runtime_state import get_llm_handler
        handler = get_llm_handler()
    except Exception:
        return None
    if handler is None or not profile_name:
        return None
    return provider_for_profile(handler, str(profile_name))


def install_combat_provider_resolver() -> None:
    from natural20.llm_controller import LlmMcpController, HybridStrategistController
    LlmMcpController.provider_resolver = staticmethod(_resolve_restored_combat_provider)
    LlmMcpController.profile_resolver = staticmethod(_resolve_saved_agent_profile)
    HybridStrategistController.strategist_resolver = staticmethod(_resolve_restored_strategist_provider)
    HybridStrategistController.provider_resolver = staticmethod(_resolve_restored_combat_provider)


def entity_tasks_enabled(entity) -> bool:
    config = get_ai_config()
    if config is None or entity is None:
        return True
    value, _source = config.entity_setting(entity, 'tasks', 'enabled')
    return value is not False


def make_npc_provider_resolver(handler, game) -> Callable[[Dict[str, Any]], Any]:
    """Resolver installed on ``LLMHandler`` to pick per-NPC conversation/task providers."""

    def resolve(context: Dict[str, Any]):
        config = get_ai_config()
        uid = (context or {}).get('entity_uid')
        if config is None or not uid:
            return None
        try:
            entity = game.get_entity_by_uid(uid)
        except Exception:
            entity = None
        if entity is None:
            return None
        profile = None
        if (context or {}).get('ai_role') == 'task':
            profile, _source = config.entity_setting(entity, 'tasks', 'provider')
        if not profile:
            profile, _source = config.entity_setting(entity, 'conversation', 'provider')
        return provider_for_profile(handler, profile) if profile else None

    return resolve


def apply_runtime_settings(game, config: Optional[AiConfig]) -> None:
    """Push non-provider settings (combat defaults, goal cadence) onto the game manager."""
    if game is None or config is None:
        return
    # Values the game booted with (index.json / env), restored when a setting is removed.
    baseline = getattr(game, '_ai_baseline', None)
    if baseline is None:
        baseline = {
            'npc_controller': getattr(game, 'npc_controller', None) or 'ai',
            'force_llm': bool(getattr(game, 'force_llm_npc_combat', False)),
            'goal_turn_seconds': getattr(game, 'goal_turn_seconds', 6),
        }
        game._ai_baseline = baseline
    controller, _source = config.resolve(
        'combat.npc_controller',
        legacy=lambda: getattr(game, 'ai_legacy_npc_controller', None),
        default=baseline['npc_controller'],
    )
    if controller in CONTROLLER_KINDS:
        game.npc_controller = controller
    force_llm, _source = config.resolve('combat.force_llm', default=baseline['force_llm'])
    game.force_llm_npc_combat = bool(force_llm)
    goal_seconds, _source = config.resolve('tasks.goal_turn_seconds', default=baseline['goal_turn_seconds'])
    if isinstance(goal_seconds, int) and goal_seconds > 0:
        game.goal_turn_seconds = goal_seconds


def configure_ai(handler, game=None, game_session=None, *, roles: Iterable[str] = RESERVED_PROFILES) -> AiConfig:
    """Load ``.ai.yaml`` layers, initialize provider slots, and install runtime hooks."""
    session = game_session or getattr(game, 'game_session', None)
    campaign_root = getattr(session, 'root_path', None) if session is not None else None
    config = AiConfig(campaign_root, game_session=session)
    set_ai_config(config)
    for role in roles:
        try:
            apply_provider_role(handler, config, role)
        except Exception:
            logger.exception("[AI config] Failed to apply %s provider", role)
    if game is not None:
        handler.npc_provider_resolver = make_npc_provider_resolver(handler, game)
        apply_runtime_settings(game, config)
    return config


def list_npcs(game) -> list:
    """Non-PC creatures on loaded maps, with their resolved AI settings (for the DM panel)."""
    from natural20.player_character import PlayerCharacter

    config = get_ai_config()
    seen = set()
    rows = []
    for map_name, battle_map in (getattr(game, 'maps', None) or {}).items():
        try:
            entities = list(battle_map.entities)
        except Exception:
            continue
        for entity in entities:
            uid = str(getattr(entity, 'entity_uid', '') or '')
            if not uid or uid in seen or isinstance(entity, PlayerCharacter):
                continue
            seen.add(uid)
            try:
                label = entity.label()
            except Exception:
                label = getattr(entity, 'name', uid)
            row = {
                'entity_uid': uid,
                'label': str(label),
                'npc_type': getattr(entity, 'npc_type', None),
                'map': map_name,
                'dialog': bool(getattr(entity, 'dialog', False)),
                'sidekick': bool(config._is_sidekick(entity)) if config is not None else False,
                'resolved': {},
            }
            if config is not None:
                for section, keys in _ENTITY_SECTIONS.items():
                    for key in keys:
                        value, source = config.entity_setting(entity, section, key)
                        row['resolved'][f'{section}.{key}'] = {'value': value, 'source': source}
            rows.append(row)
    rows.sort(key=lambda r: (not r['sidekick'], r['label'].lower()))
    return rows


def set_entity_override(config: AiConfig, scope: str, key: str, settings: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """Upsert (or delete when ``settings`` is falsy) one ``npcs`` entry in a layer."""
    key = str(key or '').strip()
    if not key:
        raise ValueError('key (entity_uid or npc type) is required')
    layer = copy.deepcopy(config.layers.get(scope) or {})
    npcs = dict(layer.get('npcs') or {})
    cleaned = _sanitize_entity(settings or {})
    if cleaned:
        npcs[key] = cleaned
    else:
        npcs.pop(key, None)
    layer['npcs'] = npcs
    return config.save_layer(scope, layer)


def config_payload(game=None, handler=None) -> Dict[str, Any]:
    """Everything the AI Settings panel needs (secrets masked)."""
    config = get_ai_config()
    payload: Dict[str, Any] = {
        'provider_names': list(PROVIDER_NAMES),
        'controller_kinds': list(CONTROLLER_KINDS),
        'reserved_profiles': list(RESERVED_PROFILES),
        'secret_mask': SECRET_MASK,
        'env': env_summary(),
    }
    if config is not None:
        payload.update({
            'paths': {scope: (str(path) if path else None) for scope, path in config.paths.items()},
            'layers': config.masked(),
            'effective': mask_layer(config.merged),
            'profiles': config.profile_names(),
            'agents': copy.deepcopy(config.merged.get('agents') or {}),
            'agent_names': config.agent_names(),
        })
    if handler is not None:
        status = {}
        for role, getter in (('dm', 'get_provider_info'), ('npc', 'get_npc_provider_info'),
                             ('battle', 'get_battle_provider_info')):
            fn = getattr(handler, getter, None)
            try:
                status[role] = fn() if callable(fn) else {}
            except Exception as exc:
                status[role] = {'error': str(exc)}
        payload['status'] = status
    if game is not None:
        payload['npcs'] = list_npcs(game)
        payload['runtime'] = {
            'npc_controller': getattr(game, 'npc_controller', None),
            'force_llm': bool(getattr(game, 'force_llm_npc_combat', False)),
            'goal_turn_seconds': getattr(game, 'goal_turn_seconds', None),
        }
    return payload


def save_and_apply(handler, game, scope: str, raw: Dict[str, Any]) -> Dict[str, Any]:
    """Persist a layer, then re-initialize only the provider slots whose settings changed."""
    config = get_ai_config()
    if config is None:
        raise ValueError('AI configuration is not initialized')
    before = copy.deepcopy(config.merged)
    config.save_layer(scope, raw)
    return reapply(handler, game, before)


def reapply(handler, game, before: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    config = get_ai_config()
    roles = list(RESERVED_PROFILES) if before is None else changed_provider_roles(before, config.merged)
    with _cache_lock:
        _profile_cache.clear()
    results = {}
    for role in roles:
        try:
            results[role] = apply_provider_role(handler, config, role)
        except Exception as exc:
            logger.exception("[AI config] Failed to apply %s provider", role)
            results[role] = False
            results[f'{role}_error'] = str(exc)
    if game is not None:
        apply_runtime_settings(game, config)
    return results


def test_profile(handler, profile: Dict[str, Any], *, name: Optional[str] = None) -> Dict[str, Any]:
    """Instantiate a provider from a (possibly unsaved) profile and try to initialize it."""
    cleaned = _sanitize_profile(profile)
    if not cleaned.get('provider'):
        raise ValueError('provider is required')
    if cleaned.get('api_key') in (None, SECRET_MASK) and name:
        config = get_ai_config()
        saved = config.profile(name) if config is not None else None
        if saved and saved.get('api_key'):
            cleaned['api_key'] = saved['api_key']
    if cleaned.get('api_key') == SECRET_MASK:
        cleaned.pop('api_key')
    if not cleaned.get('api_key') and cleaned.get('api_key_env'):
        cleaned['api_key'] = os.environ.get(cleaned['api_key_env']) or None
    provider_name, provider_config = provider_config_from_profile(cleaned, role='test')
    provider = handler._instantiate_provider(provider_name)
    ok = bool(provider.initialize(provider_config))
    result = {
        'success': ok,
        'provider': provider_name,
        'model': getattr(provider, 'current_model', None) or getattr(provider, 'model', None),
    }
    models = getattr(provider, 'available_models', None)
    if isinstance(models, (list, tuple)):
        result['available_models'] = list(models)[:50]
    return result


# ---------------------------------------------------------------------------
# Live endpoint status (DM Console > AI Settings > Live endpoints)
#
# Which provider instance each role slot is *actually* running right now —
# endpoint URL, model, masked key source and the last recorded call error —
# so a DM can debug "Error communicating with llama.cpp" without grepping the
# server console.
# ---------------------------------------------------------------------------

#: (role, display label) shown in the DM Console Live endpoints table.
LIVE_ROLES = (
    ('dm', 'DM narration'),
    ('npc', 'NPC conversation'),
    ('battle', 'Combat decisions'),
    ('strategist', 'Hybrid strategist'),
)


def _live_role_providers(handler) -> Dict[str, Any]:
    """Provider instance behind each role slot (mirrors the runtime resolvers)."""
    if handler is None:
        return {}
    dm = getattr(handler, 'current_provider', None)
    npc = getattr(handler, 'npc_provider', None)
    battle_fn = getattr(handler, 'battle_llm_provider', None)
    battle = battle_fn() if callable(battle_fn) else getattr(handler, 'current_provider', None)
    try:
        strategist = strategist_llm_provider_for(handler, None)
    except Exception:
        strategist = None
    return {'dm': dm, 'npc': npc or dm, 'battle': battle, 'strategist': strategist}


def _api_key_source(profile: Optional[Dict[str, Any]], provider) -> str:
    """Where a role's API key comes from, without ever exposing the value."""
    env_var = (profile or {}).get('api_key_env')
    if env_var:
        return f'env:{env_var}' if os.environ.get(env_var) else f'env:{env_var} (unset!)'
    if getattr(provider, 'api_key', None):
        return 'set'
    if type(provider).__name__ in ('OpenAIProvider', 'AnthropicProvider'):
        return 'none'
    return 'default'


def live_status(handler) -> Dict[str, Any]:
    """Per-role live provider endpoints (no network calls, secrets masked)."""
    config = get_ai_config()
    providers = _live_role_providers(handler)
    roles: Dict[str, Any] = {}
    for role, label in LIVE_ROLES:
        provider = providers.get(role)
        profile_name: Optional[str] = role
        note = None
        if role == 'npc':
            if getattr(handler, 'npc_provider', None) is None:
                profile_name, note = 'dm', 'npc slot unset - falls back to dm'
        elif role == 'battle':
            profile_name = (config.get('combat.llm_provider') if config else None) or 'battle'
            if getattr(handler, 'battle_provider', None) is None:
                profile_name = profile_name if profile_name != 'battle' else 'dm'
                note = 'battle slot unset - falls back to combat default / dm'
        elif role == 'strategist':
            configured = config.get('combat.strategist_provider') if config else None
            profile_name = configured or 'dm'
            if not configured:
                note = 'combat.strategist_provider unset - falls back to dm'
        profile = config.profile(profile_name) if (config is not None and profile_name) else None
        entry: Dict[str, Any] = {
            'label': label,
            'profile': profile_name,
            'initialized': provider is not None,
            'provider': type(provider).__name__ if provider is not None else None,
            'base_url': getattr(provider, 'base_url', None),
            'model': getattr(provider, 'current_model', None) or getattr(provider, 'model', None),
            'timeout_s': getattr(provider, 'request_timeout', None),
            'api_key': _api_key_source(profile, provider) if provider is not None else None,
        }
        context_window = getattr(provider, 'context_window', None)
        if context_window:
            entry['context_window'] = context_window
        last_error = getattr(provider, 'last_error', None)
        if isinstance(last_error, dict):
            entry['last_error'] = dict(last_error)
        if note:
            entry['note'] = note
        roles[role] = entry
    return {'roles': roles, 'checked_at': time.time()}


def _extract_probe_models(data: Any) -> list:
    if not isinstance(data, dict):
        return []
    models = []
    for item in (data.get('data') or data.get('models') or []):
        model_id = (item.get('id') or item.get('name') or item.get('model')
                    if isinstance(item, dict) else item)
        if model_id:
            models.append(str(model_id))
    return models[:20]


def test_live_endpoint(provider) -> Dict[str, Any]:
    """Probe a live provider instance's endpoint (model list only, no chat)."""
    result: Dict[str, Any] = {'ok': False, 'url': None, 'error': None, 'models': []}
    if provider is None:
        result['error'] = 'provider not initialized'
        return result
    import requests

    name = type(provider).__name__
    try:
        timeout = min(int(getattr(provider, 'request_timeout', None) or 10), 15)
    except (TypeError, ValueError):
        timeout = 10
    try:
        if name == 'MockProvider':
            result.update({'ok': True, 'url': 'mock://', 'elapsed_ms': 0})
            return result
        if name in ('LlamaCppProvider', 'JevProvider'):
            url = f"{getattr(provider, 'base_url', '').rstrip('/')}/v1/models"
            headers = {'Authorization': f"Bearer {getattr(provider, 'api_key', None) or 'llama-cpp'}"}
        elif name == 'OllamaProvider':
            url = f"{getattr(provider, 'base_url', '').rstrip('/')}/api/tags"
            headers = {}
        elif name == 'OpenAIProvider':
            url = 'https://api.openai.com/v1/models'
            headers = {'Authorization': f"Bearer {getattr(provider, 'api_key', None) or ''}"}
        elif name == 'AnthropicProvider':
            url = 'https://api.anthropic.com/v1/models'
            headers = {'x-api-key': getattr(provider, 'api_key', None) or '',
                       'anthropic-version': '2023-06-01'}
        else:
            result['error'] = f'no endpoint probe for {name}'
            return result
        result['url'] = url
        started = time.monotonic()
        response = requests.get(url, headers=headers, timeout=timeout)
        result['elapsed_ms'] = round((time.monotonic() - started) * 1000.0, 1)
        if response.status_code < 400:
            result['ok'] = True
            try:
                result['models'] = _extract_probe_models(response.json())
            except Exception:
                pass
        else:
            body = (response.text or '').strip()
            result['error'] = f"HTTP {response.status_code}" + (f": {body[:200]}" if body else '')
    except Exception as exc:
        result['error'] = str(exc)[:300]
    return result


def test_live_providers(handler) -> Dict[str, Any]:
    """Probe the endpoint behind every live role slot (shared instances probed once)."""
    providers = _live_role_providers(handler)
    cache: Dict[int, Dict[str, Any]] = {}
    out: Dict[str, Any] = {}
    for role, _label in LIVE_ROLES:
        provider = providers.get(role)
        key = id(provider) if provider is not None else None
        if key is not None and key in cache:
            out[role] = dict(cache[key], shared=True)
        else:
            result = test_live_endpoint(provider)
            if key is not None:
                cache[key] = result
            out[role] = dict(result)
    return out


def changed_provider_roles(before: Dict[str, Any], after: Dict[str, Any]) -> list:
    before_p = (before or {}).get('providers') or {}
    after_p = (after or {}).get('providers') or {}
    roles = [role for role in RESERVED_PROFILES if before_p.get(role) != after_p.get(role)]
    if (before or {}).get('conversation', {}).get('enabled') != (after or {}).get('conversation', {}).get('enabled'):
        if 'npc' not in roles:
            roles.append('npc')
    return roles


install_combat_provider_resolver()
