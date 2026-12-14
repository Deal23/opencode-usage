"""Translate shared Windows/WSL paths for the current runtime."""
import os
from pathlib import Path, PureWindowsPath
import re
import subprocess


def local_path(value):
    text = os.path.expandvars(str(value).strip().strip('\"\''))
    text = re.sub(r'%([^%]+)%', lambda m: os.environ.get(m[1], m[0]), text)
    if os.name == 'posix' and 'microsoft' in os.uname().release.lower():
        if PureWindowsPath(text).drive:
            result = subprocess.run(['wslpath', '-u', text], check=True,
                                    capture_output=True, text=True)
            text = result.stdout.strip()
    elif os.name == 'nt':
        match = re.match(r'^/mnt/([a-zA-Z])/(.*)$', text)
        if match:
            text = match[1].upper() + ':/' + match[2]
    return Path(text).expanduser()


def export_directory(home, config, default='exports'):
    """Keep automatic full exports out of the shared exchange, including aliases."""
    custom = config.get('export_dir')
    folder = (local_path(custom) if custom else home/default).resolve()
    if custom and not folder.is_dir():
        raise ValueError(f'默认导出目录不可用：{folder}')
    if config.get('exchange'):
        shared = local_path(config['exchange']).resolve()
        if folder.is_relative_to(shared) or (shared.is_dir() and any(
                p.is_dir() and p.samefile(shared) for p in (folder, *folder.parents))):
            raise ValueError('默认导出目录不能位于交换目录中：完整快照含标题和项目路径。')
    return folder
