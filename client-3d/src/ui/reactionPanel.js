/**
 * Reaction windows in the 3D VTT (Counterspell, opportunity attacks, Shield,
 * weapon-hit spells, ...).
 *
 * The engine pauses mid-action and waits for `POST /reaction` before combat
 * can continue. The 2D view shows that window in a Bootstrap modal built from
 * the server-rendered `GET /reaction` fragment; the 3D client had neither, so a
 * counterspell prompt (or any other reaction) appeared as *nothing* and the
 * battle waited forever for an answer nobody was ever offered.
 *
 * Reusing the same server fragment gives every reaction type its prompt, its
 * options and its rules text for free, with no second implementation to keep
 * in sync.
 */

/**
 * True when the fragment offers *this* viewer options. Otherwise it is the
 * informational "waiting on a reaction for <someone else>" notice.
 */
export function reactionFragmentHasChoices(html) {
  return /name=["']reaction["']/.test(String(html || ''));
}

export function createReactionPanel({ getReactionHtml, postReaction, onResolved }) {
  let panelEl = null;
  let pillEl = null;
  let busy = false;

  function closePanel() {
    if (panelEl) {
      panelEl.remove();
      panelEl = null;
    }
  }

  function hidePill() {
    if (pillEl) {
      pillEl.remove();
      pillEl = null;
    }
  }

  /** Window is still open but the player dismissed it: keep a way back in. */
  function showPill() {
    if (pillEl) return;
    pillEl = document.createElement('button');
    pillEl.type = 'button';
    pillEl.className = 'vtt-3d-reaction-pill';
    pillEl.textContent = 'Reaction pending — click to answer';
    pillEl.addEventListener('click', () => {
      refresh().catch(() => {});
    });
    document.body.appendChild(pillEl);
  }

  function open(html) {
    const body = String(html || '').trim();
    if (!body) {
      // Nothing pending any more (already resolved, or resolved elsewhere).
      closePanel();
      hidePill();
      return false;
    }
    const hasChoices = reactionFragmentHasChoices(body);
    closePanel();

    panelEl = document.createElement('div');
    panelEl.className = 'vtt-3d-note-modal vtt-3d-reaction-modal';
    panelEl.innerHTML = `<div class="vtt-3d-note-modal-panel" role="dialog" aria-live="assertive">`
      + '<div class="vtt-3d-note-modal-header"><h2>Reaction</h2>'
      + '<button type="button" class="btn btn-xs vtt-3d-reaction-close" title="Close">✕</button></div>'
      + `<div class="vtt-3d-reaction-body">${body}</div>`
      + '</div>';
    document.body.appendChild(panelEl);

    panelEl.querySelector('.vtt-3d-reaction-close')?.addEventListener('click', () => {
      closePanel();
      if (hasChoices) showPill();
    });

    // The server fragment carries its own submit button + radios; answer with
    // the same form-encoded contract the 2D view posts.
    panelEl.querySelectorAll('button[type="submit"]').forEach((btn) => {
      btn.addEventListener('click', async (ev) => {
        ev.preventDefault();
        if (busy) return;
        const checked = panelEl.querySelector('input[name="reaction"]:checked');
        const choice = checked ? checked.value : 'no-reaction';
        busy = true;
        btn.disabled = true;
        try {
          await postReaction(choice);
          closePanel();
          hidePill();
          if (onResolved) onResolved();
        } finally {
          busy = false;
        }
      });
    });
    return true;
  }

  /** Pull the current pending window from the server and show it. */
  async function refresh() {
    const html = await getReactionHtml();
    return open(html);
  }

  return {
    open,
    refresh,
    isOpen: () => Boolean(panelEl),
    /** Full close (the window was resolved elsewhere / no longer pending). */
    close() {
      closePanel();
      hidePill();
    },
  };
}
