"""Use DOMContentLoaded for catalog HTML instead of waiting for third-party media.

Run on the MCore host as root, once per idle catalog container after creation.
Only the two tested catalog containers are eligible; preserve their configuration.
"""
import json
from pathlib import Path
import subprocess
import sys
import time
import urllib.request


def docker(*args):
    return subprocess.check_output(['docker',*args],text=True).strip()


def apply(provider):
    suffix,port = {'kinozal':('kinozal',8194),'rutracker':('rutracker-public',8196)}[provider]
    container = 'mcore-flaresolverr-'+suffix
    gateway = f'http://172.18.0.1:{port+1}/health'
    assert docker('inspect','-f','{{.Image}}',container)=='sha256:cd2872fa4a3e0bb10acee4063771adeba71feb8bf75311dd481a7a1ce3c32d36'
    backup = Path('/var/backups/mcore')/f'catalog-{provider}-{int(time.time())}'
    backup.mkdir(mode=0o700)
    original = backup/'utils.py'
    target = container+':/app/utils.py'
    docker('cp',target,str(original))
    text = original.read_text()
    line = '    options = uc.ChromeOptions()\n'
    if "options.page_load_strategy = 'eager'" in text:
        print('Already configured',container)
        return
    assert text.count(line)==1
    updated = backup/'updated.py'
    updated.write_text(text.replace(line,line+"    options.page_load_strategy = 'eager'\n"))
    updated.chmod(0o644)
    compile(updated.read_text(),'utils.py','exec')
    state = json.load(urllib.request.urlopen(gateway,timeout=3))
    if state['busy'] or state['retry_after']<20:
        raise RuntimeError(f'No idle maintenance window: {state}')
    print(container,backup,state,flush=True)
    try:
        docker('cp',str(updated),target)
        docker('restart',container)
        for _ in range(30):
            try:
                status = json.load(urllib.request.urlopen(f'http://127.0.0.1:{port}/',timeout=2))
                if status.get('version')=='3.5.2':
                    print('ready',container)
                    return
            except OSError:
                pass
            time.sleep(1)
        raise RuntimeError('Catalog browser startup failed')
    except Exception:
        docker('cp',str(original),target)
        docker('restart',container)
        raise


if __name__ == '__main__':
    apply(sys.argv[1])
