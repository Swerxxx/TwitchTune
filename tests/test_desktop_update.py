import subprocess
import os
import builtins
import sys
import tempfile
import unittest
import zipfile
import errno
import io
import base64
import zlib
import ast
from types import SimpleNamespace
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from desktop_runtime import acquire_lock,update_source
from desktop_launcher import console_python, ensure_dependencies
from instrumental_setup import load_instrumental


class DesktopUpdateTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.base=Path(self.temp.name)
        self.target=self.base/'installation';self.target.mkdir()
        self.data=self.base/'profile';self.data.mkdir()
        (self.target/'app.py').write_text('old app')
        (self.target/'core.py').write_text('old core')
        (self.target/'requirements.txt').write_text('old requirements')
        (self.data/'queue.sqlite3').write_bytes(b'personal queue')
        self.archive=self.base/'new.zip'

    def tearDown(self):self.temp.cleanup()

    def archive_with(self,extra=None,prefix='TwitchTune/'):
        files={name:'new '+name for name in ('app.py','core.py','requirements.txt','desktop_launcher.py','desktop_runtime.py')}
        files['assets/icon.png']='image'
        with zipfile.ZipFile(self.archive,'w') as zipped:
            for name,content in files.items():zipped.writestr(prefix+name,content)
            for name,content in (extra or {}).items():zipped.writestr(name,content)

    def test_source_update_keeps_profile_and_existing_environment_and_creates_backup(self):
        (self.target/'settings.json').write_text('personal settings')
        (self.target/'.venv').mkdir();(self.target/'.venv/python.exe').write_text('keep runtime')
        self.archive_with({'TwitchTune/queue.sqlite3':'do not install','TwitchTune/settings.json':'do not install'})
        backup=update_source(self.archive,self.target,self.data)
        self.assertEqual(backup.parent, self.data/'update-backups')
        self.assertEqual((self.target/'app.py').read_text(),'new app.py')
        self.assertEqual((backup/'app.py').read_text(),'old app')
        self.assertEqual((self.data/'queue.sqlite3').read_bytes(),b'personal queue')
        self.assertEqual((self.target/'settings.json').read_text(),'personal settings')
        self.assertEqual((self.target/'.venv/python.exe').read_text(),'keep runtime')
        self.assertFalse((self.target/'queue.sqlite3').exists())

    def test_clean_distribution_archive_is_also_supported(self):
        self.archive_with(prefix='TwitchTune-Clean/TwitchTune/')
        update_source(self.archive,self.target,self.data)
        self.assertEqual((self.target/'core.py').read_text(),'new core.py')

    def test_malicious_paths_are_rejected_before_changing_source(self):
        for name in ('TwitchTune/../outside.py','/outside.py','TwitchTune/C:/outside.py','TwitchTune/..\\outside.py'):
            with self.subTest(name=name):
                self.archive_with({name:'bad'})
                with self.assertRaises(ValueError):update_source(self.archive,self.target,self.data)
                self.assertEqual((self.target/'app.py').read_text(),'old app')

    def test_existing_link_outside_installation_is_not_followed(self):
        outside=self.base/'outside';outside.mkdir()
        link = self.target/'assets'
        try:
            link.symlink_to(outside, target_is_directory=True)
        except OSError as error:
            if getattr(error, 'winerror', None) != 1314:
                raise
            from _winapi import CreateJunction
            CreateJunction(str(outside), str(link))
        self.archive_with()
        with self.assertRaises(ValueError):update_source(self.archive,self.target,self.data)
        self.assertFalse((outside/'icon.png').exists())

    def test_incomplete_archive_is_rejected_without_changes(self):
        with zipfile.ZipFile(self.archive,'w') as zipped:zipped.writestr('TwitchTune/app.py','incomplete')
        with self.assertRaises(ValueError):update_source(self.archive,self.target,self.data)
        self.assertEqual((self.target/'app.py').read_text(),'old app')

    def test_failed_file_replacement_rolls_back_completed_replacements(self):
        import os
        self.archive_with();replace=os.replace;calls=[]
        def fail_once(source,destination):
            calls.append(str(destination))
            if len(calls)==2:raise OSError('disk error')
            return replace(source,destination)
        with patch('desktop_runtime.os.replace',side_effect=fail_once):
            with self.assertRaises(OSError):update_source(self.archive,self.target,self.data)
        self.assertEqual((self.target/'app.py').read_text(),'old app')
        self.assertEqual((self.target/'core.py').read_text(),'old core')
        self.assertEqual((self.data/'queue.sqlite3').read_bytes(),b'personal queue')

    def test_running_app_blocks_update_then_closing_allows_it(self):
        self.archive_with()
        with acquire_lock(self.data/'runtime.lock'):
            with self.assertRaises(BlockingIOError):update_source(self.archive,self.target,self.data)
        self.assertEqual((self.target/'app.py').read_text(),'old app')
        update_source(self.archive,self.target,self.data)
        self.assertEqual((self.target/'app.py').read_text(),'new app.py')

    def test_dependencies_are_installed_once_and_again_only_after_requirements_change(self):
        requirement=self.target/'requirements.txt';requirement.write_text('example==1')
        with patch('desktop_launcher.subprocess.run',return_value=subprocess.CompletedProcess([],0)) as run:
            ensure_dependencies(self.target,self.data);ensure_dependencies(self.target,self.data)
            self.assertEqual(run.call_count,1)
            requirement.write_text('example==2');ensure_dependencies(self.target,self.data)
            self.assertEqual(run.call_count,2)

    def test_failed_dependency_install_is_not_marked_successful(self):
        (self.target/'requirements.txt').write_text('example==1')
        with patch('desktop_launcher.subprocess.run',return_value=subprocess.CompletedProcess([],1)) as run:
            for _ in range(2):
                with self.assertRaises(RuntimeError):ensure_dependencies(self.target,self.data)
            self.assertEqual(run.call_count,4)
        log = (self.data / 'launcher.log').read_text(encoding='utf-8')
        self.assertIn('Код завершения pip: 1', log)
        self.assertFalse(list((self.data / 'runtime').glob('*.sha256')))

    def test_pythonw_uses_console_sibling_and_checks_packages_without_network_first(self):
        interpreter = self.base / 'pythonw.exe'
        interpreter.touch()
        python = self.base / 'python.exe'
        python.touch()
        self.assertEqual(console_python(str(interpreter)), str(python))
        results = [subprocess.CompletedProcess([], 1), subprocess.CompletedProcess([], 0)]
        with patch('desktop_launcher.sys.executable', str(interpreter)), \
                patch('desktop_launcher.subprocess.run', side_effect=results) as run:
            ensure_dependencies(self.target, self.data)
        first, second = [call.args[0] for call in run.call_args_list]
        self.assertEqual(first[0], str(python))
        self.assertIn('--no-index', first)
        self.assertNotIn('--no-index', second)

    def test_update_restarts_with_new_launcher(self):
        self.archive_with({'TwitchTune/assets/requirements-instrumental.txt': 'optional'})
        from desktop_launcher import main
        with patch('desktop_launcher.ROOT', self.target), patch('desktop_launcher.DATA', self.data), \
                patch('sys.argv', ['desktop_launcher.py', '--update', str(self.archive)]), \
                patch('desktop_launcher.subprocess.run', return_value=subprocess.CompletedProcess([], 0)) as run, \
                patch('desktop_launcher.ensure_dependencies') as deps:
            self.assertEqual(main(), 0)
        deps.assert_not_called()
        self.assertEqual(run.call_args.args[0][1], str(self.target / 'desktop_launcher.py'))
        self.assertEqual((self.target / 'assets' / 'requirements-instrumental.txt').read_text(), 'optional')
        self.assertEqual((self.data / 'queue.sqlite3').read_bytes(), b'personal queue')

    def test_missing_instrumental_packages_are_installed_on_request(self):
        real_import = builtins.__import__
        render = lambda: None
        attempts = 0

        def import_module(name, *args, **kwargs):
            nonlocal attempts
            if name != 'instrumental':
                return real_import(name, *args, **kwargs)
            attempts += 1
            if attempts == 1:
                raise ModuleNotFoundError(name='onnxruntime')
            return SimpleNamespace(instrumental_file=render)

        with patch('builtins.__import__', side_effect=import_module), \
                patch('desktop_launcher.ensure_dependencies') as deps:
            self.assertIs(load_instrumental(self.target, self.data, lambda: False), render)
        self.assertEqual(deps.call_args.kwargs['requirements_name'], 'assets/requirements-instrumental.txt')

    def test_portable_app_does_not_run_pip_if_bundled_audio_library_is_missing(self):
        with patch.object(sys, '_twitchtune_portable', True, create=True), \
                patch.dict(sys.modules, {'instrumental': None}), \
                patch('desktop_launcher.ensure_dependencies') as deps:
            with self.assertRaisesRegex(RuntimeError, 'Распакуй Windows-архив целиком'):
                load_instrumental(self.target, self.data, lambda: False)
        deps.assert_not_called()

    def test_optional_packages_try_local_wheels_and_public_index_fallback(self):
        assets = self.target / 'assets'
        assets.mkdir()
        (assets / 'requirements-instrumental.txt').write_text('example==1')
        wheelhouse = self.data / 'runtime' / 'instrumental-wheels'
        wheelhouse.mkdir(parents=True)
        results = [subprocess.CompletedProcess([], code) for code in (1, 1, 0)]
        with patch('desktop_launcher.subprocess.run', side_effect=results) as run:
            ensure_dependencies(self.target, self.data, requirements_name='assets/requirements-instrumental.txt',
                                optional_audio=True)
        local, configured, fallback = run.call_args_list
        self.assertIn(str(wheelhouse), local.args[0])
        self.assertIn('--only-binary=:all:', configured.args[0])
        self.assertIn('https://pypi.org/simple', fallback.args[0])
        self.assertEqual(fallback.kwargs['env']['PIP_CONFIG_FILE'], os.devnull)
        self.assertNotIn('PIP_INDEX_URL', fallback.kwargs['env'])

    def test_windows_lock_permission_error_is_reported_as_app_running(self):
        msvcrt=SimpleNamespace(LK_NBLCK=2,locking=unittest.mock.Mock(side_effect=PermissionError(errno.EACCES,'locked')))
        with patch('desktop_runtime.os',SimpleNamespace(name='nt')),patch.dict(sys.modules,msvcrt=msvcrt):
            with self.assertRaises(BlockingIOError):acquire_lock(self.data/'runtime.lock')

    def test_small_updater_contains_a_valid_bootstrap_and_complete_runtime_payload(self):
        from tools.make_quick_update import build
        output=self.base/'TwitchTune-Update.bat'
        root=Path(__file__).resolve().parents[1];build(root,output)
        encoded=output.read_bytes().split(b'::TWITCHTUNE_PAYLOAD::',1)[1]
        code=zlib.decompress(base64.b64decode(encoded)).decode('utf-8')
        tree=ast.parse(code)
        literal=tree.body[-1].value.args[0].args[0].args[0].value
        with zipfile.ZipFile(io.BytesIO(base64.b64decode(literal))) as zipped:
            self.assertIsNone(zipped.testzip())
            for name in ('app.py', 'desktop_runtime.py', 'desktop_launcher.py', 'setup_shortcuts.ps1',
                         'requirements.txt', 'instrumental_setup.py', 'assets/requirements-instrumental.txt'):
                self.assertIn('TwitchTune/'+name,zipped.namelist())
            self.assertFalse(any(n.endswith(('.sqlite3','.json')) for n in zipped.namelist()))
        self.assertLess(output.stat().st_size,600000)

    def test_small_installer_remembers_source_folder_and_preserves_profile(self):
        from quick_install import install
        self.archive_with()
        profile=self.base/'home/TwitchTune';profile.mkdir(parents=True)
        (profile/'queue.sqlite3').write_bytes(b'keep')
        with patch('quick_install.Path.home',return_value=self.base/'home'), \
             patch('desktop_launcher.choose_location',return_value=str(self.target)) as picker, \
             patch('desktop_launcher.ensure_dependencies') as dependencies, \
             patch('quick_install.subprocess.run',return_value=subprocess.CompletedProcess([],0)):
            self.assertEqual(install(self.archive.read_bytes()),0)
            self.assertEqual(install(self.archive.read_bytes()),0)
        picker.assert_called_once_with(directory=True)
        self.assertEqual(dependencies.call_count,2)
        self.assertEqual((profile/'queue.sqlite3').read_bytes(),b'keep')
        self.assertEqual((profile/'source-folder.txt').read_text(),str(self.target.resolve()))
