import { describe, expect, it } from 'vitest';

import { describeInstructionResponse } from './instructionPanel.js';

describe('describeInstructionResponse', () => {
  it('maps a committed step to the step kind with its label', () => {
    const info = describeInstructionResponse({
      status: 'step',
      steps: 2,
      step: { label: 'Attack the goblin' },
    });
    expect(info.kind).toBe('step');
    expect(info.text).toContain('Attack the goblin');
    expect(info.steps).toBe(2);
  });

  it('maps the done and end_turn loop-control sentinels', () => {
    expect(describeInstructionResponse({ status: 'done', reason: 'Nothing else fits.' }))
      .toEqual({ kind: 'done', text: 'Nothing else fits.' });
    expect(describeInstructionResponse({ status: 'end_turn' }).kind).toBe('end_turn');
  });

  it('treats waiting_for_reaction as a settled run', () => {
    const info = describeInstructionResponse({
      status: 'waiting_for_reaction',
      reason: 'The step opened a reaction prompt.',
    });
    expect(info.kind).toBe('done');
    expect(info.text).toContain('reaction prompt');
  });

  it('surfaces server error messages (off-turn 409, missing model 503)', () => {
    const offTurn = describeInstructionResponse({
      status: 'error',
      message: 'It is not your turn.',
    });
    expect(offTurn.kind).toBe('error');
    expect(offTurn.text).toBe('It is not your turn.');
  });

  it('treats transport failures and empty bodies as errors', () => {
    expect(describeInstructionResponse(null).kind).toBe('error');
    expect(describeInstructionResponse(undefined).kind).toBe('error');
    expect(describeInstructionResponse({}).kind).toBe('error');
    expect(describeInstructionResponse({ status: 'error' }).text)
      .toBe('The instruction stopped.');
  });
});
