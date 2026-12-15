import importlib.util
import os
from pathlib import Path
import tempfile
import unittest
import subprocess
import sys
import shutil
import site
import re
import tarfile
import zipfile
from unittest.mock import patch
from types import SimpleNamespace

from opencode_usage import update


class PackageBuildTests(unittest.TestCase):
    def setUp(self):
        sandbox = tempfile.TemporaryDirectory()
        self.addCleanup(sandbox.cleanup)
        self.root = Path(sandbox.name)
        self.project = self.root/'project'
        self.project.mkdir()
        source = Path(__file__).resolve().parents[1]
        for name in ('pyproject.toml', 'setup.py', 'install.py', 'README.md', 'LICENSE', 'MANIFEST.in'):
            shutil.copy(source/name, self.project/name)
        shutil.copytree(source/'src/opencode_usage', self.project/'src/opencode_usage',
                        ignore=shutil.ignore_patterns('__pycache__', '*.pyc'))
        self.env = dict(os.environ, HOME=sandbox.name, USERPROFILE=sandbox.name, TMPDIR=sandbox.name,
                        TEMP=sandbox.name, TMP=sandbox.name, PIP_CONFIG_FILE=os.devnull, PYTHONDONTWRITEBYTECODE='1')
        self.env.pop('PYTHONPATH', None)
        venv = self.root/'venv'
        subprocess.run([sys.executable, '-m', 'venv', '--without-pip', str(venv)],
                       cwd=self.root, env=self.env, check=True)
        self.python = venv/('Scripts/python.exe' if os.name == 'nt' else 'bin/python')
        # Borrow the test runner's build tools without installing anything into it.
        self.env['PYTHONPATH'] = os.pathsep.join(site.getsitepackages())

    def run_python(self, *args):
        result = subprocess.run([self.python, *args], cwd=self.project, env=self.env, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, text=True, errors='replace')
        self.assertEqual(result.returncode, 0, result.stdout)
        return result.stdout.strip()

    def pip(self, command, *args):
        self.run_python('-m', 'pip', '--isolated', command, '--no-index', '--no-cache-dir',
                        '--no-build-isolation', '--no-deps', *args)

    def build_wheel(self, source):
        output = tempfile.mkdtemp(dir=self.root)
        self.pip('wheel', '-w', output, str(source))
        wheel, = Path(output).glob('*.whl')
        with zipfile.ZipFile(wheel) as archive:
            names = archive.namelist()
            self.assertFalse(any(n.endswith(('model-prices.json', 'reverix-prices.json')) for n in names))
            for ext in ('html', 'css', 'js'):
                self.assertIn(f'opencode_usage/dashboard.{ext}', names)
            entries, = (n for n in names if n.endswith('.dist-info/entry_points.txt'))
            self.assertIn(b'ocu = opencode_usage.standalone:main', archive.read(entries))
            self.assertIn(b'ocusage = opencode_usage.core:main', archive.read(entries))
        return wheel

    def test_wheel_leaves_clean_and_populated_checkouts_untouched(self):
        def snapshot():
            return {p.relative_to(self.project): p.stat().st_mtime_ns for p in self.project.rglob('*')}

        stale = ('build/lib/opencode_usage/model-prices.json', 'build/lib/opencode_usage/reverix-prices.json',
                 'src/opencode_usage.egg-info/PKG-INFO', 'src/opencode_usage.egg-info/native_libs.txt', 'notes.txt')
        for markers in ((), stale):
            with self.subTest(existing=bool(markers)):
                for name in markers:
                    path = self.project/name
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_text('private marker', encoding='utf-8')
                before = snapshot()
                # --no-build-isolation skips the requirements hook used by install.py's pip.
                self.run_python('-c', 'from setuptools.build_meta import get_requires_for_build_wheel as req; req()')
                self.build_wheel(self.project)
                self.assertEqual(snapshot(), before)
                for name in markers:
                    self.assertEqual((self.project/name).read_text(encoding='utf-8'), 'private marker')

    def test_sdist_builds_installable_wheel(self):
        self.run_python('-c', "from setuptools.build_meta import build_sdist; build_sdist('..')")
        archive, = self.root.glob('*.tar.gz')
        prefix = archive.name.removesuffix('.tar.gz')
        with tarfile.open(archive) as sdist:
            self.assertIn(f'{prefix}/install.py', sdist.getnames())
            self.assertIn(f'{prefix}/src/opencode_usage.egg-info/SOURCES.txt', sdist.getnames())
        self.pip('install', '--ignore-installed', str(self.build_wheel(archive)))
        self.assertIn('ocusage ', self.run_python('-I', '-m', 'opencode_usage', '--version'))

    def test_editable_install_imports_the_source_copy(self):
        self.pip('install', '--ignore-installed', '-e', '.')
        imported = self.run_python('-I', '-B', '-c', 'import opencode_usage; print(opencode_usage.__file__)')
        self.assertEqual(Path(imported).resolve(), (self.project/'src/opencode_usage/__init__.py').resolve())


class InstallerTests(unittest.TestCase):
    def test_release_version_matches_readme_and_package(self):
        source = Path(__file__).resolve().parents[1]
        metadata = (source/'pyproject.toml').read_text(encoding='utf-8')
        version = re.search(r'^version\s*=\s*"(\d+\.\d+\.\d+)"', metadata, re.M)
        self.assertIsNotNone(version)
        number = version.group(1)
        self.assertIn(f'__version__ = "{number}"', (source/'src/opencode_usage/__init__.py').read_text(encoding='utf-8'))
        self.assertIn(f'当前版本 **{number}**', (source/'README.md').read_text(encoding='utf-8'))
        self.assertIn(f'## {number}', (source/'CHANGELOG.md').read_text(encoding='utf-8'))

    def test_conflicting_second_launcher_stops_before_venv_or_pip(self):
        spec = importlib.util.spec_from_file_location('ocu_installer', Path(__file__).resolve().parents[1]/'install.py')
        installer = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(installer)
        with tempfile.TemporaryDirectory() as folder:
            home = Path(folder)
            commands = home/'.local/bin'
            commands.mkdir(parents=True)
            target = commands/'ocusage.cmd'
            target.write_text('@echo off\nother.exe %*\n', encoding='utf-8')
            with patch.object(installer.Path, 'home', return_value=home), patch.object(installer, 'os', SimpleNamespace(name='nt')), patch('sys.argv', ['install.py']), patch.object(installer.venv, 'EnvBuilder') as builder, patch.object(installer.subprocess, 'run') as run:
                with self.assertRaises(RuntimeError):
                    installer.main()
            builder.assert_not_called()
            run.assert_not_called()
            self.assertFalse((commands/'ocu.cmd').exists())
            self.assertIn('other.exe', target.read_text(encoding='utf-8'))

    def test_update_preflight_runs_before_git(self):
        spec = importlib.util.spec_from_file_location('ocu_installer', Path(__file__).resolve().parents[1]/'install.py')
        installer = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(installer)
        with tempfile.TemporaryDirectory() as folder:
            home = Path(folder)
            commands = home/'.local/bin'
            commands.mkdir(parents=True)
            (commands/'ocusage').write_text('other program', encoding='utf-8')
            with patch.object(installer.Path, 'home', return_value=home), \
                 patch.object(installer, 'os', SimpleNamespace(name='posix')), \
                 patch('sys.argv', ['install.py', '--update']), \
                 patch.object(installer.subprocess, 'check_output') as check, \
                 patch.object(installer.subprocess, 'run') as run:
                with self.assertRaises(RuntimeError):
                    installer.main()
            check.assert_not_called()
            run.assert_not_called()

    def test_shell_rc_respects_zdotdir(self):
        spec = importlib.util.spec_from_file_location('ocu_installer', Path(__file__).resolve().parents[1]/'install.py')
        installer = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(installer)
        with tempfile.TemporaryDirectory() as folder, \
             patch.dict('os.environ', {'SHELL': '/bin/zsh', 'ZDOTDIR': folder}, clear=True), \
             patch.object(installer.Path, 'home', return_value=Path('/unused')):
            self.assertEqual(installer.shell_rc_path(), Path(folder)/'.zshrc')

    def test_legacy_double_carriage_return_launcher_is_upgraded_safely(self):
        spec = importlib.util.spec_from_file_location('ocu_installer', Path(__file__).resolve().parents[1]/'install.py')
        installer = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(installer)
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder)/'ocu.cmd'
            executable = Path(folder)/'ocu.exe'
            target.write_bytes(f'@echo off\r\r\n"{executable}" %*\r\r\n'.encode('utf-8'))
            installer.write_windows_launcher(target, executable, 'ocu')
            self.assertNotIn(b'\r\r\n', target.read_bytes())
            self.assertIn(b'%~dp0', target.read_bytes())
            installer.write_windows_launcher(target, executable, 'ocu')
            target.write_text('@echo off\nother.exe %*\n', encoding='utf-8')
            with self.assertRaises(RuntimeError):
                installer.write_windows_launcher(target, executable, 'ocu')

    def test_post_install_verification_uses_isolated_environment(self):
        with tempfile.TemporaryDirectory() as folder:
            wheel = Path(folder) / 'opencode_usage-1.2.3-py3-none-any.whl'
            with zipfile.ZipFile(wheel, 'w') as archive:
                archive.writestr('opencode_usage-1.2.3.dist-info/METADATA', 'Metadata-Version: 2.1\nName: opencode-usage\nVersion: 1.2.3\n')
            with patch.dict('os.environ', {'PYTHONPATH': '/source/checkout'}), patch.object(update.subprocess, 'run') as run:
                run.return_value.returncode = 0
                update.verify_installation(wheel)
            self.assertNotIn('PYTHONPATH', run.call_args.kwargs['env'])
            self.assertEqual(Path(run.call_args.kwargs['cwd']).resolve(), Path(folder).resolve())
            self.assertIn("'-m', 'opencode_usage', '--version'", run.call_args.args[0][2])

    def test_post_install_verification_failure_is_explicit(self):
        with tempfile.TemporaryDirectory() as folder:
            wheel = Path(folder) / 'opencode_usage-1.2.3-py3-none-any.whl'
            with zipfile.ZipFile(wheel, 'w') as archive:
                archive.writestr('opencode_usage-1.2.3.dist-info/METADATA', 'Version: 1.2.3\n')
            with patch.object(update.subprocess, 'run') as run:
                run.return_value.returncode = 1
                run.return_value.stdout = 'wrong version'
                with self.assertRaisesRegex(OSError, '版本校验失败'):
                    update.verify_installation(wheel)

    def test_invalid_cleanup_mode_fails_before_download(self):
        with patch.object(update, 'download_source') as download:
            with self.assertRaises(ValueError):
                update.install(mode='delete')
        download.assert_not_called()

    def test_http_exceptions_during_download_fall_through_all_channels(self):
        with tempfile.TemporaryDirectory() as folder, \
             patch.object(update, 'urlopen', side_effect=update.HTTPException('bad response')), \
             patch.object(update, 'notice'):
            with self.assertRaises(OSError):
                update.download_source(Path(folder))

    def test_install_verification_failure_does_not_clean_workspace(self):
        with tempfile.TemporaryDirectory() as folder:
            home = Path(folder)
            def download(tmp):
                wheels = tmp / 'wheels'
                wheels.mkdir()
                (wheels / 'opencode_usage-1.2.3-py3-none-any.whl').write_bytes(b'wheel')
                return tmp
            with patch.object(update, 'download_source', side_effect=download), \
                 patch.object(update, 'os', SimpleNamespace(name='posix', environ=os.environ)), \
                 patch.object(update.subprocess, 'run') as run, \
                 patch.object(update, 'verify_installation', side_effect=OSError('version mismatch')), \
                 patch.object(update, 'clean_workspace') as clean, \
                 patch.object(update, 'notice'):
                run.return_value.returncode = 0
                self.assertFalse(update.install(home, 'overwrite'))
            clean.assert_not_called()

    def test_install_verifies_wheel_before_temp_directory_is_removed(self):
        with tempfile.TemporaryDirectory() as folder:
            home = Path(folder)
            seen = []
            def download(tmp):
                wheels = tmp / 'wheels'
                wheels.mkdir()
                (wheels / 'opencode_usage-1.2.3-py3-none-any.whl').write_bytes(b'wheel')
                return tmp
            def run(args, **kwargs):
                seen.append('build' if 'wheel' in args else 'install')
                return SimpleNamespace(returncode=0)
            def verify(wheel):
                self.assertTrue(wheel.is_file())
                seen.append('verify')
            with patch.object(update, 'download_source', side_effect=download), \
                 patch.object(update, 'os', SimpleNamespace(name='posix', environ=os.environ)), \
                 patch.object(update.subprocess, 'run', side_effect=run), \
                 patch.object(update, 'verify_installation', side_effect=verify), \
                 patch.object(update, 'clean_workspace') as clean, \
                 patch('opencode_usage.safety.backup', side_effect=lambda *_: seen.append('backup')) as backup, \
                 patch('opencode_usage.shell.ensure_linux_path'), patch.object(update, 'notice'):
                self.assertTrue(update.install(home))
            backup.assert_called_once_with(home, 'upgrade')
            clean.assert_not_called()
            self.assertEqual(seen, ['build', 'backup', 'install', 'verify'])
