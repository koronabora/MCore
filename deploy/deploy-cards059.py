"""Approved full-catalog repair with stopped-database/code rollback."""
from pathlib import Path
import os
import shutil
import sqlite3
import ssl
import subprocess
import time
import urllib.error
import urllib.request

names = ('catalog.py','identity.py','relocation.py','store.py','sync.py')
repo = Path('/home/kot/MCore/mcore')
runtime = Path('/opt/mcore/app/mcore')
backup = Path('/var/backups/mcore/rollout059-'+str(int(time.time())))
backup.mkdir(parents=True,mode=0o700)
for name in names:
    if (runtime/name).exists():
        shutil.copy2(runtime/name,backup/name)
shutil.copy2('/var/lib/mcore/app-updates/latest.json',backup/'latest.json')
subprocess.run(['systemctl','stop','mcore'],check=True)
ready_backup = False
try:
    with sqlite3.connect('/var/lib/mcore/mcore.db') as source, sqlite3.connect(backup/'mcore.db') as destination:
        source.backup(destination)
    ready_backup = True
    (backup/'mcore.db').chmod(0o600)
    subprocess.run(['/opt/mcore/venv/bin/python','/home/kot/MCore/deploy/repair-cards059.py','--state','/var/lib/mcore','--apply'],
                   env=dict(os.environ,PYTHONPATH='/home/kot/MCore'),check=True)
    shutil.copy2('/var/lib/mcore/repair059-plan.json',backup/'plan.json')
    with sqlite3.connect('/var/lib/mcore/mcore.db') as source, sqlite3.connect(backup/'mcore-after.db') as destination:
        source.backup(destination)
    (backup/'mcore-after.db').chmod(0o600)
    for name in names:
        shutil.copy2(repo/name,runtime/name)
    subprocess.run(['systemctl','start','mcore'],check=True)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}),urllib.request.HTTPSHandler(context=ssl._create_unverified_context()))
    for _ in range(60):
        try:
            opener.open('https://127.0.0.1:45873/v1/home',timeout=2)
        except urllib.error.HTTPError as error:
            if error.code==401:
                print('READY; backup',backup,flush=True)
                break
        except OSError:
            pass
        time.sleep(1)
    else:
        raise RuntimeError('MCore startup failed')
except BaseException:
    subprocess.run(['systemctl','stop','mcore'],check=True)
    for name in names:
        if (backup/name).exists():
            shutil.copy2(backup/name,runtime/name)
        else:
            (runtime/name).unlink(missing_ok=True)
    if ready_backup:
        with sqlite3.connect(backup/'mcore.db') as source, sqlite3.connect('/var/lib/mcore/mcore.db') as destination:
            source.backup(destination)
    subprocess.run(['systemctl','start','mcore'],check=True)
    raise
