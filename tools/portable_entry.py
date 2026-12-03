"""Entry point copied into the Windows application alongside app.py."""
import ctypes
from contextlib import ExitStack
import os
import runpy
import sys
import traceback
from pathlib import Path


def main():
    root = Path(__file__).resolve().parent
    sys._twitchtune_portable = True
    # Native audio extensions also need Visual C++ DLLs bundled with Qt.
    try:
        qt = root / 'runtime' / 'Lib' / 'site-packages' / 'PySide6'
        with ExitStack() as dlls:
            for folder in (root / 'runtime', qt, qt.parent / 'onnxruntime' / 'capi'):
                if folder.is_dir():
                    dlls.enter_context(os.add_dll_directory(str(folder)))
            runpy.run_path(str(root / 'app.py'), run_name='__main__')
    except Exception:
        profile = Path(os.environ.get('TWITCHTUNE_PROFILE_DIR') or (Path.home() / 'TwitchTune'))
        log = profile / 'launcher.log'
        try:
            profile.mkdir(parents=True, exist_ok=True)
            with log.open('a', encoding='utf-8') as output:
                output.write(traceback.format_exc())
        except OSError:
            pass
        ctypes.windll.user32.MessageBoxW(None, f'Не удалось запустить TwitchTune. Журнал: {log}', 'TwitchTune', 0x10)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
