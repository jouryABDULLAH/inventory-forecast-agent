/* Trace of the current chat: one group per turn, one card per node visit, and the state.
   Built from graph task events and the state snapshot the server sends with each result. */
(() => {
  const byId = id => document.getElementById(id);
  const turns = byId('trace-turns'), status = byId('trace-status'), empty = byId('trace-empty');
  const labels = {running: 'Running', finished: 'Finished', paused: 'Waiting for approval',
    needs_input: 'Needs input', failed: 'Failed', unknown: 'Status unknown'};
  const names = {
    phase: 'Phase', plan_id: 'Plan', task: 'Task', instructions: 'Steps', instruction_routes: 'Routes',
    instruction_idx: 'Next step index', next_step: 'Next node', specialist_instruction: 'Instruction',
    step_results: 'Step results', comparison_issues: 'Review issues', blocked_plan: 'Blocked plan',
    pending_email: 'Email draft', email_continuation: 'Waiting steps', response_language: 'Reply language',
    email_language: 'Email language', latest_user_message: 'Latest message',
  };
  let turn = null, count = 0, known = {}, previousSnapshot = {};

  function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined) node.textContent = text;
    return node;
  }
  function value(item) {
    // Lists render as bullet items; everything is text, never HTML.
    if (Array.isArray(item)) {
      const list = el('ul', 'trace-list');
      for (const line of item) {const li = el('li', '', line); li.dir = 'auto'; list.append(li);}
      return list;
    }
    const span = el('span', '', item); span.dir = 'auto'; return span;
  }
  const same = (a, b) => JSON.stringify(a) === JSON.stringify(b);
  function rows(pairs, className) {
    const list = el('dl', className);
    for (const [label, item, before] of pairs) {
      const dd = el('dd'); dd.append(value(item));
      if (before !== undefined && !same(before, item)) {
        const was = el('div', 'trace-was'); was.append('was ', value(before)); dd.append(was);
      }
      list.append(el('dt', '', label), dd);
    }
    return list;
  }
  function seconds(ms) {return ms < 100 ? '' : `${(ms / 1000).toFixed(1)}s`;}

  function setTurnStatus(state, text) {
    turn.item.dataset.status = state;
    turn.meta.textContent = [seconds(performance.now() - turn.started), text].filter(Boolean).join(' · ');
  }

  window.traceView = {
    begin(label) {
      if (turn) turn.details.open = false;  // Keep the newest turn in focus.
      count += 1; empty.hidden = true;
      const item = el('li', 'trace-turn'), details = el('details'), summary = el('summary');
      const title = el('span', 'turn-label', label); title.dir = 'auto';
      const meta = el('span', 'turn-meta');
      summary.append(el('span', 'turn-index', `Turn ${count}`), title, meta);
      const nodes = el('ol', 'trace-nodes');
      details.open = true; details.append(summary, nodes); item.append(details);
      turns.append(item);
      turn = {item, details, meta, nodes, visits: new Map(), started: performance.now()};
      setTurnStatus('running', 'Running');
      status.textContent = 'Running…';
    },
    event(event) {
      if (!turn) return;
      let visit = turn.visits.get(event.id);
      if (!visit || (event.status === 'running' && visit.state !== 'running')) {
        const item = el('li', 'trace-node'), details = el('details'), summary = el('summary');
        const headline = el('span', 'node-headline'); headline.dir = 'auto';
        const time = el('span', 'node-time');
        summary.append(el('span', 'node-dot'), el('span', 'node-name', event.node), headline, time);
        const body = el('div', 'node-body');
        details.append(summary, body); item.append(details); turn.nodes.append(item);
        visit = {item, headline, time, body, started: performance.now()};
        turn.visits.set(event.id, visit);
      }
      visit.state = event.status; visit.item.dataset.status = event.status;
      visit.headline.textContent = event.headline ?? labels[event.status] ?? event.status;
      if (event.status !== 'running') {
        visit.time.textContent = seconds(performance.now() - visit.started);
        visit.body.replaceChildren();
        if (event.facts?.length) visit.body.append(rows(event.facts, 'node-facts'));
        const changes = Object.entries(event.changes ?? {});
        if (changes.length) {
          visit.body.append(el('h4', '', 'State written'));
          visit.body.append(rows(changes.map(([key, item]) => [names[key] ?? key, item, known[key]]),
                                 'node-state'));
          for (const [key, item] of changes) known[key] = item;
        }
        if (!visit.body.children.length) visit.body.append(el('p', 'trace-quiet', 'No state written.'));
      }
      status.textContent = `${event.node} · ${labels[event.status] ?? event.status}`;
    },
    end(interrupted, snapshot) {
      if (!turn) return;
      if (interrupted) {
        for (const visit of turn.visits.values()) if (visit.state === 'running') {
          visit.state = 'paused'; visit.item.dataset.status = 'paused';
          visit.headline.textContent = labels.paused;
        }
      }
      setTurnStatus(interrupted ? 'paused' : 'finished', interrupted ? 'Paused for approval' : 'Finished');
      status.textContent = interrupted ? 'Paused for approval' : 'Turn finished';
      if (!snapshot) return;
      // The server snapshot is authoritative; changed keys are those that differ from the last turn.
      const entries = Object.entries(snapshot);
      const changed = entries.filter(([key, item]) => !same(previousSnapshot[key], item)).length;
      const block = el('details', 'trace-state'), summary = el('summary');
      summary.append('State after turn',
                     el('span', 'trace-changed', changed ? ` · ${changed} changed` : ' · unchanged'));
      const list = rows(entries.map(([key, item]) => [names[key] ?? key, item]), 'node-state');
      entries.forEach(([key, item], index) => {
        if (!same(previousSnapshot[key], item)) {
          list.children[index * 2].classList.add('changed');
          list.children[index * 2 + 1].classList.add('changed');
        }
      });
      block.append(summary, list); turn.details.append(block);
      previousSnapshot = snapshot; known = {...snapshot};
    },
    lost() {
      if (!turn) return;
      for (const visit of turn.visits.values()) if (visit.state === 'running') {
        visit.state = 'unknown'; visit.item.dataset.status = 'unknown';
        visit.headline.textContent = labels.unknown;
      }
      setTurnStatus('unknown', 'Stopped');
      status.textContent = 'Request stopped — see chat status';
    },
    reset() {
      turns.replaceChildren(); turn = null; count = 0; known = {}; previousSnapshot = {};
      empty.hidden = false; status.textContent = 'No activity yet';
    },
  };
  function setAll(open) {
    turns.querySelectorAll('details').forEach(details => {details.open = open;});
  }
  byId('trace-expand').onclick = () => setAll(true);
  byId('trace-collapse').onclick = () => setAll(false);
})();
