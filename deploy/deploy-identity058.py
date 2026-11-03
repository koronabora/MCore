"""Approved identity repair rollout; restore code and database if startup fails."""
from pathlib import Path
import os
import shutil
import sqlite3
import ssl
import subprocess
import time
import urllib.error
import urllib.request

names = ('api.py', 'catalog.py', 'episodes.py', 'torrents.py', 'identity.py', 'torrent_identity.py')
repo = Path('/home/kot/MCore/mcore')
runtime = Path('/opt/mcore/app/mcore')
backup = Path('/var/backups/mcore/rollout058-'+str(int(time.time())))
backup.mkdir(parents=True, mode=0o700)
for name in names:
    if (runtime/name).exists():
        shutil.copy2(runtime/name, backup/name)
shutil.copy2('/var/lib/mcore/app-updates/latest.json', backup/'latest.json')
subprocess.run(['systemctl', 'stop', 'mcore'], check=True)
try:
    with sqlite3.connect('/var/lib/mcore/mcore.db') as source, sqlite3.connect(backup/'mcore.db') as destination:
        source.backup(destination)
    os.chmod(backup/'mcore.db', 0o600)
    subprocess.run(['/opt/mcore/venv/bin/python', '/home/kot/.local/repair-spiderman058.py', '--apply'],
                   env=dict(os.environ, PYTHONPATH='/home/kot/MCore'), check=True)
    for name in names:
        shutil.copy2(repo/name, runtime/name)
    subprocess.run(['systemctl', 'start', 'mcore'], check=True)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}),
        urllib.request.HTTPSHandler(context=ssl._create_unverified_context()))
    for _ in range(45):
        try:
            opener.open('https://127.0.0.1:45873/v1/home', timeout=2)
        except urllib.error.HTTPError as error:
            if error.code == 401:
                print('MCore ready; rollout backup:', backup, flush=True)
                break
        except OSError:
            pass
        time.sleep(1)
    else:
        raise RuntimeError('MCore readiness failed')
except BaseException:
    subprocess.run(['systemctl', 'stop', 'mcore'], check=True)
    for name in names:
        if (backup/name).exists():
            shutil.copy2(backup/name, runtime/name)
        else:
            (runtime/name).unlink(missing_ok=True)
    if (backup/'mcore.db').exists():
        with sqlite3.connect(backup/'mcore.db') as source, sqlite3.connect('/var/lib/mcore/mcore.db') as destination:
            source.backup(destination)
    subprocess.run(['systemctl', 'start', 'mcore'], check=True)
    raise
