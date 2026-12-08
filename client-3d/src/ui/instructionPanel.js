/**
 * Player instructions in the 3D VTT (System One "Instruct" runs).
 *
 * The server-rendered action bar carries the same `.action-instruction`
 * button the 2D view uses, and the `/instruction` + `/instruction/step` +
 * `/instruction/stop` contract is identical (JSON bodies, per-run state kept
 * server-side per session). Without this panel the 3D client showed the
 * button but clicking it did nothing.
 *
 * Mirrors the 2D flow in engine.js: Run posts /instruction, then the panel
 * polls /instruction/step every 700 ms while the run is active. Once the run
 * is accepted the panel closes itself (and the host hides the action bar +
 * focuses the entity); remaining steps surface through the `onStep` callback
 * as toasts until the server reports done / end_turn / an error.
 */

/**
 * Normalize one /instruction or /instruction/step reply (also used for
 * transport failures, which arrive as plain objects without a status).
 * Returns { kind, text } where kind is 'step' | 'done' | 'end_turn' | 'error'.
 */
export function describeInstructionResponse(data) {
  const d = data && typeof data === 'object' ? data : {};
  if (d.status === 'step') {
    return { kind: 'step', text: '✓ ' + ((d.step && d.step.label) || 'action'), steps: d.steps };
  }
  if (d.status === 'done') {
    return { kind: 'done', text: d.reason || 'Done.' };
  }
  if (d.status === 'end_turn') {
    return { kind: 'end_turn', text: 'Ending the turn.' };
  }
  if (d.status === 'waiting_for_reaction') {
    // The step opened a reaction prompt (its own modal arrives over the
    // socket); the instruction run itself is over.
    return { kind: 'done', text: d.reason || 'Reaction required.' };
  }
  return { kind: 'error', text: d.message || d.reason || 'The instruction stopped.' };
}

export function createInstructionPanel({
  postJson,
  onResolved,
  onStep,
  onStarted,
} = {}) {
  let modalEl = null;
  let run = { active: false, timer: null, detached: false, text: null };

  function cancelTimer() {
    if (run.timer) {
      clearTimeout(run.timer);
      run.timer = null;
    }
  }

  function stopRun() {
    run.active = false;
    run.detached = false;
    run.text = null;
    cancelTimer();
  }

  function close() {
    stopRun();
    if (modalEl) {
      modalEl.remove();
      modalEl = null;
    }
  }

  function open(entityUid) {
    close();

    modalEl = document.createElement('div');
    modalEl.className = 'vtt-3d-note-modal vtt-3d-instruction-modal';
    modalEl.innerHTML = '<div class="vtt-3d-note-modal-panel" role="dialog" aria-label="Instruct">'
      + '<div class="vtt-3d-note-modal-header"><h2>Instruct &mdash; describe an intent</h2>'
      + '<button type="button" class="btn btn-xs vtt-3d-instruction-close" title="Close">✕</button></div>'
      + '<div class="vtt-3d-instruction-body">'
      + '<p class="vtt-3d-instruction-hint">Your decision model will carry this out one action at a time and stop when nothing else fits.</p>'
      + '<textarea class="vtt-3d-instruction-input" rows="3" placeholder="e.g. Open the door and walk into the room"></textarea>'
      + '<div class="vtt-3d-instruction-buttons">'
      + '<button type="button" class="btn btn-primary vtt-3d-instruction-run">Run</button>'
      + '<button type="button" class="btn btn-danger vtt-3d-instruction-stop" hidden>Stop</button>'
      + '</div>'
      + '<ul class="vtt-3d-instruction-log"></ul>'
      + '<div class="vtt-3d-instruction-status"></div>'
      + '</div>'
      + '</div>';
    document.body.appendChild(modalEl);

    const input = modalEl.querySelector('.vtt-3d-instruction-input');
    const runBtn = modalEl.querySelector('.vtt-3d-instruction-run');
    const stopBtn = modalEl.querySelector('.vtt-3d-instruction-stop');
    const logEl = modalEl.querySelector('.vtt-3d-instruction-log');
    const statusEl = modalEl.querySelector('.vtt-3d-instruction-status');
    setTimeout(() => input.focus(), 50);

    function addLog(text) {
      if (!modalEl) return;
      const li = document.createElement('li');
      li.textContent = text;
      logEl.appendChild(li);
      logEl.scrollTop = logEl.scrollHeight;
    }

    function setStatus(text) {
      if (!modalEl) return;
      statusEl.textContent = text;
    }

    function setRunning(running) {
      if (!modalEl) return;
      runBtn.disabled = running;
      input.disabled = running;
      runBtn.hidden = running;
      stopBtn.hidden = !running;
    }

    function finish(reason, { error = false } = {}) {
      const wasDetached = run.detached;
      stopRun();
      setRunning(false);
      if (wasDetached) {
        if (reason && onStep) onStep(reason, error);
      } else if (reason) {
        setStatus(reason);
      }
      if (onResolved) onResolved();
    }

    // Once the run is accepted the panel gets out of the way; the host hides
    // the action bar and focuses the entity (onStarted), and each step is
    // surfaced via onStep toasts.
    function detach() {
      if (run.detached) return;
      run.detached = true;
      if (modalEl) {
        modalEl.remove();
        modalEl = null;
      }
      if (onStarted) onStarted(entityUid, run.text);
    }

    function scheduleNext() {
      if (!run.active) return;
      run.timer = setTimeout(() => {
        run.timer = null;
        postJson('/instruction/step', {}).then(handle).catch(handle);
      }, 700);
    }

    function handle(data) {
      if (!run.active) return;
      const info = describeInstructionResponse(data);
      if (info.kind === 'step') {
        addLog(info.text);
        if (!run.detached) detach();
        if (onStep) onStep(info.text, false);
        scheduleNext();
        return;
      }
      if (info.kind === 'done') {
        addLog(info.text);
        finish(run.detached ? (data && data.reason) || 'Instruction finished.' : 'Instruction finished.');
        return;
      }
      if (info.kind === 'end_turn') {
        addLog(info.text);
        finish('Turn ended.');
        return;
      }
      finish(info.text, { error: true });
    }

    function start() {
      const instruction = String(input.value || '').trim();
      if (!instruction) {
        setStatus('Please describe what the character should do.');
        return;
      }
      logEl.innerHTML = '';
      setStatus('Starting...');
      run.active = true;
      run.text = instruction;
      setRunning(true);
      addLog(`Instruction: ${instruction}`);
      postJson('/instruction', { id: entityUid, instruction }).then(handle).catch(handle);
    }

    runBtn.addEventListener('click', start);
    input.addEventListener('keydown', (ev) => {
      if (ev.key === 'Enter' && (ev.ctrlKey || ev.metaKey)) {
        ev.preventDefault();
        if (!run.active) start();
      } else if (ev.key === 'Escape') {
        ev.preventDefault();
        if (run.active) postJson('/instruction/stop', {}).catch(() => {});
        close();
        if (onResolved) onResolved();
      }
    });
    stopBtn.addEventListener('click', () => {
      stopRun();
      setRunning(false);
      setStatus('Stopping...');
      postJson('/instruction/stop', {}).then(() => {
        setStatus('Stopped.');
        if (onResolved) onResolved();
      }).catch(() => {});
    });
    modalEl.querySelector('.vtt-3d-instruction-close').addEventListener('click', () => {
      if (run.active) postJson('/instruction/stop', {}).catch(() => {});
      close();
      if (onResolved) onResolved();
    });
  }

  return {
    open,
    close,
    isOpen: () => Boolean(modalEl),
  };
}
