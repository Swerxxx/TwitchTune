# Горячие клавиши виджетов

Модуль для Windows, PySide6. Подключать после создания трёх окон в Main.
Сохранить экземпляр на весь срок жизни приложения. Все вызовы в потоке GUI.

```python
from widget_hotkeys import WidgetHotkeys

# Main.__init__ после build()
self.widget_keys = WidgetHotkeys(QApplication.instance(), self.toggle_widget)
try:
    self.widget_keys.replace(self.cfg.get('widget_hotkeys', {}))
except (OSError, ValueError) as exc:
    self.log.appendPlainText(str(exc))
```

Метод toggle_widget принимает current, rating, queue или all. Имена
привязаны к действиям. Порядок полей в JSON не важен.
В обработчике «Применить» передавать полный словарь. Пустая строка
отключает действие. Без явно заданных привязок клавиши не занимаются.

```python
def apply_widget_keys(self, bindings):
    def persist(values):
        save_config(APP, self.cfg | {'widget_hotkeys': values})
        self.cfg['widget_hotkeys'] = values
    try:
        self.widget_keys.replace(bindings, persist)
    except (OSError, ValueError) as exc:
        QMessageBox.warning(self, 'Горячие клавиши', str(exc))
        return False
    return True
```

Поддерживаются Ctrl, Alt, Shift с A–Z, 0–9 или F1–F24 кроме F12.
Функциональные клавиши можно использовать без модификаторов.
Например, Ctrl+Alt+1. Конфликт отклоняет весь новый набор. При ошибке
загрузки настроек набор останется неактивным до исправления.
При настоящем выходе вызвать self.widget_keys.close() в ветке
Main.closeEvent после проверки ухода в трей. aboutToQuit также снимает
регистрации. Закрыть окна виджетов при выходе, иначе они могут удержать
цикл событий. Сворачивание и уход в трей не должны вызывать close() менеджера.

## Ручная проверка в Windows

1. Назначить четыре разные комбинации, перезапустить и проверить сохранение.
2. Свернуть Main, перевести фокус в другое приложение. Удерживать каждую
   комбинацию две секунды. Проверить одно переключение без захвата фокуса.
3. Поменять две комбинации местами, затем попробовать занятое сочетание.
   Проверить старый набор после конфликта и освобождение после выхода.
4. Переместить одно окно на второй монитор с другим DPI и отключить монитор.
   Проверить доступность окна, независимую видимость и возврат из трея.
5. Начать оценку A и включить B. Сохранить и проверить запись по ID A.

Автотесты из корня проекта
```
python -m pytest -q tests/test_widget_hotkeys.py tests/test_app.py
python app.py --smoke-test
```
Тест Windows регистрирует Ctrl+Alt+Shift+F23 и отправляет сообщение в поток
GUI. Реальное удержание проверяется вручную.
