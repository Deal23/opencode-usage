#!/usr/bin/env python3
"""Install a checkout into a private environment, without touching usage data."""
import argparse
import os
from pathlib import Path, PureWindowsPath
import re
import shlex
import subprocess
import sys
import unicodedata
import venv


GITHUB_REPOSITORY = "https://github.com/Deal23/opencode-usage.git"
MAIN_REF = "refs/heads/main"
VERSION_PATTERN = re.compile(r'^version\s*=\s*["\'](\d+\.\d+\.\d+)["\']\s*$', re.M)


def _validate_commit(value):
    if not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{40}", value):
        raise RuntimeError("GitHub 返回的提交 ID 无效")
    return value


def _project_version(text):
    match = VERSION_PATTERN.search(text)
    if not match:
        raise RuntimeError("无法识别 pyproject.toml 中的版本")
    return tuple(map(int, match[1].split(".")))


def resolve_main_commit(source):
    """Resolve main once and reject ambiguous or malformed ls-remote output."""
    output = subprocess.check_output(
        ["git", "ls-remote", "--exit-code", "--refs", GITHUB_REPOSITORY, MAIN_REF],
        cwd=source, text=True)
    lines = output.splitlines()
    if len(lines) != 1:
        raise RuntimeError("GitHub 未返回唯一的 main 提交")
    fields = lines[0].split()
    if len(fields) != 2 or fields[1] != MAIN_REF:
        raise RuntimeError("GitHub 返回的 main 引用格式无效")
    return _validate_commit(fields[0])


def installed_version(python):
    """Best-effort version lookup in the actual app environment, not the checkout."""
    if not python.exists():
        return None
    environment = dict(os.environ)
    environment.pop("PYTHONPATH", None)
    try:
        output = subprocess.check_output(
            [str(python), "-m", "opencode_usage", "--version"],
            cwd=python.parent, env=environment, text=True,
            stderr=subprocess.DEVNULL).strip()
    except (OSError, subprocess.SubprocessError):
        return None
    match = re.search(r"(?:^|\s)(\d+\.\d+\.\d+)$", output)
    return tuple(map(int, match[1].split("."))) if match else None


def _ignored_collisions(source, commit):
    """Find ignored local paths that the incoming commit would start tracking."""
    target = subprocess.check_output(
        ["git", "ls-tree", "-r", "--name-only", "-z", commit],
        cwd=source, encoding="utf-8", errors="surrogateescape")
    ignored = subprocess.check_output(
        ["git", "ls-files", "--others", "--ignored", "--exclude-standard", "-z"],
        cwd=source, encoding="utf-8", errors="surrogateescape")
    target_paths = {path for path in target.split("\0") if path}
    ignored_paths = {path.rstrip("/") for path in ignored.split("\0") if path}
    # Compare case-insensitively as a conservative guard for default macOS and
    # Windows filesystems, and in both directions so a tracked file cannot
    # replace an ignored directory full of local files.
    target_keys = {unicodedata.normalize("NFC", path).casefold(): path for path in target_paths}
    ignored_keys = {unicodedata.normalize("NFC", path).casefold(): path for path in ignored_paths}
    collisions = []
    for target_key, target_path in target_keys.items():
        for ignored_key in ignored_keys:
            if (target_key == ignored_key or target_key.startswith(ignored_key + "/")
                    or ignored_key.startswith(target_key + "/")):
                collisions.append(target_path)
                break
    return sorted(collisions)


def update_checkout(source, installed=None):
    """Fetch and fast-forward only to the exact commit resolved before fetching."""
    commit = resolve_main_commit(source)
    subprocess.run(["git", "fetch", "--no-tags", GITHUB_REPOSITORY, commit],
                   cwd=source, check=True)
    fetched = subprocess.check_output(
        ["git", "rev-parse", "--verify", "FETCH_HEAD^{commit}"],
        cwd=source, text=True).strip()
    if _validate_commit(fetched) != commit:
        raise RuntimeError("Git 获取的提交与锁定提交不一致")
    target_text = subprocess.check_output(
        ["git", "show", f"{commit}:pyproject.toml"], cwd=source, text=True)
    local_text = (source / "pyproject.toml").read_text(encoding="utf-8")
    target_version = _project_version(target_text)
    if target_version < max(_project_version(local_text), installed or (0, 0, 0)):
        raise RuntimeError("远端版本低于当前版本，拒绝降级")
    collisions = _ignored_collisions(source, commit)
    if collisions:
        raise RuntimeError("更新目标会覆盖被忽略的本地文件，未执行更新：" + "、".join(collisions))
    subprocess.run(["git", "merge", "--ff-only", commit], cwd=source, check=True)
    head = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=source, text=True).strip()
    if _validate_commit(head) != commit:
        raise RuntimeError("更新后的 HEAD 与锁定提交不一致")
    return commit


def windows_launcher(target, executable, name):
    content = f'@echo off\n"%~dp0..\\share\\ocusage-app\\Scripts\\{name}.exe" %*\n'
    legacy = f'@echo off\n"{executable}" %*\n'
    if target.is_symlink():
        raise RuntimeError(f'入口指向其他程序，未覆盖：{target}')
    if target.exists():
        # Older Windows installers produced CRCRLF, decoded as blank lines.
        with target.open(encoding='utf-8', errors='replace', newline='') as stream:
            existing = stream.read()
        if existing in (content, content.replace('\n', '\r\n')):
            return None  # Already current; don't rewrite it.
        normalized = '\n'.join(line for line in existing.splitlines() if line.strip()) + '\n'
        if normalized not in (content, legacy):
            raise RuntimeError(f'入口已存在且内容不同，未覆盖：{target}')
    return content


def write_windows_launcher(target, executable, name):
    content = windows_launcher(target, executable, name)
    if content is not None:
        with target.open('w', encoding='utf-8', newline='') as stream:
            stream.write(content.replace('\n', '\r\n'))


def main():
    parser = argparse.ArgumentParser(description="一键安装/更新 OCU（不清空台账）")
    parser.add_argument("--update", action="store_true", help="将 main 解析为提交后按固定 SHA 快进更新；需要 Git 和仓库访问权限")
    parser.add_argument("--no-path", action="store_true", help="安装启动入口，但不修改 shell 配置或 Windows 用户 PATH")
    args = parser.parse_args()
    if sys.version_info < (3, 9):
        parser.error("需要 Python 3.9 或更高版本")
    source = Path(__file__).resolve().parent
    windows = os.name == "nt"
    app = Path.home() / ".local/share/ocusage-app"
    bindir = app / ("Scripts" if windows else "bin")
    python = bindir / ("python.exe" if windows else "python")
    commands = Path.home() / '.local/bin'
    # Validate both commands before Git, venv or pip can change anything.
    validate_launchers(commands, bindir, windows)
    if args.update:
        if not (source / ".git").exists():
            parser.error("ZIP 源码无法自动拉取；请下载新版 ZIP 后运行安装脚本。")
        # Refuse to silently overwrite local source modifications.
        if subprocess.check_output(["git", "status", "--porcelain"], cwd=source, text=True).strip():
            parser.error("源码目录存在未提交修改，请先处理；未执行更新。")
        commit = update_checkout(source, installed_version(python))
        print(f"已锁定更新提交：{commit}")
    if not python.exists():
        venv.EnvBuilder(with_pip=True).create(app)
    subprocess.run([str(python), "-m", "pip", "install", "--no-cache-dir", "--upgrade", "--force-reinstall", str(source)], check=True)
    commands.mkdir(parents=True, exist_ok=True)
    for name in ("ocu", "ocusage"):
        target = commands / (name + ".cmd" if windows else name)
        executable = bindir / (name + ".exe" if windows else name)
        if windows:
            # ASCII launcher avoids codepage-dependent Unicode installation paths.
            write_windows_launcher(target, executable, name)
        elif not target.is_symlink() and target.exists():
            raise RuntimeError(f"入口已存在且不是符号链接，未覆盖：{target}")
        elif target.is_symlink():
            if target.resolve() != executable.resolve():
                raise RuntimeError(f"入口指向其他程序，未覆盖：{target}")
        else:
            target.symlink_to(executable)
    subprocess.run([str(python), '-m', 'opencode_usage', '--version'], check=True)
    if args.no_path:
        print("安装完成。已跳过 PATH 配置。")
    elif windows:
        configure_windows_path(commands)
        print("安装完成。重新登录或打开刷新了环境变量的终端后运行 ocu。")
    else:
        configure_unix_path(commands)
    if windows:
        exe = str(bindir / 'ocu.exe').replace("'", "''")
        print(f"PowerShell 立即启动：& '{exe}'")
        print(f'cmd 立即启动："{commands / "ocu.cmd"}"')
    else:
        print(f"立即启动：{shlex.quote(str(commands / 'ocu'))}")
    print(f'程序位置：{app}')
    print('现有台账、工作目录指针及设备身份保持不变。')


def configure_windows_path(commands):
    import winreg
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment", 0, winreg.KEY_READ | winreg.KEY_SET_VALUE) as key:
        try:
            value, kind = winreg.QueryValueEx(key, "Path")
        except FileNotFoundError:
            value, kind = "", winreg.REG_EXPAND_SZ
        entries = value.split(';')
        if kind == winreg.REG_EXPAND_SZ and '%' in value:
            entries.extend(winreg.ExpandEnvironmentStrings(value).split(';'))
        if PureWindowsPath(commands) in (PureWindowsPath(p.strip('"')) for p in entries if p):
            return
        winreg.SetValueEx(key, "Path", 0, kind, str(commands) + (";" + value if value else ""))

    import ctypes
    from ctypes import wintypes
    send = ctypes.windll.user32.SendMessageTimeoutW
    send.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM,
                     wintypes.LPCWSTR, wintypes.UINT, wintypes.UINT, ctypes.c_void_p]
    send(0xFFFF, 0x001A, 0, 'Environment', 2, 1000, None)


def configure_unix_path(commands):
    # Compare actual directories (including symlink aliases), not shell expressions:
    # a literal '~' or '$HOME' in the environment is not expanded during command lookup.
    for entry in os.get_exec_path():
        try:
            matches = commands.samefile(entry or os.curdir)
        except OSError:
            continue  # Missing/inaccessible entries are not effective.
        if matches:
            print("安装完成。命令目录已在当前 PATH 中，未修改 shell 配置。")
            return
    rc = shell_rc_path()
    if rc is None:
        print(f"安装完成。如需使用短命令，请自行将 {commands} 加入 PATH。")
        return
    line = b'export PATH="$HOME/.local/bin:$PATH"'
    text = rc.read_bytes() if rc.exists() else b""
    if not any(entry.strip() == line for entry in text.splitlines()):
        with rc.open("ab") as f:
            f.write(b"\n# OCU command entry\n" + line + b"\n")
    print(f"安装完成。新终端运行 ocu；当前终端执行：source {shlex.quote(str(rc))}")


def shell_rc_path():
    shell = Path(os.environ.get("SHELL", "/bin/bash")).name
    if shell == "zsh":
        return Path(os.environ.get("ZDOTDIR") or Path.home()) / ".zshrc"
    if shell == "bash":
        return Path.home() / ".bashrc"
    return None


def validate_launchers(commands, bindir, windows):
    for name in ('ocu', 'ocusage'):
        target = commands / (name + '.cmd' if windows else name)
        executable = bindir / (name + '.exe' if windows else name)
        if windows:
            windows_launcher(target, executable, name)
        elif target.is_symlink():
            if target.resolve() != executable.resolve():
                raise RuntimeError(f'入口指向其他程序，未覆盖：{target}')
        elif target.exists():
            raise RuntimeError(f'入口已存在且不是符号链接，未覆盖：{target}')


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, 'reconfigure'):
            stream.reconfigure(errors='replace')
    try:
        main()
    except (OSError, RuntimeError, subprocess.CalledProcessError) as exc:
        sys.exit(f"安装失败：{exc}")
