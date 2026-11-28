"""Versioned notes bundled with TwitchTune and its update manifest."""

RELEASE_NOTES = {
    '1.1.13': (
        'После перехода на новую версию TwitchTune показывает окно «Что нового».',
        'В Telegram-боте можно узнать место своих заявок в очереди по нику Twitch.',
        'При новом заказе звучит уведомление. В настройках можно выбрать свой звуковой файл.',
    ),
}


def notes_text(version):
    return '\n'.join('• ' + change for change in RELEASE_NOTES.get(version, ()))
