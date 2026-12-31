let state;
const node = id => document.getElementById(id);
const show = (id, value) => { node(id).textContent = value; };
function render(value) {
  state = value;
  for (const id of ['old-output', 'new-output', 'old-checks', 'new-checks', 'old-activation', 'new-activation',
    'old-labels', 'new-labels', 'transitions', 'decision', 'warning', 'provenance']) {
    show(id, value.display[id]);
  }
  node('save').disabled = !value.comparison || !!value.decision;
  show('status', value.decision ? 'Decision recorded. Automatic checks and human labels are unchanged.' : 'Review artifacts before recording a separate change decision.');
}
async function load() {
  node('save').disabled = true;
  try {
    const response = await fetch('/api/comparison', {headers: {'X-Review-Display': 'exact'}});
    if (!response.ok) throw new Error('Cannot read unchanged comparison evidence. Check local files.');
    render(await response.json());
  } catch (error) {
    state = null;
    for (const id of ['old-output', 'new-output', 'old-checks', 'new-checks', 'old-activation', 'new-activation', 'old-labels', 'new-labels', 'transitions', 'decision', 'provenance']) show(id, '');
    show('status', error.message);
  }
}
node('reload').addEventListener('click', load);
node('save').addEventListener('click', async () => {
  if (!state) return;
  node('save').disabled = true;
  try {
    const response = await fetch('/api/comparison/decision', {method: 'POST', headers: {
      'Content-Type': 'application/json', 'X-Review-Token': state.token, 'X-Review-Display': 'exact'}, body: JSON.stringify({
      state_sha256: state.state_sha256, choice: node('choice').value, note: node('note').value})});
    if (!response.ok) throw new Error(response.status === 409 ? 'Evidence changed. Reload before saving. Your note is kept.' : 'Decision not saved. Check the note and reload.');
    const value = await response.json();
    render({...value, token: state.token});
  } catch (error) { show('status', error.message); }
});
load();
