import importlib.util
import io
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
from unittest.mock import MagicMock, call, patch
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
    @classmethod
    def setUpClass(cls):
        spec = importlib.util.spec_from_file_location('ocu_installer', Path(__file__).resolve().parents[1]/'install.py')
        cls.installer = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.installer)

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
        installer = self.installer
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
        installer = self.installer
        with tempfile.TemporaryDirectory() as folder:
            home = Path(folder)
            commands = home/'.local/bin'
            commands.mkdir(parents=True)
            (commands/'ocusage').write_text('other program', encoding='utf-8')
            with patch.object(installer.Path, 'home', return_value=home), \
                 patch.object(installer, 'os', SimpleNamespace(name='posix')), \
                 patch.object(installer.subprocess, 'check_output') as check, \
                 patch.object(installer.subprocess, 'run') as run:
                for options in (['--update'], ['--update', '--no-path']):
                    with patch('sys.argv', ['install.py', *options]), self.assertRaises(RuntimeError):
                        installer.main()
            check.assert_not_called()
            run.assert_not_called()

    def test_shell_rc_respects_zdotdir(self):
        installer = self.installer
        with tempfile.TemporaryDirectory() as folder, \
             patch.dict('os.environ', {'SHELL': '/bin/zsh', 'ZDOTDIR': folder}, clear=True), \
             patch.object(installer.Path, 'home', return_value=Path('/unused')):
            self.assertEqual(installer.shell_rc_path(), Path(folder)/'.zshrc')

    def test_unix_path_is_only_appended_when_needed(self):
        with tempfile.TemporaryDirectory() as folder:
            home = Path(folder)
            commands = home/'.local/bin'
            commands.mkdir(parents=True)
            zdotdir = home/'zsh config'
            zdotdir.mkdir()
            rc = zdotdir/'.zshrc'
            personal = b'# \xff personal config, no final newline'
            rc.write_bytes(personal)
            with patch.dict(os.environ, HOME=folder, USERPROFILE=folder, SHELL='/bin/zsh', ZDOTDIR=str(zdotdir)), \
                 patch('sys.stdout', io.StringIO()):
                with patch.dict(os.environ, PATH=os.pathsep.join((str(home/'missing'), str(commands) + os.sep + '.'))):
                    self.installer.configure_unix_path(commands)
                self.assertEqual(rc.read_bytes(), personal)
                # Literal shell expressions in the environment are not effective PATH entries.
                with patch.dict(os.environ, PATH=os.pathsep.join(('~/.local/bin', '$HOME/.local/bin'))):
                    self.installer.configure_unix_path(commands)
                    os.utime(rc, (1600000000, 1600000000))
                    modified = rc.stat().st_mtime_ns
                    self.installer.configure_unix_path(commands)
                    self.assertEqual(rc.stat().st_mtime_ns, modified)
            self.assertEqual(rc.read_bytes(), personal + b'\n# OCU command entry\nexport PATH="$HOME/.local/bin:$PATH"\n')
            self.assertFalse((home/'.zshrc').exists())

    def test_windows_path_broadcasts_only_for_a_registry_change(self):
        from pathlib import PureWindowsPath
        commands = PureWindowsPath(r'C:\Users\Test User\.local\bin')
        reg = MagicMock()
        reg.REG_EXPAND_SZ = 2
        reg.ExpandEnvironmentStrings.side_effect = lambda v: v.replace('%USERPROFILE%', r'C:\Users\Test User')
        with patch.dict(sys.modules, winreg=reg), patch('ctypes.windll', create=True) as windll:
            send = windll.user32.SendMessageTimeoutW
            reg.QueryValueEx.return_value = (r'%USERPROFILE%\.LOCAL\BIN\;C:\tools', reg.REG_EXPAND_SZ)
            self.installer.configure_windows_path(commands)
            reg.SetValueEx.assert_not_called()
            send.assert_not_called()
            old = r'%USERPROFILE%\tools'
            reg.QueryValueEx.return_value = (old, reg.REG_EXPAND_SZ)
            self.installer.configure_windows_path(commands)
            reg.SetValueEx.assert_called_once_with(reg.OpenKey.return_value.__enter__.return_value, 'Path', 0,
                                                  reg.REG_EXPAND_SZ, str(commands) + ';' + old)
            send.assert_called_once()

    def test_no_path_keeps_install_launchers_and_version_check_with_or_without_update(self):
        installer = self.installer
        for windows in ((True,) if os.name == 'nt' else (False, True)):
            for options in ([], ['--update']):
                with self.subTest(windows=windows, options=options), tempfile.TemporaryDirectory() as folder:
                    home = Path(folder)/"User's home"
                    home.mkdir()
                    profile = b'# user config\n'
                    if options:  # Updating must not remove an earlier installer's configuration either.
                        profile += b'# OCU command entry\nexport PATH="$HOME/.local/bin:$PATH"\n'
                    (home/'.bashrc').write_bytes(profile)
                    source = (Path(folder)/'checkout').resolve()
                    (source/'.git').mkdir(parents=True)
                    reg = MagicMock()
                    runtime_os = SimpleNamespace(name='nt', environ=os.environ) if windows else os
                    with patch.object(installer, 'os', runtime_os), patch.object(installer, '__file__', str(source/'install.py')), \
                         patch.dict(os.environ, HOME=str(home), USERPROFILE=str(home), ZDOTDIR=str(home), SHELL='/bin/bash', PATH=''), \
                         patch.object(sys, 'argv', ['install.py', '--no-path', *options]), \
                         patch.object(installer.venv, 'EnvBuilder') as builder, patch.object(installer.subprocess, 'run') as run, \
                         patch.object(installer.subprocess, 'check_output', return_value=''), \
                         patch.object(installer, 'update_checkout', return_value='a' * 40) as checkout, \
                         patch.dict(sys.modules, winreg=reg), patch('ctypes.windll', create=True) as windll, \
                         patch('sys.stdout', new_callable=io.StringIO) as output:
                        installer.main()
                    app = home/'.local/share/ocusage-app'
                    bindir = app/('Scripts' if windows else 'bin')
                    python = str(bindir/('python.exe' if windows else 'python'))
                    builder.return_value.create.assert_called_once_with(app)
                    self.assertEqual(run.call_args_list, [
                        call([python, '-m', 'pip', 'install', '--no-cache-dir', '--upgrade', '--force-reinstall', str(source)], check=True),
                        call([python, '-m', 'opencode_usage', '--version'], check=True)])
                    if options:
                        checkout.assert_called_once_with(source, None)
                    else:
                        checkout.assert_not_called()
                    for name in ('ocu', 'ocusage'):
                        if windows:
                            self.assertIn(f'{name}.exe', (home/f'.local/bin/{name}.cmd').read_text(encoding='utf-8'))
                        else:
                            self.assertEqual((home/'.local/bin'/name).readlink(), bindir/name)
                    if windows:
                        exe = str(bindir/'ocu.exe').replace("'", "''")
                        self.assertIn(f"& '{exe}'", output.getvalue())
                    else:
                        import shlex
                        command, = (line.split('：', 1)[1] for line in output.getvalue().splitlines() if line.startswith('立即启动：'))
                        self.assertEqual(shlex.split(command), [str(home/'.local/bin/ocu')])
                    self.assertEqual((home/'.bashrc').read_bytes(), profile)
                    self.assertFalse((home/'.zshrc').exists())
                    reg.OpenKey.assert_not_called()
                    windll.user32.SendMessageTimeoutW.assert_not_called()

    def test_legacy_double_carriage_return_launcher_is_upgraded_safely(self):
        installer = self.installer
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder)/'ocu.cmd'
            executable = Path(folder)/'ocu.exe'
            target.write_bytes(f'@echo off\r\r\n"{executable}" %*\r\r\n'.encode('utf-8'))
            installer.write_windows_launcher(target, executable, 'ocu')
            self.assertNotIn(b'\r\r\n', target.read_bytes())
            self.assertIn(b'%~dp0', target.read_bytes())
            os.utime(target, (1600000000, 1600000000))
            modified = target.stat().st_mtime_ns
            installer.write_windows_launcher(target, executable, 'ocu')
            self.assertEqual(target.stat().st_mtime_ns, modified)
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
                 patch.dict(os.environ, HOME=folder, USERPROFILE=folder, ZDOTDIR=folder, SHELL='/bin/bash', PATH=''), \
                 patch.object(sys, 'platform', 'linux'), patch.object(update, 'notice'):
                self.assertTrue(update.install(home))
            self.assertFalse((home/'.bashrc').exists())
            backup.assert_called_once_with(home, 'upgrade')
            clean.assert_not_called()
            self.assertEqual(seen, ['build', 'backup', 'install', 'verify'])
