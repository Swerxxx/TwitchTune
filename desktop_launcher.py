"""Fast Windows launch and local ZIP update; no executable build required."""
import argparse
import ctypes
import hashlib
import os
import subprocess
import sys
import time
import traceback
from pathlib import Path
from desktop_runtime import update_source

ROOT=Path(__file__).resolve().parent
DATA=Path.home()/'TwitchTune'


def notify(message):
    if os.name=='nt':ctypes.windll.user32.MessageBoxW(None,str(message),'TwitchTune',0x10)
    else:print(message,file=sys.stderr)


def console_python(executable=None):
    interpreter = Path(executable or sys.executable)
    if interpreter.name.lower() == 'pythonw.exe':
        console = interpreter.with_name('python.exe')
        if console.is_file():
            return str(console)
    return str(interpreter)


def run_pip(command, root, log, *, cancelled=None, env=None):
    options = dict(cwd=root, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                   creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    if env is not None:
        options['env'] = env
    if cancelled is None:
        return subprocess.run(command, timeout=180, **options).returncode
    deadline = time.monotonic() + 180
    with subprocess.Popen(command, **options) as process:
        while not cancelled() and time.monotonic() < deadline:
            try:
                return process.wait(timeout=0.25)
            except subprocess.TimeoutExpired:
                continue
        process.kill()
        if not cancelled():
            raise subprocess.TimeoutExpired(command, 180)
    return None


def ensure_dependencies(root=ROOT, data=DATA, *, requirements_name='requirements.txt',
                        cancelled=None, force=False, optional_audio=False):
    requirements = root / requirements_name
    digest = hashlib.sha256(requirements.read_bytes()).hexdigest()
    marker_source = str(root) + sys.executable
    if requirements_name != 'requirements.txt':
        marker_source += '\n' + requirements_name
    key = hashlib.sha256(marker_source.encode()).hexdigest()[:20]
    marker = data / 'runtime' / (key + '.sha256')
    marker.parent.mkdir(parents=True, exist_ok=True)
    if not force and marker.is_file() and marker.read_text(encoding='ascii', errors='replace') == digest:
        return
    if cancelled and cancelled():
        return

    log_path = data / 'launcher.log'
    interpreter = console_python()
    command = [interpreter, '-X', 'utf8', '-m', 'pip', '--disable-pip-version-check',
               '--no-input', 'install', '-r', str(requirements)]
    with log_path.open('a', encoding='utf-8', buffering=1) as log:
        log.write(f'\n[{time.strftime("%Y-%m-%d %H:%M:%S")}] {requirements_name}\n')
        log.write(f'Python {sys.version.split()[0]} ({sys.maxsize.bit_length() + 1}-bit): {interpreter}\n')
        try:
            local_args = ['--no-index']
            if optional_audio:
                command += ['--only-binary=:all:']
                for wheelhouse in (root / 'assets' / 'instrumental-wheels', data / 'runtime' / 'instrumental-wheels'):
                    if wheelhouse.is_dir():
                        local_args += ['--find-links', str(wheelhouse)]
            log.write('Проверка локальных пакетов.\n')
            returncode = run_pip(command + local_args, root, log, cancelled=cancelled)
            if returncode and not (cancelled and cancelled()):
                log.write('Установка недостающих пакетов.\n')
                online = command + ['--retries', '1', '--timeout', '15']
                returncode = run_pip(online, root, log, cancelled=cancelled)
                if optional_audio and returncode and not (cancelled and cancelled()):
                    log.write('Повторная попытка через официальный PyPI.\n')
                    env = {name: value for name, value in os.environ.items() if not name.upper().startswith('PIP_')}
                    env['PIP_CONFIG_FILE'] = os.devnull
                    returncode = run_pip(online + ['--index-url', 'https://pypi.org/simple'], root, log,
                                         cancelled=cancelled, env=env)
        except subprocess.TimeoutExpired:
            log.write('Время ожидания установки истекло.\n')
            raise RuntimeError(f'Установка зависимостей не завершилась вовремя. Журнал: {log_path}') from None
        log.write(f'Код завершения pip: {returncode}\n')
    if cancelled and cancelled():
        return
    if returncode:
        raise RuntimeError(f'Не удалось установить зависимости ({requirements_name}). Журнал: {log_path}')
    marker.write_text(digest, encoding='ascii')


def choose_location(directory=False):
    if os.name=='nt':
        common="Add-Type -AssemblyName System.Windows.Forms; [Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false); "
        if directory:
            script=common+"$d=New-Object System.Windows.Forms.FolderBrowserDialog; $d.Description='TwitchTune: choose the source folder containing app.py (not dist)'; if($d.ShowDialog() -eq 'OK'){[Console]::Write($d.SelectedPath)}"
        else:
            script=common+"$d=New-Object System.Windows.Forms.OpenFileDialog; $d.Title='TwitchTune: choose the new ZIP archive'; $d.Filter='TwitchTune ZIP (*.zip)|*.zip'; if($d.ShowDialog() -eq 'OK'){[Console]::Write($d.FileName)}"
        result=subprocess.run(['powershell','-NoProfile','-STA','-Command',script],stdout=subprocess.PIPE,stderr=subprocess.PIPE,
                              encoding='utf-8',creationflags=0x08000000)
        if result.returncode:raise RuntimeError('Не удалось открыть окно выбора файла или папки.')
        return result.stdout.strip()
    from PySide6.QtWidgets import QApplication,QFileDialog
    application=QApplication.instance() or QApplication([])
    if directory:return QFileDialog.getExistingDirectory(None,'Выбери папку TwitchTune с app.py (не dist)',str(Path.home()))
    name,_=QFileDialog.getOpenFileName(None,'Выбери новый архив TwitchTune',str(Path.home()/'Downloads'),'TwitchTune ZIP (*.zip)')
    return name


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('--update',nargs='?',const='')
    parser.add_argument('--repair',action='store_true')
    args=parser.parse_args();DATA.mkdir(parents=True,exist_ok=True)
    try:
        if args.repair:
            for marker in (DATA/'runtime').glob('*.sha256'):marker.unlink()
        if args.update is not None:
            archive=args.update or choose_location()
            if not archive:return 0
            try:update_source(archive,ROOT,DATA)
            except BlockingIOError:
                raise RuntimeError('Сначала закрой TwitchTune и дождись завершения фоновых операций, затем повтори обновление.')
            # The replacement launcher must check the replacement requirements.
            return subprocess.run([console_python(), str(ROOT / 'desktop_launcher.py')], cwd=ROOT,
                                  creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0)).returncode
        ensure_dependencies()
        with (DATA/'launcher.log').open('a',encoding='utf-8') as log:
            result=subprocess.run([console_python(),str(ROOT/'app.py')],cwd=ROOT,stdout=log,stderr=subprocess.STDOUT,
                                  creationflags=0x08000000 if os.name=='nt' else 0)
        if result.returncode:raise RuntimeError('Приложение завершилось с ошибкой. Подробности: '+str(DATA/'launcher.log'))
        return 0
    except Exception as exc:
        with (DATA/'launcher.log').open('a',encoding='utf-8') as log:log.write(traceback.format_exc()+'\n')
        notify(str(exc));return 1


if __name__=='__main__':sys.exit(main())
