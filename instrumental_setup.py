"""Install optional audio separation dependencies when the source app needs them."""
import importlib
import site
import sys
from pathlib import Path


def load_instrumental(root, data, cancelled):
    if cancelled():
        return None
    try:
        from instrumental import instrumental_file
        return instrumental_file
    except ModuleNotFoundError as exc:
        if getattr(sys, 'frozen', False) or getattr(sys, '_twitchtune_portable', False):
            raise RuntimeError('Библиотеки для кнопки «Бит» недоступны в этой сборке. '
                               'Распакуй Windows-архив целиком.') from exc
    except (ImportError, OSError) as exc:
        raise RuntimeError('Не удалось загрузить ONNX/NumPy. Распакуй полный Windows-архив; при ошибке DLL установи Microsoft Visual C++ Redistributable x64. Подробности: ' + str(exc)) from exc

    from desktop_launcher import ensure_dependencies
    try:
        ensure_dependencies(root, data, requirements_name='assets/requirements-instrumental.txt',
                            cancelled=cancelled, force=True, optional_audio=True)
    except RuntimeError as exc:
        bits = 64 if sys.maxsize > 2**32 else 32
        version = '.'.join(map(str, sys.version_info[:2]))
        if sys.platform == 'win32' and sys.version_info[:2] == (3, 15) and bits == 64:
            raise RuntimeError('Для кнопки «Бит» открой TwitchTune.exe из готового Windows-архива. '
                               f'Подробности: {data / "launcher.log"}') from exc
        raise RuntimeError(f'Библиотеки для инструментала не установились. Python {version}, {bits} бит. '
                           f'Подробности: {data / "launcher.log"}') from exc
    if cancelled():
        return None
    if site.ENABLE_USER_SITE:
        user_site = site.getusersitepackages()
        if user_site not in sys.path and Path(user_site).is_dir():
            site.addsitedir(user_site)
    importlib.invalidate_caches()
    try:
        from instrumental import instrumental_file
    except (ImportError, OSError) as exc:
        raise RuntimeError('Не удалось запустить обработку инструментала после установки библиотек.') from exc
    return instrumental_file
