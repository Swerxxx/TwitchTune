"""Build a Windows x64 TwitchTune ZIP from Python's embeddable distribution and wheels."""
import argparse
from hashlib import file_digest
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from zipfile import ZipFile

from prepare_binary_release import package_build
from release_version import VERSION


ROOT = Path(__file__).resolve().parents[1]
MODEL_SHA256 = '317554b07fe1ea5279a77f2b1520a41ea4b93432560c4ffd08792c30fddf9adc'
MODEL_NAME = 'UVR-MDX-NET-Inst_HQ_3.onnx'
PYTHON_SHA256 = '90905e64a840557d8c1bc4f5b74db3d7ee85e3ffb217611cac1c7813acea4159'


def validate_model(model):
    if model is None:
        model = ROOT / 'assets' / 'models' / MODEL_NAME
    if not model.is_file():
        raise ValueError('An offline release requires --model pointing to ' + MODEL_NAME)
    with model.open('rb') as source:
        if file_digest(source, 'sha256').hexdigest() != MODEL_SHA256:
            raise ValueError('Instrumental model SHA-256 mismatch.')
    return model


def build(embed, wheel_dirs, zig, output, model=None):
    model = validate_model(model)
    with embed.open('rb') as source:
        if file_digest(source, 'sha256').hexdigest() != PYTHON_SHA256:
            raise ValueError('Expected the official CPython 3.14.10 Windows x64 embed ZIP.')
    with TemporaryDirectory() as location:
        work = Path(location)
        bundle = work / 'TwitchTune'
        internal = bundle / '_internal'
        runtime = internal / 'runtime'
        runtime.mkdir(parents=True)
        with ZipFile(embed) as archive:
            archive.extractall(runtime)
        (runtime / 'python314._pth').write_text('python314.zip\n.\n..\nLib/site-packages\n', encoding='ascii')
        for source in ROOT.glob('*.py'):
            shutil.copy2(source, internal / source.name)
        for name in ('apply_binary_update.ps1', 'BROWSER_EXTENSION.md', 'TELEGRAM_SETUP.md'):
            shutil.copy2(ROOT / name, internal / name)
        shutil.copy2(ROOT / 'tools' / 'portable_entry.py', internal / 'portable_entry.py')
        shutil.copy2(ROOT / 'run_debug.bat', bundle / 'run_debug.bat')
        shutil.copytree(ROOT / 'assets', internal / 'assets', ignore=shutil.ignore_patterns('instrumental-wheels'))

        model_dir = internal / 'assets' / 'models'
        model_dir.mkdir(exist_ok=True)
        shutil.copy2(model, model_dir / MODEL_NAME)

        # The app uses Essentials and QtMultimedia from Addons. It does not import QtWebEngine or QtPdf.
        base = (ROOT / 'requirements.txt').read_text(encoding='utf-8').replace(
            'PySide6>=6.8,<7', 'PySide6-Essentials>=6.8,<7\nPySide6-Addons>=6.8,<7')
        requirements = work / 'requirements.txt'
        requirements.write_text(base + '\npywin32-ctypes\n', encoding='utf-8')
        command = [sys.executable, '-m', 'pip', '--disable-pip-version-check', '--no-input', 'install', '--no-index']
        for wheels in wheel_dirs:
            command.extend(['--find-links', str(wheels)])
        command.extend(['--platform', 'win_amd64', '--python-version', '3.14', '--implementation', 'cp',
                        '--only-binary=:all:', '--no-compile', '--target', str(runtime / 'Lib/site-packages'),
                        '-r', str(requirements), '-r', str(ROOT / 'assets/requirements-instrumental.txt')])
        subprocess.run(command, check=True)
        launcher = work / 'TwitchTune.exe'
        subprocess.run([str(zig), 'cc', '-target', 'x86_64-windows-gnu', '-municode', '-Wl,--subsystem,windows',
                        '-O2', '-s',
                        str(ROOT / 'tools/windows_launcher.c'), '-lshell32', '-luser32', '-o', str(launcher)], check=True)
        shutil.copy2(launcher, bundle / launcher.name)
        archive = package_build(bundle, work / 'release', VERSION, 'Swerxxx/TwitchTune')
        shutil.copy2(archive, output)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--embed', type=Path, required=True)
    parser.add_argument('--wheels', type=Path, action='append', required=True)
    parser.add_argument('--zig', type=Path, required=True)
    parser.add_argument('--model', type=Path, help='Local verified UVR model; required unless already in assets/models')
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    build(args.embed, args.wheels, args.zig, args.output, args.model)
