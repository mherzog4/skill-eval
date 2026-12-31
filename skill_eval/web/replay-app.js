async function load() {
  const status = document.getElementById('status');
  try {
    const response = await fetch('/api/replay', {headers: {'X-Review-Display': 'exact'}});
    if (!response.ok) throw new Error('Cannot read replay evidence. Check the local files and reload.');
    const evidence = await response.json();
    document.getElementById('evidence').textContent = evidence.display.evidence;
    status.textContent = evidence.plan ? 'Immutable plan: one condition, one trial.' : evidence.ready ? 'Inputs ready for plan review. Execution is not verified.' : 'Blocked: required inputs are missing or unsupported.';
  } catch (error) {
    document.getElementById('evidence').textContent = '';
    status.textContent = error.message;
  }
}
document.getElementById('reload').addEventListener('click', load);
load();
