const { setPath, getPath, inheritedValue, parseTri, escapeHtml } = require('./ai_config');

describe('ai_config panel helpers', () => {
  test('setPath creates nested values and prunes empty parents on clear', () => {
    const draft = {};
    setPath(draft, 'npcs.goblin.combat.controller', 'llm');
    expect(getPath(draft, 'npcs.goblin.combat.controller')).toBe('llm');
    setPath(draft, 'npcs.goblin.combat.controller', '');
    expect(draft).toEqual({});
  });

  test('setPath keeps siblings when clearing one key', () => {
    const draft = { providers: { dm: { provider: 'ollama', model: 'm' } } };
    setPath(draft, 'providers.dm.model', undefined);
    expect(draft).toEqual({ providers: { dm: { provider: 'ollama' } } });
  });

  test('setPath ignores clears for paths that do not exist', () => {
    const draft = { combat: { npc_controller: 'ai' } };
    setPath(draft, 'tasks.provider', '');
    expect(draft).toEqual({ combat: { npc_controller: 'ai' } });
  });

  test('inheritedValue walks webapp layer then env for campaign scope', () => {
    const state = {
      layers: { webapp: { combat: { npc_controller: 'llm' } } },
      env: { tasks: { goal_turn_seconds: 6 }, combat: { npc_controller: 'ai' } },
    };
    expect(inheritedValue(state, 'campaign', 'combat.npc_controller')).toEqual({ value: 'llm', source: 'webapp' });
    expect(inheritedValue(state, 'webapp', 'combat.npc_controller')).toEqual({ value: 'ai', source: 'env' });
    expect(inheritedValue(state, 'campaign', 'tasks.goal_turn_seconds')).toEqual({ value: 6, source: 'env' });
    expect(inheritedValue(state, 'campaign', 'tasks.provider')).toBeNull();
  });

  test('parseTri maps select values to booleans or inherit', () => {
    expect(parseTri('true')).toBe(true);
    expect(parseTri('false')).toBe(false);
    expect(parseTri('')).toBeUndefined();
  });

  test('escapeHtml neutralizes markup', () => {
    expect(escapeHtml('<b a="1">&</b>')).toBe('&lt;b a=&quot;1&quot;&gt;&amp;&lt;/b&gt;');
  });

  test('agentOptions lists configured and draft agent bundles with labels', () => {
    const { Panel } = require('./ai_config');
    const ctx = {
      state: { agent_names: ['brute', 'skirmish'], agents: { brute: { label: 'Brute' } } },
      draft: { agents: { local_agent: { controller: 'llm' } } },
    };
    const html = Panel.agentOptions.call(ctx, 'brute');
    expect(html).toContain('value="brute" selected');
    expect(html).toContain('Brute</option>');
    expect(html).toContain('value="skirmish"');
    expect(html).toContain('value="local_agent"');
    expect(html).toContain('<option value="">inherit</option>');
  });

  test('renderLiveStatus shows endpoints, key source and last error', () => {
    const { Panel } = require('./ai_config');
    const ctx = {
      live: {
        roles: {
          dm: { label: 'DM narration', profile: 'dm', initialized: true, provider: 'LlamaCppProvider',
                base_url: 'http://host:8080', model: 'm1', api_key: 'env:STRATA_API_KEY',
                last_error: { message: '404 Client Error', url: 'http://host:8080/v1/chat/completions', at: 1700000000 } },
          npc: { label: 'NPC conversation', profile: 'dm', initialized: true, provider: 'LlamaCppProvider',
                 base_url: 'http://host:8080', model: 'm1', api_key: 'set', note: 'npc slot unset - falls back to dm' },
          battle: { label: 'Combat decisions', profile: 'battle', initialized: false },
          strategist: { label: 'Hybrid strategist', profile: 'dm', initialized: true,
                        provider: 'LlamaCppProvider', base_url: 'http://host:8080', api_key: 'env:X (unset!)' },
        },
      },
      liveTests: { dm: { ok: false, error: 'HTTP 404: not found' } },
    };
    const html = Panel.renderLiveStatus.call(ctx);
    expect(html).toContain('http://host:8080');
    expect(html).toContain('404 Client Error');
    expect(html).toContain('npc slot unset');
    expect(html).toContain('not initialized');
    expect(html).toContain('env:X (unset!)');
    expect(html).toContain('probe failed: HTTP 404');
    expect(html).toContain('ai-live-test');
  });

  test('renderLiveStatus placeholder while loading', () => {
    const { Panel } = require('./ai_config');
    const html = Panel.renderLiveStatus.call({ live: null });
    expect(html).toContain('loading');
  });
});
