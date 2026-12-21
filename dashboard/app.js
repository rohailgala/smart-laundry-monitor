'use strict';
const $ = (id) => document.getElementById(id);
const state = { status: 'available', owner: '', queue: [], alerts: false, activity: [], elapsed: 18, finishedAt: null };
let dialogMode = 'load';
let toastTimer;
let demoTimer;
const copy = {
  available: {"title":"Available","description":"Ready for a new load.","action":"Start load","display":"READY"},
  running: {"title":"Running","description":"The washer is in use.","action":"Finish demo cycle","display":"WASH"},
  finished: {"title":"Finished","description":"Collect the clothes to free up the washer.","action":"Clothes collected","display":"DONE"},
  offline: {"title":"Offline","description":"Sensor disconnected. Check the washer in person.","action":"Choose demo state","display":"— —"},
};
function toast(message) { clearTimeout(toastTimer); $('toast').textContent = message; $('toast').hidden = false; toastTimer = setTimeout(() => { $('toast').hidden = true; }, 5000); }
function event(message, detail = '') {
  state.activity.unshift({ message, detail, time: new Date().toLocaleTimeString([], {hour:'numeric', minute:'2-digit'}) });
  state.activity = state.activity.slice(0, 4);
}
function render() {
  const c = copy[state.status];
  document.querySelector('.machine-card').dataset.state = state.status;
  $('status-title').textContent = c.title;
  $('status-description').textContent = c.description;
  $('main-action').replaceChildren(document.createTextNode(c.action + ' '));
  $('washer-display').textContent = c.display;
  $('cycle-info').hidden = !['running', 'finished'].includes(state.status);
  $('owner-name').textContent = state.owner || 'Roommate (demo)';
  $('owner-initial').textContent = (state.owner || 'R').charAt(0).toUpperCase();
  $('cycle-detail').textContent = state.status === 'finished' ? 'Ready to collect' : 'Current load';
  $('elapsed-time').textContent = state.elapsed + 'm';
  document.querySelectorAll('[data-demo-state]').forEach(b => b.setAttribute('aria-pressed', String(b.dataset.demoState === state.status)));
  $('notify-toggle').setAttribute('aria-pressed', String(state.alerts));
  $('notify-toggle').textContent = state.alerts ? 'On' : 'Off';
  $('queue-count').textContent = state.queue.length;
  const list = $('queue-list'); list.replaceChildren();
  if (!state.queue.length) {
    const empty = document.createElement('div'); empty.className = 'queue-empty';
    empty.textContent = 'No one waiting'; list.append(empty);
  }
  state.queue.forEach((name, i) => {
    const row = document.createElement('div'); row.className = 'queue-row';
    const number = document.createElement('span'); number.className = 'position'; number.textContent = String(i + 1).padStart(2, '0');
    const text = document.createElement('strong'); text.textContent = name;
    const remove = document.createElement('button'); remove.textContent = '×'; remove.setAttribute('aria-label', 'Remove ' + name + ' from demo queue');
    remove.onclick = () => { state.queue.splice(i, 1); event(name + ' left the queue'); render(); };
    row.append(number, text, remove); list.append(row);
  });
  $('join-queue').disabled = state.queue.length >= 7;
  $('join-queue').textContent = state.queue.length >= 7 ? 'Demo queue is full' : 'Join queue';
  $('activity-list').replaceChildren();
  state.activity.forEach(item => {
    const li = document.createElement('li');
    const dot = document.createElement('span'); dot.className = 'activity-dot'; dot.setAttribute('aria-hidden','true');
    const text = document.createElement('span'); text.className = 'event-copy'; text.textContent = item.message;
    const detail = document.createElement('small'); detail.textContent = item.detail; text.append(detail);
    const time = document.createElement('span'); time.className = 'event-time'; time.textContent = item.time;
    li.append(dot, text, time); $('activity-list').append(li);
  });
}
function changeStatus(next) {
  const previous = state.status;
  clearInterval(demoTimer);
  state.status = next;
  if (next === 'running') {
    state.owner ||= 'Roommate (demo)'; state.elapsed = 18;
    demoTimer = setInterval(() => { state.elapsed++; $('elapsed-time').textContent = state.elapsed + 'm'; }, 60000);
    event(state.owner + ' started a load', 'Simulated cycle · begins at 18 minutes elapsed');
  } else if (next === 'finished') {
    state.owner ||= 'Roommate (demo)'; state.elapsed = 42;
    event(state.owner + '’s cycle finished', 'Clothes still need to be collected');
    if (state.alerts && previous !== 'finished') $('alert').hidden = false;
  } else if (next === 'available') {
    event(previous === 'finished' ? 'Clothes collected. Washer available.' : 'Washer set to available', previous === 'finished' ? 'Manual confirmation in this demo' : 'Simulated state');
    state.owner = ''; $('alert').hidden = true;
  } else {
    event('Sensor connection lost', 'Machine status is unknown · simulated outage'); $('alert').hidden = true;
  }
  if (next !== 'finished') $('alert').hidden = true;
  render();
}
function openName(mode) {
  dialogMode = mode;
  $('dialog-title').textContent = mode === 'load' ? 'Whose load is it?' : 'Save your place.';
  $('dialog-description').textContent = mode === 'load' ? 'Add a name for this simulated load.' : 'Add a name to the demo household queue.';
  $('dialog-submit').textContent = mode === 'load' ? 'Start demo load' : 'Join demo queue';
  $('person-name').value = ''; $('person-name').setCustomValidity('');
  $('name-dialog').showModal(); $('person-name').focus();
}
$('main-action').onclick = () => {
  if (state.status === 'available') openName('load');
  else if (state.status === 'running') changeStatus('finished');
  else if (state.status === 'finished') { changeStatus('available'); toast(state.queue.length ? state.queue[0] + ' is next in the demo queue.' : 'Clothes collected. The washer is available.'); }
  else { document.querySelector('.demo-controls').scrollIntoView({behavior:'smooth', block:'center'}); document.querySelector('[data-demo-state="available"]').focus({preventScroll:true}); toast('Choose a state to continue the simulation.'); }
};
$('join-queue').onclick = () => openName('queue');
$('person-name').oninput = () => $('person-name').setCustomValidity('');
$('name-form').onsubmit = (e) => {
  e.preventDefault(); const name = $('person-name').value.trim().replace(/\s+/g, ' ');
  if (!name) { $('person-name').setCustomValidity('Enter a display name.'); $('person-name').reportValidity(); return; }
  if (dialogMode === 'queue') {
    if (state.queue.some(n => n.toLowerCase() === name.toLowerCase()) || name.toLowerCase() === state.owner.toLowerCase()) {
      $('person-name').setCustomValidity('That name already has a load or a place in the queue.'); $('person-name').reportValidity(); return;
    }
    if (state.queue.length >= 7) { $('name-dialog').close(); toast('The demo queue is full.'); return; }
    state.queue.push(name); event(name + ' joined the queue'); render(); toast('Added to the demo queue in this browser.');
  } else {
    state.owner = name; state.queue = state.queue.filter(n => n.toLowerCase() !== name.toLowerCase()); changeStatus('running');
  }
  $('name-dialog').close();
};
document.querySelector('.dialog-close').onclick = () => $('name-dialog').close();
$('name-dialog').addEventListener('click', e => { if (e.target === $('name-dialog')) { const r = $('name-dialog').getBoundingClientRect(); if (e.clientX < r.left || e.clientX > r.right || e.clientY < r.top || e.clientY > r.bottom) $('name-dialog').close(); } });
document.querySelectorAll('[data-demo-state]').forEach(button => { button.onclick = () => { if (state.status !== button.dataset.demoState) changeStatus(button.dataset.demoState); }; });
$('notify-toggle').onclick = () => {
  state.alerts = !state.alerts;
  if (!state.alerts) $('alert').hidden = true;
  else if (state.status === 'finished') $('alert').hidden = false;
  render(); toast(state.alerts ? 'Demo alert enabled. It appears here, not on your phone.' : 'Demo alert disabled.');
};
$('dismiss-alert').onclick = () => { $('alert').hidden = true; };
$('reset-demo').onclick = () => {
  clearInterval(demoTimer); state.status = 'available'; state.owner = ''; state.queue = []; state.alerts = false; state.elapsed = 18; state.activity = [];
  $('alert').hidden = true; event('Washer is available', 'Demo started'); render(); toast('Demo reset.');
};
event('Washer is available', 'Demo started');
render();
