import { setTimeout as sleep } from 'node:timers/promises';
import { pathToFileURL } from 'node:url';

export async function dispatchNext({ amazon = false, watchdog, current, list, dispatch, wait = sleep }) {
  for (let attempt = 1; attempt <= 4; attempt++) {
    try {
      const runs = (await list()).filter(r => r.event === 'workflow_dispatch' &&
        r.display_title !== 'HMarket verification');
      const title = amazon ? 'Amazon fast continuous' : 'HMarket continuous';
      const latest = runs.find(r => r.display_title === title);
      if (runs.some(r => String(r.id) !== current && r.status !== 'completed')) {
        console.log('Another run is active or queued. Skipping dispatch.');
        return;
      }
      if (watchdog && (!latest || runs[0].id !== latest.id ||
          !['success', 'failure', 'timed_out', 'startup_failure', 'stale'].includes(latest.conclusion))) {
        console.log('Latest run does not permit automatic recovery.');
        return;
      }
      if (!watchdog && latest && latest.id > Number(current)) return;
      // A successful parent may have queued a successor that isn't visible yet.
      if (watchdog && latest.conclusion === 'success' &&
          Date.now() - Date.parse(latest.updated_at) < 120000) {
        console.log('Waiting for the successor to become visible.');
        return;
      }
      await dispatch(watchdog ? String(latest.id) : '');
      console.log('Next scan requested.');
      return;
    } catch (error) {
      if (attempt === 4) throw error;
      console.warn(`Dispatch check or request failed (${attempt}/4): ${error.message}`);
      await wait((watchdog ? 1000 : 10000) * 2 ** (attempt - 1));
    }
  }
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  const { GITHUB_API_URL, GITHUB_REPOSITORY, GITHUB_RUN_ID, GH_TOKEN } = process.env;
  const amazon = process.argv.includes('--amazon');
  const watchdog = process.argv.includes('--watchdog');
  if (amazon && !watchdog) throw new Error('Amazon dispatch requires a continuity check');
  const workflow = amazon ? 'amazon-sa-fast-test.yml' : 'hmarket-scanner.yml';
  const base = `${GITHUB_API_URL}/repos/${GITHUB_REPOSITORY}/actions/workflows/${workflow}`;
  async function api(path, body) {
    const response = await fetch(base + path, {
      method: body ? 'POST' : 'GET',
      headers: { Authorization: `Bearer ${GH_TOKEN}`, 'Content-Type': 'application/json' },
      body: JSON.stringify(body), signal: AbortSignal.timeout(watchdog ? 6500 : 15000),
    });
    if (!response.ok) throw new Error(`GitHub HTTP ${response.status}`);
    if (!body) return (await response.json()).workflow_runs;
  }
  await dispatchNext({
    amazon, watchdog, current: GITHUB_RUN_ID,
    list: () => api('/runs?branch=main&event=workflow_dispatch&per_page=100'),
    dispatch: recovered => api('/dispatches', {
      ref: 'main', inputs: { ...(!amazon && { send_alerts: 'true' }), continuous: 'true', ...(recovered && { recovered }) },
    }),
  });
}
