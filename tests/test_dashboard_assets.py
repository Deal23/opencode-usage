import re
import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

from opencode_usage import core, dashboard


SOURCE = Path(__file__).resolve().parents[1]
PACKAGE = SOURCE / 'src' / 'opencode_usage'
DASHBOARD_ASSETS = ('dashboard.html', 'dashboard.css', 'dashboard.js')


class DashboardAssetTests(unittest.TestCase):
    def test_source_assets_and_package_data_are_declared(self):
        template = (PACKAGE / 'dashboard.html').read_text(encoding='utf-8')
        script = (PACKAGE / 'dashboard.js').read_text(encoding='utf-8')
        styles = (PACKAGE / 'dashboard.css').read_text(encoding='utf-8')
        self.assertIn('@@CSS@@', template)
        self.assertIn('@@SCRIPT@@', template)
        self.assertNotIn(':root{--bg:', template)
        self.assertNotIn('let DATA = @@DATA@@;', template)
        self.assertTrue(script.startswith('let DATA = @@DATA@@;\nconst ORIGINAL = DATA;'))
        self.assertIn('.activity-layout{display:grid', styles)

        metadata = (SOURCE / 'pyproject.toml').read_text(encoding='utf-8')
        package_data = metadata.split('[tool.setuptools.package-data]', 1)[1].split('\n[', 1)[0]
        for name in DASHBOARD_ASSETS:
            self.assertIn(f'"{name}"', package_data)

    def test_render_inlines_assets_and_preserves_script_contract(self):
        with tempfile.TemporaryDirectory() as folder:
            home = Path(folder)
            ledger = home / 'ledger.db'
            page = home / 'reports' / 'report.html'
            row = dict(zip(core.FIELDS, ('m', 's', 0, 'intern', 'model', 5, 2, 0, 0, 0, 0)))
            core.store([row], ledger)
            dashboard.render(ledger, page, local_sessions=[])

            rendered = page.read_text(encoding='utf-8')
            styles = (PACKAGE / 'dashboard.css').read_text(encoding='utf-8').rstrip('\n')
            script = (PACKAGE / 'dashboard.js').read_text(encoding='utf-8').rstrip('\n')
            self.assertIn(styles, rendered)
            self.assertEqual(rendered.count('<style>'), 1)
            self.assertEqual(rendered.count('<script>'), 1)
            self.assertNotRegex(rendered, r'<link\b[^>]*rel=["\']stylesheet["\']|<script\b[^>]*\bsrc=')
            self.assertNotRegex(rendered, r'@@(?:CSS|SCRIPT|DATA)@@')

            embedded = re.search(r'let DATA = (.*);\nconst ORIGINAL = DATA;', rendered)
            self.assertIsNotNone(embedded)
            inline = re.search(r'<script>\n(.*?)\n</script>', rendered, re.S)
            self.assertIsNotNone(inline)
            self.assertEqual(inline.group(1), script.replace('@@DATA@@', embedded.group(1)))

    def test_wheel_contains_dashboard_assets_and_web_actions(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            project = root / 'project'
            project.mkdir()
            for name in ('pyproject.toml', 'setup.py', 'README.md', 'LICENSE', 'MANIFEST.in'):
                source = SOURCE / name
                if source.exists():
                    shutil.copy(source, project / name)
            shutil.copytree(PACKAGE, project / 'src' / 'opencode_usage',
                            ignore=shutil.ignore_patterns('__pycache__', '*.pyc'))
            output = root / 'wheels'
            result = subprocess.run(
                [sys.executable, '-m', 'pip', 'wheel', '--no-deps', '--no-build-isolation',
                 '--wheel-dir', str(output), str(project)],
                capture_output=True, text=True, errors='replace')
            self.assertEqual(result.returncode, 0, f'wheel build failed:\n{result.stdout}\n{result.stderr}')
            with zipfile.ZipFile(next(output.glob('*.whl'))) as wheel:
                names = set(wheel.namelist())
                for name in DASHBOARD_ASSETS:
                    asset = f'opencode_usage/{name}'
                    self.assertIn(asset, names)
                    self.assertEqual(wheel.read(asset), (PACKAGE / name).read_bytes())
                self.assertIn('opencode_usage/web_actions.py', names)
