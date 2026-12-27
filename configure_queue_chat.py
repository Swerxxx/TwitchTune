"""Interactive setup for the optional Twitch chat queue publisher; no passwords in command arguments."""
import argparse
import getpass
import json
import os
import re
from pathlib import Path
from urllib.parse import urlsplit
from queue_chat import SERVICE


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--disable', action='store_true')
    args = parser.parse_args()
    import keyring
    profile = Path(os.environ.get('TWITCHTUNE_PROFILE_DIR') or (Path.home() / 'TwitchTune'))
    path = profile / 'chat_queue.json'
    if args.disable:
        if path.exists():
            old = json.loads(path.read_text(encoding='utf-8'))['endpoint']
            path.unlink()  # Opt out even if the credential store is unavailable.
            try: keyring.delete_password(SERVICE, old)
            except keyring.errors.PasswordDeleteError: pass
        print('Синхронизация через файл настроек выключена. Перезапусти TwitchTune.')
        return
    endpoint = input('HTTPS-адрес отдельного Worker (без /queue): ').strip().rstrip('/')
    u = urlsplit(endpoint)
    if not(u.scheme=='https' and u.hostname and not u.username and not u.password and not u.path
           and not u.query and not u.fragment and u.port in (None,443)):
        raise SystemExit('Нужен базовый HTTPS-адрес Worker без параметров.')
    print('После запуска обновлённого приложения бот сможет публично показывать позиции и названия треков.')
    secret = getpass.getpass('Отдельный ключ PUBLISH_TOKEN этого Worker (ввод скрыт): ').strip()
    if not re.fullmatch(r'[A-Za-z0-9_-]{32,128}', secret):
        raise SystemExit('Нужен случайный ключ из 32–128 букв, цифр, - или _.')
    keyring.set_password(SERVICE, endpoint, secret)
    profile.mkdir(parents=True,exist_ok=True)
    tmp = path.with_suffix('.tmp')
    tmp.write_text(json.dumps({'endpoint':endpoint}),encoding='utf-8')
    tmp.replace(path)
    print('Готово. Перезапусти новую версию TwitchTune. Ключ сохранён в хранилище учётных данных ОС.')

if __name__ == '__main__': main()
