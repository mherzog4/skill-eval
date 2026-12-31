async function load() {
  const status = document.getElementById('status');
  try {
    const response = await fetch('/api/replay');
    if (!response.ok) throw new Error('Cannot read replay evidence. Check the local files and reload.');
    const evidence = await response.json();
    delete evidence.token;
    document.getElementById('evidence').textContent = JSON.stringify(evidence, null, 2);
    status.textContent = evidence.plan ? 'Immutable plan: one condition, one trial.' : evidence.ready ? 'Inputs ready for plan review. Execution is not verified.' : 'Blocked: required inputs are missing or unsupported.';
  } catch (error) {
    document.getElementById('evidence').textContent = '';
    status.textContent = error.message;
  }
}
document.getElementById('reload').addEventListener('click', load);
load();
