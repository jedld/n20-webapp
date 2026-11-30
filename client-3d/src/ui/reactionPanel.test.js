import { describe, expect, it } from 'vitest';

import { reactionFragmentHasChoices } from './reactionPanel.js';

describe('reactionFragmentHasChoices', () => {
  it('is true for a prompt that offers this viewer reaction options', () => {
    const counterspell = '<input type="radio" name="reaction" value="uid-1">'
      + '<input type="radio" id="no-reaction" name="reaction" value="no-reaction" checked>'
      + '<button type="submit" class="btn btn-primary">Submit Choice</button>';
    expect(reactionFragmentHasChoices(counterspell)).toBe(true);
  });

  it('is false for the notice shown to everyone else', () => {
    const html = '<h4>Waiting on a reaction (Counterspell) for Roran.</h4>';
    expect(reactionFragmentHasChoices(html)).toBe(false);
  });

  it('is false when no window is pending', () => {
    expect(reactionFragmentHasChoices('')).toBe(false);
    expect(reactionFragmentHasChoices('   ')).toBe(false);
    expect(reactionFragmentHasChoices(null)).toBe(false);
    expect(reactionFragmentHasChoices(undefined)).toBe(false);
  });
});
