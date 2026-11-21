"""Standalone monitoring/Telegram service; remains alive when MCore is stopped."""
import argparse
import asyncio
import contextlib
import logging
from pathlib import Path
import re
import signal
import time
import tomllib

import httpx

from .health import Alerts, Collector, TrackerChecks, findings, read_json, save_json
from .telegram_views import alert_message, help_report, length, report

log = logging.getLogger(__name__)


class DeliveryError(Exception):
    pass


def chunks(text, limit=3800):
    """Telegram limits text by UTF-16 length; keep non-BMP characters intact."""
    part, used = [], 0
    for char in text:
        length = 2 if ord(char) > 0xffff else 1
        if used+length > limit:
            yield ''.join(part)
            part, used = [], 0
        part.append(char)
        used += length
    if part:
        yield ''.join(part)


class Telegram:
    def __init__(self, client, token, chat_id):
        self.client, self.token, self.chat_id = client, token, int(chat_id)
        self.retry_at = 0

    async def call(self, method, payload):
        if time.monotonic() < self.retry_at:
            raise DeliveryError('Telegram cooldown')
        try:
            response = await self.client.post('https://api.telegram.org/bot'+self.token+'/'+method, json=payload, timeout=35)
            data = response.json()
            if response.status_code == 429:
                self.retry_at = time.monotonic()+max(1, int(data.get('parameters', {}).get('retry_after', 60)))
            if response.status_code != 200 or not data.get('ok'):
                raise DeliveryError('Telegram API rejected request')
            return data.get('result')
        except (httpx.HTTPError, ValueError, AttributeError, TypeError):
            # Exception text/URLs can contain the bot token. Never propagate them.
            raise DeliveryError('Telegram transport failure') from None

    async def send(self, text):
        offset = 0
        for part in chunks(text):
            end = offset+length(part)
            entities = []
            for entity in getattr(text, 'entities', []):
                start = max(offset, entity['offset'])
                stop = min(end, entity['offset']+entity['length'])
                if start < stop:
                    entities.append(entity | {'offset': start-offset, 'length': stop-start})
            payload = dict(chat_id=self.chat_id, text=part, link_preview_options={'is_disabled': True})
            if entities:
                payload['entities'] = entities
            await self.call('sendMessage', payload)
            offset = end


HELP = help_report()


def command_reply(update, chat_id, snapshot):
    message = update.get('message', {})
    if message.get('chat', {}).get('id') != chat_id or message.get('from', {}).get('is_bot'):
        return None
    text = message.get('text', '')
    if not isinstance(text, str) or not text.startswith('/'):
        return None
    command = text.split()[0].split('@')[0]
    sections = {'/status':'status', '/top':'all', '/queues':'queues', '/trackers':'trackers', '/torrents':'torrents', '/users':'users'}
    if command in sections:
        return report(snapshot, sections[command])
    if command == '/alerts':
        return report(snapshot, 'alerts')
    return HELP


class Watcher:
    def __init__(self, config, options, state_dir, top_script):
        self.config, self.options = config, options
        self.settings = options.get('monitor', {}) | {'started': time.time()}
        self.directory = Path(state_dir)
        self.directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.path = self.directory/'state.json'
        self.state = read_json(self.path)
        self.trackers = TrackerChecks(config, self.state.setdefault('trackers', {}), self.settings.get('tracker_interval', 900))
        for provider in config.get('providers', []):
            self.trackers.state.setdefault(provider, {})
        self.alerts = Alerts(self.state.setdefault('alerts', {}), reminder=max(300, self.settings.get('reminder_seconds', 21600)),
            delays={'queues':900, 'collection':900, 'public-route':600, 'tracker':600, 'tracker-stale':600,
                    'gateway':600, 'journal':600, 'telemetry':300, 'cpu':300},
            recovery_delay=600)
        self.collector = Collector(config, top_script)
        if self.collector and options.get('telegram', {}).get('token_file'):
            self.collector.secret_files.append(options['telegram']['token_file'])
        self.snapshot = {}

    def save(self):
        save_json(self.path, self.state)

    async def sample(self):
        snapshot = await asyncio.to_thread(self.collector.sample)
        snapshot['trackers'] = {k: dict(v) for k, v in self.trackers.state.items()}
        snapshot['problems'] = findings(snapshot, self.settings, time.time())
        self.snapshot = snapshot
        save_json(self.directory/'status.json', snapshot)
        return snapshot

    async def monitor_loop(self, bot):
        while True:
            try:
                snapshot = await self.sample()
                now = time.time()
                self.alerts.observe(snapshot['problems'], now)
                self.save()
                if bot:
                    pending = list(self.alerts.pending(now))
                    if pending:
                        await bot.send(alert_message(pending, snapshot))
                        for key, recovered, _ in pending:
                            self.alerts.delivered(key, recovered, now)
                        self.save()
                    interval = max(300, self.settings.get('summary_seconds', 21600))
                    if now-self.state.get('summary_sent', 0) >= interval:
                        await bot.send(report(snapshot, 'all'))
                        self.state['summary_sent'] = now
                        self.save()
                self.collection_failure_since = None
            except DeliveryError:
                self.collection_failure_since = None
                log.warning('Telegram delivery failed; notification remains pending')
            except Exception as error:
                log.error('Health collection failed (%s)', type(error).__name__)
                # The collector itself may fail (including ENOSPC). Do not require
                # a successful disk write before reporting that failure.
                failed_at = time.time()
                if getattr(self, 'collection_failure_since', None) is None:
                    self.collection_failure_since = failed_at
                if bot and failed_at-self.collection_failure_since >= 900 and failed_at-getattr(self, 'collection_alert', 0) >= 3600:
                    try:
                        await bot.send('⚠️ MCore: монитор не смог собрать или сохранить статистику. Проверьте диск и службу mcore-monitor.')
                        self.collection_alert = time.time()
                    except DeliveryError:
                        pass
            await asyncio.sleep(max(15, self.settings.get('interval', 60)))

    async def tracker_loop(self, client):
        while True:
            try:
                await self.trackers.check(client, time.time())
                self.save()
            except Exception as error:
                log.warning('Tracker health check failed (%s)', type(error).__name__)
            await asyncio.sleep(30)

    async def command_loop(self, bot):
        while True:
            try:
                updates = await bot.call('getUpdates', dict(offset=self.state.get('offset', 0), timeout=20, limit=20, allowed_updates=['message']))
                for update in updates:
                    reply = command_reply(update, bot.chat_id, self.snapshot)
                    if reply:
                        await bot.send(reply)
                    self.state['offset'] = update['update_id']+1
                    self.save()
            except DeliveryError:
                log.warning('Telegram polling unavailable; retrying')
                await asyncio.sleep(10)
            except Exception as error:
                log.warning('Telegram command handling failed (%s)', type(error).__name__)
                await asyncio.sleep(10)

    async def run(self):
        telegram = self.options.get('telegram', {})
        async with httpx.AsyncClient(trust_env=False) as client:
            bot = None
            if telegram.get('enabled', False):
                token = Path(telegram['token_file']).read_text().strip()
                if not re.fullmatch(r'\d+:[A-Za-z0-9_-]+', token) or not int(telegram.get('chat_id', 0)):
                    raise ValueError('Valid Telegram token file and nonzero chat_id required')
                bot = Telegram(client, token, telegram['chat_id'])
            tasks = [asyncio.create_task(self.monitor_loop(bot)), asyncio.create_task(self.tracker_loop(client))]
            if bot:
                tasks.append(asyncio.create_task(self.command_loop(bot)))
            try:
                await asyncio.gather(*tasks)
            finally:
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)


async def main_async(args):
    with open(args.config, 'rb') as file:
        config = tomllib.load(file)
    with open(args.monitor_config, 'rb') as file:
        options = tomllib.load(file)
    watcher = Watcher(config, options, args.state_dir, args.top_script)
    task = asyncio.current_task()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, task.cancel)
    try:
        if args.once:
            # One-shot is passive: never sends Telegram or probes trackers.
            await watcher.sample()
            if watcher.collector.monitor.queues.thread:
                await asyncio.to_thread(watcher.collector.monitor.queues.thread.join, 3)
            print(report(await watcher.sample(), 'all'))
        else:
            await watcher.run()
    finally:
        await asyncio.to_thread(watcher.collector.close)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', default='/etc/mcore/config.toml')
    parser.add_argument('--monitor-config', default='/etc/mcore/monitor.toml')
    parser.add_argument('--state-dir', default='/var/lib/mcore-monitor')
    parser.add_argument('--top-script', default='/opt/mcore/tools/mcore-top.py')
    parser.add_argument('--once', action='store_true')
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO)
    logging.getLogger('httpx').setLevel(logging.WARNING)
    logging.getLogger('httpcore').setLevel(logging.WARNING)
    with contextlib.suppress(asyncio.CancelledError):
        asyncio.run(main_async(args))


if __name__ == '__main__':
    main()
