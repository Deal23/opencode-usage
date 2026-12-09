import hashlib
import importlib.util
import io
import json
import stat
import tempfile
import unittest
import warnings
import zipfile
from pathlib import Path
from unittest.mock import patch

from opencode_usage import update


COMMIT = "a" * 40
OTHER_COMMIT = "c" * 40
TREE = "b" * 40
ROOT = f"opencode-usage-{COMMIT}"


def as_bytes(value):
    return value if isinstance(value, bytes) else value.encode("utf-8")


def git_blob_sha(data):
    data = as_bytes(data)
    return hashlib.sha1(b"blob " + str(len(data)).encode("ascii") + b"\0" + data).hexdigest()


def project_files(version=None, package_version=None):
    version = version or update.__version__
    package_version = package_version or version
    return {
        "pyproject.toml": f'[project]\nname = "opencode-usage"\nversion = "{version}"\n',
        "src/opencode_usage/__init__.py": f'__version__ = "{package_version}"\n',
        "README.md": "verified source\n",
    }


def commit_payload():
    # Shape returned by GET /repos/{owner}/{repo}/commits/main.
    return {"sha": COMMIT, "commit": {"tree": {"sha": TREE}}}


def tree_payload(files, tree_sha=TREE, truncated=False):
    entries = []
    directories = set()
    for path, data in files.items():
        parts = path.split("/")
        for index in range(1, len(parts)):
            directory = "/".join(parts[:index])
            if directory not in directories:
                directories.add(directory)
                entries.append({"path": directory, "mode": "040000", "type": "tree", "sha": "d" * 40})
        entries.append({"path": path, "mode": "100644", "type": "blob", "sha": git_blob_sha(data)})
    return {"sha": tree_sha, "truncated": truncated, "tree": entries}


def archive_bytes(files, root=ROOT, comment=b""):
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.comment = comment
        for path, content in files.items():
            archive.writestr(f"{root}/{path}", as_bytes(content))
    return data.getvalue()


class Response:
    def __init__(self, data, content_length=None):
        self.data = as_bytes(data)
        self.stream = io.BytesIO(self.data)
        self.headers = {}
        if content_length is None:
            self.headers["Content-Length"] = str(len(self.data))
        elif content_length is not False:
            self.headers["Content-Length"] = str(content_length)

    def read(self, size=-1):
        return self.stream.read(size)

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.stream.close()


def json_response(value):
    return Response(json.dumps(value).encode("utf-8"))


def update_transport(files=None, archive_files=None, archive_data=None,
                     commit=None, tree=None, archive_length=None):
    files = project_files() if files is None else files
    archive_files = files if archive_files is None else archive_files
    archive_data = archive_bytes(archive_files) if archive_data is None else archive_data
    commit = commit_payload() if commit is None else commit
    tree = tree_payload(files) if tree is None else tree
    calls = []

    def open_url(request, timeout=None):
        url = request.full_url
        calls.append(url)
        if url == update.COMMIT_URL:
            return json_response(commit)
        if url == update.TREE_URL.format(tree=TREE):
            return json_response(tree)
        if url in {template.format(commit=COMMIT) for template in update.ARCHIVE_URLS}:
            return Response(archive_data, content_length=archive_length)
        raise AssertionError(f"unexpected URL: {url}")

    return calls, open_url


class UpdateSecurityTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.folder = Path(self.temp.name)
        notice = patch.object(update, "notice")
        notice.start()
        self.addCleanup(notice.stop)

    def download(self, **kwargs):
        calls, open_url = update_transport(**kwargs)
        with patch.object(update, "urlopen", side_effect=open_url):
            project = update.download_source(self.folder)
        return project, calls

    def assert_no_verified_archive(self):
        for name in ("source.zip", "source.zip.part", "source.zip.sha256", "source.zip.json"):
            self.assertFalse((self.folder / name).exists(), name)

    def test_download_resolves_once_and_pins_archive_and_tree_urls(self):
        files = project_files()
        project, calls = self.download(files=files)
        expected_archive_urls = [template.format(commit=COMMIT) for template in update.ARCHIVE_URLS]
        self.assertEqual(calls, [update.COMMIT_URL, update.TREE_URL.format(tree=TREE), expected_archive_urls[0]])
        self.assertTrue((project / "pyproject.toml").is_file())
        self.assertFalse(any("refs/heads" in url or url.endswith("/main") for url in calls[2:]))
        digest = hashlib.sha256(archive_bytes(files)).hexdigest()
        self.assertEqual((self.folder / "source.zip.sha256").read_text(encoding="ascii"), f"{digest}  source.zip\n")
        record = json.loads((self.folder / "source.zip.json").read_text(encoding="utf-8"))
        self.assertEqual(record["sha256"], digest)
        self.assertEqual(record["commit"], COMMIT)
        self.assertEqual(record["tree"], TREE)

    def test_version_check_uses_commit_pinned_raw_url(self):
        calls, _ = update_transport()
        raw = Response(f'version = "99.0.0"\n')

        def open_version(request, timeout=None):
            url = request.full_url
            calls.append(url)
            if url == update.COMMIT_URL:
                return json_response(commit_payload())
            if url == update.VERSION_URL.format(commit=COMMIT):
                return raw
            raise AssertionError(url)

        with patch("opencode_usage.core.DEFAULT_LEDGER", self.folder / "ledger.db"), \
             patch.object(update, "urlopen", side_effect=open_version):
            self.assertIn("发现新版本 99.0.0", update.check(force=True))
        self.assertEqual(calls, [update.COMMIT_URL, update.VERSION_URL.format(commit=COMMIT)])
        self.assertNotIn("main", calls[1])

    def test_version_check_api_fallback_stays_on_same_commit(self):
        responses = [json_response(commit_payload()), OSError("raw unavailable"),
                     Response(f'version = "99.0.0"\n')]
        with patch("opencode_usage.core.DEFAULT_LEDGER", self.folder / "ledger.db"), \
             patch.object(update, "urlopen", side_effect=responses) as fetch:
            self.assertIn("发现新版本 99.0.0", update.check(force=True))
        urls = [call.args[0].full_url for call in fetch.call_args_list]
        self.assertEqual(urls, [update.COMMIT_URL, update.VERSION_URL.format(commit=COMMIT),
                                update.API_VERSION_URL.format(commit=COMMIT)])

    def test_archive_retry_reuses_the_same_pinned_commit(self):
        calls, open_url = update_transport()
        first_archive = update.ARCHIVE_URLS[0].format(commit=COMMIT)
        failed = []

        def flaky_open(request, timeout=None):
            if request.full_url == first_archive and not failed:
                calls.append(request.full_url)
                failed.append(True)
                raise OSError("first mirror unavailable")
            return open_url(request, timeout=timeout)

        with patch.object(update, "urlopen", side_effect=flaky_open):
            project = update.download_source(self.folder)
        self.assertTrue((project / "pyproject.toml").is_file())
        self.assertEqual(calls.count(update.COMMIT_URL), 1)
        archive_calls = [url for url in calls if "/zip/" in url or "/archive/" in url]
        self.assertEqual(archive_calls, [first_archive, update.ARCHIVE_URLS[1].format(commit=COMMIT)])

    def test_archive_root_must_match_the_pinned_commit(self):
        files = project_files()
        _, open_url = update_transport(files=files, archive_data=archive_bytes(files, root="mutable-main"))
        with patch.object(update, "urlopen", side_effect=open_url):
            with self.assertRaisesRegex(OSError, "根目录与锁定提交不匹配"):
                update.download_source(self.folder)
        self.assert_no_verified_archive()

    def test_tree_blob_mismatch_fails_closed(self):
        files = project_files()
        changed = dict(files)
        changed["README.md"] = "tampered source\n"
        calls, open_url = update_transport(files=files, archive_files=changed)
        with patch.object(update, "urlopen", side_effect=open_url):
            with self.assertRaisesRegex(OSError, "校验失败"):
                update.download_source(self.folder)
        self.assertEqual(calls.count(update.COMMIT_URL), 1)
        self.assertEqual(len([url for url in calls if "/zip/" in url or "/archive/" in url]), 4)
        self.assert_no_verified_archive()

    def test_recorded_zip_sha256_mismatch_fails_closed(self):
        files = project_files()
        self.download(files=files)
        original = (self.folder / "source.zip").read_bytes()
        original_record = (self.folder / "source.zip.sha256").read_text(encoding="ascii")
        changed_zip = archive_bytes(files, comment=b"different ZIP metadata")
        self.assertNotEqual(hashlib.sha256(changed_zip).digest(), hashlib.sha256(original).digest())
        calls, open_url = update_transport(files=files, archive_data=changed_zip)
        with patch.object(update, "urlopen", side_effect=open_url):
            with self.assertRaisesRegex(OSError, "SHA256"):
                update.download_source(self.folder)
        self.assertEqual((self.folder / "source.zip").read_bytes(), original)
        self.assertEqual((self.folder / "source.zip.sha256").read_text(encoding="ascii"), original_record)
        self.assertEqual(calls.count(update.COMMIT_URL), 1)

    def test_advertised_archive_truncation_is_rejected(self):
        files = project_files()
        full = archive_bytes(files)
        calls, open_url = update_transport(files=files, archive_data=full[:-12], archive_length=len(full))
        with patch.object(update, "urlopen", side_effect=open_url):
            with self.assertRaisesRegex(OSError, "不完整"):
                update.download_source(self.folder)
        self.assertEqual(len([url for url in calls if "/zip/" in url or "/archive/" in url]), 4)
        self.assert_no_verified_archive()

    def test_zip_level_truncation_without_content_length_is_rejected(self):
        files = project_files()
        full = archive_bytes(files)
        calls, open_url = update_transport(files=files, archive_data=full[:-12], archive_length=False)
        with patch.object(update, "urlopen", side_effect=open_url):
            with self.assertRaises(OSError):
                update.download_source(self.folder)
        self.assertEqual(len([url for url in calls if "/zip/" in url or "/archive/" in url]), 4)
        self.assert_no_verified_archive()

    def test_corrupt_deflate_payload_retries_without_leaking_zlib_error(self):
        files = project_files()
        corrupted = bytearray(archive_bytes(files))
        # The first local file is pyproject.toml. Corrupt its DEFLATE payload while
        # leaving the central directory intact so zipfile opens the archive.
        name_length = int.from_bytes(corrupted[26:28], "little")
        extra_length = int.from_bytes(corrupted[28:30], "little")
        payload_offset = 30 + name_length + extra_length
        corrupted[payload_offset] ^= 0xFF
        calls, open_url = update_transport(files=files, archive_data=bytes(corrupted))
        with patch.object(update, "urlopen", side_effect=open_url):
            with self.assertRaises(OSError):
                update.download_source(self.folder)
        self.assertEqual(len([url for url in calls if "/zip/" in url or "/archive/" in url]), 4)
        self.assert_no_verified_archive()

    def test_traversal_and_backslash_paths_are_rejected(self):
        files = project_files()
        escape = self.folder.parent / "ocu-security-escape.txt"
        self.assertFalse(escape.exists())
        for bad_path in ("../ocu-security-escape.txt", "..\\ocu-security-escape.txt"):
            with self.subTest(path=bad_path):
                changed = dict(files)
                changed[bad_path] = "bad"
                _, open_url = update_transport(files=files, archive_files=changed)
                with patch.object(update, "urlopen", side_effect=open_url):
                    with self.assertRaisesRegex(OSError, "路径不安全"):
                        update.download_source(self.folder)
                self.assertFalse(escape.exists())
                self.assert_no_verified_archive()

    def test_downgrade_is_rejected(self):
        files = project_files(version="0.0.0")
        _, open_url = update_transport(files=files)
        with patch.object(update, "urlopen", side_effect=open_url):
            with self.assertRaisesRegex(OSError, "降级"):
                update.download_source(self.folder)
        self.assert_no_verified_archive()

    def test_expected_version_mismatch_is_rejected(self):
        _, open_url = update_transport()
        with patch.object(update, "urlopen", side_effect=open_url):
            with self.assertRaisesRegex(OSError, "校验目标不一致"):
                update.download_source(self.folder, expected_version="99.0.0")
        self.assert_no_verified_archive()

    def test_package_version_mismatch_is_rejected(self):
        files = project_files(package_version="99.0.0")
        _, open_url = update_transport(files=files)
        with patch.object(update, "urlopen", side_effect=open_url):
            with self.assertRaisesRegex(OSError, "元数据不一致"):
                update.download_source(self.folder)
        self.assert_no_verified_archive()

    def test_missing_or_unexpected_archive_files_are_rejected(self):
        files = project_files()
        missing = dict(files)
        missing.pop("README.md")
        extra = dict(files)
        extra["unexpected.txt"] = "not in the commit tree"
        for archive_files in (missing, extra):
            with self.subTest(archive_files=sorted(archive_files)):
                _, open_url = update_transport(files=files, archive_files=archive_files)
                with patch.object(update, "urlopen", side_effect=open_url):
                    with self.assertRaisesRegex(OSError, "文件与 GitHub 提交树不一致"):
                        update.download_source(self.folder)
                self.assert_no_verified_archive()

    def test_malformed_commit_responses_are_rejected(self):
        payloads = [
            b"not json",
            b"[]",
            json.dumps({"sha": "bad", "tree": {"sha": TREE}}).encode("utf-8"),
            json.dumps({"sha": COMMIT}).encode("utf-8"),
            json.dumps({"sha": COMMIT, "tree": {"sha": "bad"}}).encode("utf-8"),
        ]
        for payload in payloads:
            with self.subTest(payload=payload), patch.object(update, "urlopen", return_value=Response(payload)):
                with self.assertRaises(ValueError):
                    update.resolve_update()

    def test_malformed_tree_responses_are_rejected(self):
        valid = tree_payload(project_files())
        payloads = [
            [],
            {"sha": OTHER_COMMIT, "truncated": False, "tree": valid["tree"]},
            {"sha": TREE, "truncated": True, "tree": valid["tree"]},
            {"sha": TREE, "tree": valid["tree"]},
            {"sha": TREE, "truncated": False, "tree": "bad"},
            {"sha": TREE, "truncated": False, "tree": [{"path": "../bad", "mode": "100644", "type": "blob", "sha": "a" * 40}]},
            {"sha": TREE, "truncated": False, "tree": [{"path": "pyproject.toml", "mode": "100644", "type": "blob", "sha": "bad"}]},
            {"sha": TREE, "truncated": False, "tree": [{"path": "link", "mode": "120000", "type": "blob", "sha": "a" * 40}]},
            {"sha": TREE, "truncated": False, "tree": [{"path": "submodule", "mode": "160000", "type": "commit", "sha": "a" * 40}]},
            {"sha": TREE, "truncated": False, "tree": valid["tree"] + [valid["tree"][0]]},
        ]
        resolution = update.UpdateResolution(COMMIT, TREE)
        for payload in payloads:
            with self.subTest(payload=payload), \
                 patch.object(update, "urlopen", return_value=json_response(payload)):
                with self.assertRaises(ValueError):
                    update.fetch_update_tree(resolution)

    def test_truncated_tree_stops_before_any_archive_request(self):
        calls, open_url = update_transport(tree={"sha": TREE, "truncated": True,
                                                 "tree": tree_payload(project_files())["tree"]})
        with patch.object(update, "urlopen", side_effect=open_url):
            with self.assertRaisesRegex(OSError, "文件树不完整"):
                update.download_source(self.folder)
        self.assertEqual(calls, [update.COMMIT_URL, update.TREE_URL.format(tree=TREE)])
        self.assert_no_verified_archive()

    def test_malformed_archive_content_length_is_rejected(self):
        _, open_url = update_transport(archive_length="not-a-number")
        with patch.object(update, "urlopen", side_effect=open_url):
            with self.assertRaisesRegex(OSError, "长度响应无效"):
                update.download_source(self.folder)
        self.assert_no_verified_archive()

    def test_symlink_archive_member_is_rejected(self):
        files = project_files()
        data = io.BytesIO()
        with zipfile.ZipFile(data, "w") as archive:
            archive.writestr(f"{ROOT}/pyproject.toml", files["pyproject.toml"])
            archive.writestr(f"{ROOT}/src/opencode_usage/__init__.py", files["src/opencode_usage/__init__.py"])
            link = zipfile.ZipInfo(f"{ROOT}/README.md")
            link.create_system = 3
            link.external_attr = (stat.S_IFLNK | 0o777) << 16
            archive.writestr(link, "target")
        _, open_url = update_transport(files=files, archive_data=data.getvalue())
        with patch.object(update, "urlopen", side_effect=open_url):
            with self.assertRaisesRegex(OSError, "非常规文件"):
                update.download_source(self.folder)
        self.assert_no_verified_archive()

    def test_duplicate_archive_paths_are_rejected(self):
        files = project_files()
        data = io.BytesIO()
        with zipfile.ZipFile(data, "w") as archive:
            for path, content in files.items():
                archive.writestr(f"{ROOT}/{path}", content)
            with warnings.catch_warnings():
                warnings.simplefilter("ignore", UserWarning)
                archive.writestr(f"{ROOT}/README.md", files["README.md"])
        _, open_url = update_transport(files=files, archive_data=data.getvalue())
        with patch.object(update, "urlopen", side_effect=open_url):
            with self.assertRaisesRegex(OSError, "重复路径"):
                update.download_source(self.folder)
        self.assert_no_verified_archive()

    def test_malformed_checksum_record_fails_before_archive_download(self):
        self.download()
        (self.folder / "source.zip.sha256").write_text("invalid\n", encoding="ascii")
        calls, open_url = update_transport()
        with patch.object(update, "urlopen", side_effect=open_url):
            with self.assertRaisesRegex(OSError, "SHA256 记录无效"):
                update.download_source(self.folder)
        self.assertEqual(calls, [update.COMMIT_URL, update.TREE_URL.format(tree=TREE)])
        self.assertTrue((self.folder / "source.zip").is_file())


class InstallerPinningTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        source = Path(__file__).resolve().parents[1] / "install.py"
        spec = importlib.util.spec_from_file_location("ocu_installer_security", source)
        cls.installer = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.installer)

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.source = Path(self.temp.name)
        (self.source / "pyproject.toml").write_text(
            f'[project]\nversion = "{update.__version__}"\n', encoding="utf-8")

    def test_update_fetches_and_merges_only_the_resolved_commit(self):
        outputs = [f"{COMMIT}\trefs/heads/main\n", COMMIT + "\n",
                   f'[project]\nversion = "{update.__version__}"\n',
                   "README.md\0src/opencode_usage/__init__.py\0", "", COMMIT + "\n"]
        with patch.object(self.installer.subprocess, "check_output", side_effect=outputs) as check, \
             patch.object(self.installer.subprocess, "run") as run:
            self.assertEqual(self.installer.update_checkout(self.source), COMMIT)
        commands = [call.args[0] for call in check.call_args_list]
        self.assertEqual(commands[0], ["git", "ls-remote", "--exit-code", "--refs",
                                      self.installer.GITHUB_REPOSITORY, "refs/heads/main"])
        self.assertEqual(commands[3], ["git", "ls-tree", "-r", "--name-only", "-z", COMMIT])
        self.assertEqual(commands[4], ["git", "ls-files", "--others", "--ignored",
                                      "--exclude-standard", "-z"])
        run_commands = [call.args[0] for call in run.call_args_list]
        self.assertEqual(run_commands, [
            ["git", "fetch", "--no-tags", self.installer.GITHUB_REPOSITORY, COMMIT],
            ["git", "merge", "--ff-only", COMMIT],
        ])
        self.assertFalse(any("pull" in command for command in run_commands))
        self.assertFalse(any("main" in command for command in run_commands))

    def test_update_rejects_malformed_ls_remote_output(self):
        outputs = ["", "bad\trefs/heads/main\n", f"{COMMIT}\trefs/heads/other\n",
                   f"{COMMIT}\trefs/heads/main\n{OTHER_COMMIT}\trefs/heads/main\n"]
        for output in outputs:
            with self.subTest(output=output), \
                 patch.object(self.installer.subprocess, "check_output", return_value=output), \
                 patch.object(self.installer.subprocess, "run") as run:
                with self.assertRaises(RuntimeError):
                    self.installer.update_checkout(self.source)
                run.assert_not_called()

    def test_update_rejects_fetch_head_mismatch_before_merge(self):
        outputs = [f"{COMMIT}\trefs/heads/main\n", OTHER_COMMIT + "\n"]
        with patch.object(self.installer.subprocess, "check_output", side_effect=outputs), \
             patch.object(self.installer.subprocess, "run") as run:
            with self.assertRaisesRegex(RuntimeError, "锁定提交不一致"):
                self.installer.update_checkout(self.source)
        self.assertEqual([call.args[0][1] for call in run.call_args_list], ["fetch"])

    def test_update_rejects_downgrade_before_merge(self):
        outputs = [f"{COMMIT}\trefs/heads/main\n", COMMIT + "\n",
                   '[project]\nversion = "0.0.0"\n']
        with patch.object(self.installer.subprocess, "check_output", side_effect=outputs), \
             patch.object(self.installer.subprocess, "run") as run:
            with self.assertRaisesRegex(RuntimeError, "拒绝降级"):
                self.installer.update_checkout(self.source)
        self.assertEqual([call.args[0][1] for call in run.call_args_list], ["fetch"])

    def test_update_rejects_ignored_local_file_collision_before_merge(self):
        outputs = [f"{COMMIT}\trefs/heads/main\n", COMMIT + "\n",
                   f'[project]\nversion = "{update.__version__}"\n',
                   "secret.txt\0src/opencode_usage/__init__.py\0", "secret.txt\0"]
        with patch.object(self.installer.subprocess, "check_output", side_effect=outputs), \
             patch.object(self.installer.subprocess, "run") as run:
            with self.assertRaisesRegex(RuntimeError, "被忽略的本地文件"):
                self.installer.update_checkout(self.source)
        self.assertEqual([call.args[0][1] for call in run.call_args_list], ["fetch"])

    def test_update_rejects_ignored_directory_and_case_only_collisions(self):
        cases = [
            ("assets\0", "assets/local.txt\0"),
            ("secret.txt\0", "Secret.txt\0"),
            ("caf\u00e9.txt\0", "cafe\u0301.txt\0"),
        ]
        for target, ignored in cases:
            with self.subTest(target=target, ignored=ignored):
                outputs = [f"{COMMIT}\trefs/heads/main\n", COMMIT + "\n",
                           f'[project]\nversion = "{update.__version__}"\n',
                           target, ignored]
                with patch.object(self.installer.subprocess, "check_output", side_effect=outputs), \
                     patch.object(self.installer.subprocess, "run") as run:
                    with self.assertRaisesRegex(RuntimeError, "被忽略的本地文件"):
                        self.installer.update_checkout(self.source)
                self.assertEqual([call.args[0][1] for call in run.call_args_list], ["fetch"])

    def test_update_rejects_downgrade_against_installed_version(self):
        outputs = [f"{COMMIT}\trefs/heads/main\n", COMMIT + "\n",
                   f'[project]\nversion = "{update.__version__}"\n']
        with patch.object(self.installer.subprocess, "check_output", side_effect=outputs), \
             patch.object(self.installer.subprocess, "run") as run:
            with self.assertRaisesRegex(RuntimeError, "拒绝降级"):
                self.installer.update_checkout(self.source, installed=(99, 0, 0))
        self.assertEqual([call.args[0][1] for call in run.call_args_list], ["fetch"])

    def test_update_rejects_head_mismatch_after_merge(self):
        outputs = [f"{COMMIT}\trefs/heads/main\n", COMMIT + "\n",
                   f'[project]\nversion = "{update.__version__}"\n',
                   "README.md\0src/opencode_usage/__init__.py\0", "", OTHER_COMMIT + "\n"]
        with patch.object(self.installer.subprocess, "check_output", side_effect=outputs), \
             patch.object(self.installer.subprocess, "run"):
            with self.assertRaisesRegex(RuntimeError, "HEAD 与锁定提交不一致"):
                self.installer.update_checkout(self.source)


if __name__ == "__main__":
    unittest.main()
