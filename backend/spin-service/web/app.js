'use strict';
const $ = id => document.getElementById(id);
let state = null, mode = '', timer, polling = false, submitting = false;
const copy = {
  unknown: ['CHECK THE WASHER', 'A fresh connection.', 'The sensor has restarted. Check whether the washer is empty before making it available.', 'Confirm washer is empty', 'EMPTY?', 'Machine status needs confirmation'],
  available: ['READY FOR A LOAD', 'All yours.', 'The previous load has been collected. Add your name and arm the monitor before you start washing.', 'Set up my load', 'READY', 'Available for the household'],
  monitoring: ['WAITING FOR VIBRATION', 'Ready when you are.', 'Monitoring is armed. Start the washer using its own controls; sustained vibration will confirm the load.', 'Waiting for the washer', 'ARMED', 'Reserved · waiting for a load'],
  running: ['A LOAD IS IN PROGRESS', 'Doing its thing.', 'The sensor detected sustained vibration. Check back here instead of making a trip.', 'Wash in progress', 'WASH', 'In use · please wait'],
  checking: ['CHECKING FOR COMPLETION', 'A quiet moment.', 'The washer has gone quiet. The detector waits five minutes to avoid mistaking a pause for the end.', 'Checking the quiet period', 'CHECK', 'In use · completion not confirmed'],
  finished: ['CLOTHES READY TO COLLECT', 'Freshly finished.', 'The detector says the cycle is done. Take out your clothes, then confirm collection so the next person knows it’s free.', 'Clothes collected', 'DONE', 'Finished · awaiting collection'],
  offline: ['STATUS UNAVAILABLE', 'Out of touch.', 'The sensor connection is unavailable. Check the washer before using it. The laptop and USB bridge must stay connected.', 'Reconnect the sensor', '— —', 'Offline · machine status unknown'],
  sensor_error: ['SENSOR NEEDS ATTENTION', 'Let’s check the sensor.', 'Readings are missing or invalid. Check the sensor wiring. Quiet time is not counted while readings are missing.', 'Check the sensor', 'ERROR', 'Sensor error · status unknown']
};
function toast(text) { clearTimeout(timer); $('toast').textContent = text; $('toast').hidden = false; timer = setTimeout(() => $('toast').hidden = true, 6000); }
function loginNeeded() {
  state = null; $('sign-out').hidden = true;
  if (!$('login-dialog').open) $('login-dialog').showModal();
}
async function api(path, data) {
  const controller = new AbortController();
  const timeout = setTimeout(() => controller.abort(), 7000);
  try {
    const response = await fetch(path, {method: data === undefined ? 'GET' : 'POST', credentials: 'same-origin', cache: 'no-store',
      headers: data === undefined ? {} : {'Content-Type':'application/json', 'X-Spin-Request':'1'},
      body: data === undefined ? undefined : JSON.stringify(data), signal:controller.signal});
    const body = await response.json();
    if (response.status === 401 && path !== '/api/login') loginNeeded();
    if (!response.ok) throw new Error(body.error || 'Please try again.');
    return body;
  } finally { clearTimeout(timeout); }
}
function element(tag, text, className) { const e = document.createElement(tag); if (text) e.textContent = text; if (className) e.className = className; return e; }
function render() {
  if (!state) return;
  const c = copy[state.status] || copy.unknown;
  document.querySelector('.machine-card').dataset.state = state.status;
  ['status-tag','status-title','status-description','main-action','washer-display','bottom-status'].forEach((id,i) => $(id).textContent = c[i]);
  $('main-action').disabled = !!state.pending || !['available','unknown','finished'].includes(state.status);
  $('main-action').textContent = state.pending ? 'Waiting for sensor confirmation…' : c[3];
  $('connection').replaceChildren(element('i'), document.createTextNode(state.online ? 'Sensor connected' : 'Sensor offline'));
  $('action-note').textContent = state.pending ? 'The request expires if the sensor does not acknowledge it.' : 'These controls manage the monitor. Start the washer with its own controls.';
  const last = state.last_seen ? new Date(state.last_seen*1000).toLocaleTimeString([], {hour:'numeric',minute:'2-digit',second:'2-digit'}) : 'No readings yet';
  $('bottom-detail').textContent = state.status === 'checking' ? 'Quiet: ' + state.quiet_s + ' / 300s' : 'Last update: ' + last;
  $('service-note').textContent = state.online ? 'Connected to your household. Detection is based on one recorded wash; check the machine if a status seems wrong.' : 'Your household queue is shared. Machine status will appear when the Arduino and laptop bridge are connected.';
  $('cycle-info').hidden = !state.started_at && !state.owner;
  $('owner-name').textContent = state.owner || 'Unclaimed load';
  $('owner-initial').textContent = (state.owner || '?').charAt(0).toUpperCase();
  $('cycle-detail').textContent = state.status === 'finished' ? 'Ready to collect' : 'Current load';
  $('elapsed-time').textContent = state.started_at ? Math.max(0, Math.floor(((state.finished_at || state.server_time) - state.started_at) / 60)) + 'm' : '—';
  $('name-load').hidden = !['monitoring','running','checking','finished'].includes(state.status);
  $('name-load').textContent = state.owner ? 'Edit the load name' : 'Add a name to this load';
  $('art-caption').textContent = state.status === 'offline' ? 'Waiting for a connection.' : 'A little less laundry limbo.';
  $('alert').hidden = state.status !== 'finished';
  $('queue-count').textContent = state.queue.length;
  $('queue-list').replaceChildren();
  if (!state.queue.length) {
    const empty = element('div', '', 'queue-empty');
    empty.append(element('span', '↳'), element('p', 'No one’s waiting. Take the next spot.')); $('queue-list').append(empty);
  }
  state.queue.forEach((name,i) => {
    const row = element('div', '', 'queue-row');
    const remove = element('button', '×'); remove.setAttribute('aria-label', 'Remove ' + name + ' from queue');
    remove.onclick = () => action('leave',name);
    row.append(element('span',String(i+1).padStart(2,'0'),'position'), element('strong',name), remove); $('queue-list').append(row);
  });
  $('join-queue').disabled = state.queue.length >= 7;
  $('activity-list').replaceChildren();
  state.activity.slice(0,6).forEach(item => {
    const li = element('li'); li.append(element('span','','activity-dot'), element('span',item.message,'event-copy'),
      element('span',new Date(item.at*1000).toLocaleTimeString([], {hour:'numeric',minute:'2-digit'}),'event-time')); $('activity-list').append(li);
  });
  if (!state.activity.length) $('activity-list').append(element('li','Your first shared update will appear here.'));
  const notification = state.notification || {};
  $('notification-status').textContent = notification.status === 'sent' ? 'Latest alert sent to Telegram ✓' : notification.status === 'pending' ? 'Alert queued; retrying delivery if needed.' : notification.status === 'expired' ? 'An old alert could not be delivered. Check the machine.' : 'Alerts are automatic. Roommates can check this page.';
}
async function poll() {
  if (polling || $('login-dialog').open) return;
  polling = true;
  try { state = await api('/api/state'); $('sign-out').hidden = false; render(); }
  catch (e) {
    if (state) { state = {...state, status:'offline', online:false, pending:null}; render(); $('service-note').textContent = 'The dashboard cannot reach the server. Displayed queue information may be out of date.'; }
  } finally { polling = false; }
}
async function action(actionName,name='') {
  if (submitting) return;
  submitting = true;
  try { state = await api('/api/action',{action:actionName,name}); render(); $('name-dialog').close(); toast(state.pending ? 'Request sent. Waiting for the sensor.' : 'Household updated.'); }
  catch(e) { toast(e.message); }
  finally { submitting = false; }
}
function openName(nextMode) {
  mode = nextMode;
  const confirm = mode === 'collect';
  $('dialog-title').textContent = confirm ? (state.status === 'finished' ? 'Clothes out?' : 'Is the washer empty?') : mode === 'join' ? 'Save your place.' : 'Whose load is it?';
  $('dialog-description').textContent = confirm ? 'Confirm only after checking the washer and removing any clothes.' : mode === 'arm' ? 'This arms the monitor. You still start the washer using its own controls.' : 'Use a first name or nickname visible to your household.';
  $('person-name').hidden = confirm; $('person-name').required = !confirm;
  document.querySelector('label[for="person-name"]').hidden = confirm;
  $('person-name').value = mode === 'name' ? state.owner : '';
  $('dialog-submit').textContent = confirm ? 'I checked — the washer is empty' : mode === 'arm' ? 'Arm the monitor ↗' : mode === 'join' ? 'Join the queue ↗' : 'Save name';
  $('name-dialog').showModal();
}
$('main-action').onclick = () => { if (state) openName(state.status === 'available' ? 'arm' : 'collect'); };
$('join-queue').onclick = () => openName('join');
$('name-load').onclick = () => openName('name');
$('name-form').onsubmit = e => { e.preventDefault(); action(mode,$('person-name').value.trim()); };
document.querySelector('.dialog-close').onclick = () => $('name-dialog').close();
$('dismiss-alert').onclick = () => $('alert').hidden = true;
$('login-dialog').addEventListener('cancel', e => e.preventDefault());
$('login-form').onsubmit = async e => {
  e.preventDefault(); const button = e.submitter; button.disabled = true; $('login-error').textContent = '';
  try { await api('/api/login',{password:$('household-password').value}); $('household-password').value=''; $('login-dialog').close(); await poll(); }
  catch(error) { $('login-error').textContent = error.message; }
  finally { button.disabled = false; }
};
$('sign-out').onclick = async () => { try { await api('/api/logout',{}); loginNeeded(); } catch(e) { toast(e.message); } };
poll(); setInterval(poll,3000);
