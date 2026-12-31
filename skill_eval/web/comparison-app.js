let state;
const node = id => document.getElementById(id);
const show = (id, value) => { node(id).textContent = typeof value === 'string' ? value : JSON.stringify(value, null, 2); };
function render(value) {
  state = value;
  for (const side of ['old', 'new']) {
    const artifact = value.artifacts[side];
    show(side + '-output', artifact.output === null ? 'No recorded artifact. Execution state is unknown.' : artifact.output);
    show(side + '-checks', {automatic: artifact.evaluation, first_failure: artifact.runtime || artifact.first_failure});
    show(side + '-activation', artifact.activation);
    show(side + '-labels', artifact.human_labels || {});
  }
  show('transitions', value.comparison || 'Both selected results are required.');
  show('decision', value.decision || 'No change decision recorded.');
  show('warning', value.warning);
  show('provenance', {old: value.old, new: value.new, pair_sha256: value.pair_sha256, trials: value.trials,
    conditions: value.conditions, evidence: value.evidence, execution_approval: value.execution_approval, approved_case: value.approved_case, task_input: value.task_input,
    artifacts: {old: value.artifacts.old.provenance, new: value.artifacts.new.provenance}});
  node('save').disabled = !value.comparison || !!value.decision;
  show('status', value.decision ? 'Decision recorded. Automatic checks and human labels are unchanged.' : 'Review artifacts before recording a separate change decision.');
}
async function load() {
  node('save').disabled = true;
  try {
    const response = await fetch('/api/comparison');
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
      'Content-Type': 'application/json', 'X-Review-Token': state.token}, body: JSON.stringify({
      state_sha256: state.state_sha256, choice: node('choice').value, note: node('note').value})});
    if (!response.ok) throw new Error(response.status === 409 ? 'Evidence changed. Reload before saving. Your note is kept.' : 'Decision not saved. Check the note and reload.');
    const value = await response.json();
    render({...value, token: state.token});
  } catch (error) { show('status', error.message); }
});
load();
