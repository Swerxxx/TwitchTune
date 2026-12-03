"""Verify and install the sync credential for the isolated Telegram test profile."""
import argparse
import hmac
import json
import re
import sys
import tempfile
import time
from pathlib import Path

import keyring
import requests


SERVICE = 'TwitchTune.TelegramCloud'
PROFILE = Path(__file__).resolve().parents[1] / 'telegram-test-profile'
SAFE_MESSAGES = {
    'Неверный ключ синхронизации.',
    'Облачный бот временно недоступен.',
    'Маршрут не найден.',
    'Некорректный запрос синхронизации.',
}


def check_connection(origin, key, timeout=30):
    deadline = time.monotonic() + timeout
    while True:
        try:
            response = requests.get(origin + '/v1/connection', timeout=(5, 10), allow_redirects=False,
                                    headers={'Authorization': 'Bearer ' + key})
            status = response.status_code
            try:
                body = response.json()
            except ValueError:
                body = None
            if status == 200 and body == {'ok': True}:
                print('GET /v1/connection: HTTP 200 {"ok":true}')
                return True
            message = body.get('message') if isinstance(body, dict) else None
            detail = message if isinstance(message, str) and message in SAFE_MESSAGES else 'unexpected response'
        except requests.RequestException:
            status, detail = 'unavailable', 'connection failed'
        if time.monotonic() >= deadline:
            print(f'GET /v1/connection: HTTP {status} ({detail})', file=sys.stderr)
            return False
        time.sleep(2)


def check_webhook(origin, secret):
    response = requests.post(origin + '/telegram/webhook', json={}, timeout=(5, 10), allow_redirects=False,
                             headers={'X-Telegram-Bot-Api-Secret-Token': secret})
    try:
        body = response.json()
    except ValueError:
        body = None
    valid = response.status_code == 400 and body == {'message': 'Некорректный запрос синхронизации.'}
    print(f'POST /telegram/webhook: HTTP {response.status_code}; signature accepted: {valid}')
    return valid


def save_profile(origin, key):
    if PROFILE.resolve() != PROFILE:
        raise ValueError('The test profile directory redirects to another location.')
    PROFILE.mkdir(exist_ok=True)
    config = PROFILE / 'settings.json'
    if config.is_symlink():
        raise ValueError('The test profile settings file is a symlink.')
    settings = json.loads(config.read_text(encoding='utf-8-sig')) if config.exists() else {}
    settings.update(telegram_cloud_origin=origin, telegram_mp3_enabled=True)

    keyring.set_password(SERVICE, origin, key)
    stored = keyring.get_password(SERVICE, origin) or ''
    if not hmac.compare_digest(stored, key):
        raise ValueError('The credential store did not return the saved key.')
    with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=PROFILE, delete=False) as output:
        temporary = Path(output.name)
        try:
            json.dump(settings, output, ensure_ascii=False, indent=2)
        except Exception:
            output.close()
            temporary.unlink(missing_ok=True)
            raise
    try:
        temporary.replace(config)
    finally:
        temporary.unlink(missing_ok=True)
    print('Test profile credential: matched')


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('origin')
    parser.add_argument('mode', choices=('save', 'verify-saved', 'verify-webhook'))
    args = parser.parse_args()
    origin = args.origin.rstrip('/')
    if not re.fullmatch(r'https://twitchtune-bot-test\.[a-z0-9-]+\.workers\.dev', origin):
        parser.error('Expected the HTTPS address of the test Worker.')
    try:
        key = (keyring.get_password(SERVICE, origin) or '') if args.mode == 'verify-saved' else sys.stdin.readline().strip()
        if not re.fullmatch(r'[A-Za-z0-9_-]{32,128}', key):
            raise ValueError('No valid sync key was provided.')
        if args.mode == 'verify-webhook':
            return 0 if check_webhook(origin, key) else 1
        if not check_connection(origin, key, timeout=0 if args.mode == 'verify-saved' else 30):
            return 1
        if args.mode == 'save':
            save_profile(origin, key)
    except Exception as error:
        print(f'Test profile setup failed ({type(error).__name__}).', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
