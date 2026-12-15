"""Keep setuptools build output isolated from stale local artifacts."""
import tempfile

from setuptools import setup
from setuptools.command.build import build
from setuptools.command.egg_info import egg_info


_build_dir = tempfile.TemporaryDirectory(prefix='ocusage-build-')


class IsolatedBuild(build):
    def initialize_options(self):
        super().initialize_options()
        self.build_base = _build_dir.name


class IsolatedEggInfo(egg_info):
    def finalize_options(self):
        # pip requests build requirements via egg_info, then runs bdist_wheel.
        # Leave sdist's source-relative manifest and editable builds to setuptools.
        if self.egg_base is None and self.distribution.commands in (['egg_info'], ['bdist_wheel']):
            self.egg_base = _build_dir.name
        super().finalize_options()


setup(cmdclass={'build': IsolatedBuild, 'egg_info': IsolatedEggInfo})
