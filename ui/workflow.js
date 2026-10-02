/* Observed top-level node visits only. Arrows mean execution order, not planned edges. */
(() => {
  const panel = document.getElementById('workflow-view');
  const track = document.getElementById('workflow-track');
  const status = document.getElementById('workflow-status');
  const labels = {running: 'Running', finished: 'Finished', paused: 'Waiting for approval',
    needs_input: 'Needs input', failed: 'Failed', unknown: 'Connection lost — status unknown'};
  let visits = new Map();
  window.workflowView = {
    begin(resuming) {
      if (!resuming) {track.replaceChildren(); visits = new Map();}
      panel.hidden = false;
      status.textContent = resuming ? 'Resuming…' : 'Starting…';
    },
    event(event) {
      let visit = visits.get(event.id);
      if (!visit || (event.status === 'running' && visit.state !== 'running')) {
        if (track.children.length) {
          const arrow = document.createElement('span'); arrow.className = 'workflow-arrow';
          arrow.textContent = '→'; arrow.setAttribute('aria-hidden', 'true'); track.append(arrow);
        }
        const box = document.createElement('div'); box.className = 'workflow-node';
        const name = document.createElement('strong'), detail = document.createElement('small');
        name.textContent = event.node; box.append(name, detail); track.append(box);
        visit = {box, detail}; visits.set(event.id, visit);
        track.scrollLeft = track.scrollWidth;
      }
      visit.state = event.status; visit.box.dataset.status = event.status;
      visit.detail.textContent = labels[event.status] ?? event.status;
      status.textContent = `${event.node} · ${visit.detail.textContent}`;
    },
    end(interrupted) {
      // Interrupt is an actual graph outcome, not inferred from model text.
      if (interrupted) {
        for (const visit of visits.values()) if (visit.state === 'running') {
          visit.state = 'paused'; visit.box.dataset.status = 'paused'; visit.detail.textContent = labels.paused;
        }
      }
      status.textContent = interrupted ? 'Paused for approval' : 'Turn finished';
    },
    lost() {
      for (const visit of visits.values()) if (visit.state === 'running') {
        visit.state = 'unknown'; visit.box.dataset.status = 'unknown'; visit.detail.textContent = labels.unknown;
      }
      status.textContent = 'Request stopped — see chat status';
    },
    reset() {track.replaceChildren(); visits = new Map(); panel.hidden = true;}
  };
})();
