"""Recover only the named solver container after repeated browser/transport failures."""
import json
import os
from pathlib import Path
import subprocess
import time
import urllib.request


def should_restart(state, last_restart, now):
    return (not state.get('busy', True) and state.get('failures', 0) >= 3
            and state.get('retry_after', 0) >= 30
            and state.get('last_error') in ('chrome_start', 'ReadTimeout', 'TimeoutError', 'ConnectError')
            and now-last_restart >= 900)


def main():
    host = os.environ['SOLVER_GATE_HOST']
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    port = os.environ.get('SOLVER_GATE_PORT', '8193')
    container = os.environ.get('SOLVER_CONTAINER', 'mcore-flaresolverr')
    with opener.open('http://'+host+':'+port+'/health', timeout=5) as response:
        state = json.load(response)
    stamp = Path(os.environ.get('STATE_DIRECTORY', '/var/lib/mcore-solver-watchdog'))/'last-restart'
    now = time.time()
    last = float(stamp.read_text()) if stamp.exists() else 0
    if should_restart(state, last, now):
        # Record before acting: even a failed restart must not create a loop.
        stamp.write_text(str(now))
        subprocess.run(['docker', 'restart', '--time', '10', container],
                       check=True, timeout=45)
        print('Restarted FlareSolverr after repeated '+state['last_error'], flush=True)


if __name__ == '__main__':
    main()
