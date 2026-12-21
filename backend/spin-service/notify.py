"""Separate single notification worker. No tokens are logged or sent to browsers."""
import json
import os
import time
import urllib.request
from core import Store


def send_telegram(text):
    request = urllib.request.Request(
        'https://api.telegram.org/bot' + os.environ['TELEGRAM_BOT_TOKEN'] + '/sendMessage',
        data=json.dumps({'chat_id': os.environ['TELEGRAM_CHAT_ID'], 'text': text}).encode(),
        headers={'Content-Type': 'application/json'})
    with urllib.request.urlopen(request, timeout=15) as response:
        if not json.load(response).get('ok'):
            raise RuntimeError('Telegram rejected the notification')


if __name__ == '__main__':
    store = Store(os.environ.get('SPIN_DB', '/data/spin.sqlite3'))
    while True:
        store.notification_attempt(send_telegram)
        time.sleep(3)
