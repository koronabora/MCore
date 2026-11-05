"""Restart durable queue runners without restarting API or user downloads."""
import asyncio
import logging
import os
import time
from .telemetry import write_snapshot


async def supervise(name, run, state_dir, retry_base=2, retry_max=60, heartbeat=5):
    failures = 0
    streak = 0
    last_error = ''
    path = state_dir / ('worker-'+name+'.json')

    def report(status, **extra):
        try:
            write_snapshot(path, dict(updated=time.time(), pid=os.getpid(), status=status,
                                      failures=failures, last_error=last_error, **extra))
        except OSError:
            logging.getLogger(__name__).exception('Cannot publish worker status: %s', name)

    try:
        while True:
            started = time.monotonic()
            task = asyncio.create_task(run())
            try:
                while not task.done():
                    report('running')
                    await asyncio.wait([task], timeout=heartbeat)
                task.result()
                raise RuntimeError('Queue runner returned unexpectedly')
            except asyncio.CancelledError:
                raise
            except Exception as error:
                failures += 1
                streak = 0 if time.monotonic()-started >= 300 else streak
                delay = min(retry_max, retry_base * 2**min(streak, 10))
                streak += 1
                last_error = type(error).__name__
                code = getattr(error, 'sqlite_errorname', None)
                logging.getLogger(__name__).exception('Worker %s failed (%s); retry in %ss', name, code, delay)
                report('retrying', retry_at=time.time()+delay, sqlite_error=code)
            finally:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
            await asyncio.sleep(delay)
    finally:
        report('stopped')
