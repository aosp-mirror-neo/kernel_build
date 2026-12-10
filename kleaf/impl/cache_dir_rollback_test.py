# Copyright (C) 2026 The Android Open Source Project
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#       http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Tests for cache_dir_rollback."""

import contextlib
import io
import os
import pathlib
import tempfile
import unittest

from absl.testing import absltest

import cache_dir_rollback

_BASE_NS = 1_700_000_000_000_000_000
_SEC = 1_000_000_000


def _write_with_mtime(path: pathlib.Path, content: str, mtime_ns: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    os.utime(path, ns=(mtime_ns, mtime_ns))


class CacheDirRollbackTest(unittest.TestCase):

    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.root = pathlib.Path(self.tempdir.name) / "cache_entry"
        self.root.mkdir()
        self.sentinel = self.root / ".kleaf_dirty"

    def tearDown(self):
        # Ensure any read-only test directories can be cleaned up.
        for dirpath, _, _ in os.walk(self.tempdir.name):
            os.chmod(dirpath, os.stat(dirpath).st_mode | 0o700)
        self.tempdir.cleanup()

    def test_missing_sentinel_is_noop(self):
        obj = self.root / "common" / "foo.o"
        _write_with_mtime(obj, "obj", _BASE_NS)

        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            cache_dir_rollback.main(self.root, self.sentinel, 2.0)

        self.assertTrue(obj.exists())
        self.assertEqual(stderr.getvalue(), "")

    def test_removes_dirty_files_across_kernel_and_ext_mod_preserves_warm(self):
        warm_kernel = self.root / "common" / "warm.o"
        dirty_kernel = self.root / "common" / "dirty.o"
        dirty_cmd = self.root / "common" / ".dirty.o.cmd"
        boundary_file = self.root / "common" / "within_margin.o"
        warm_ext = self.root / "ext_mod" / "warm_mod.o"
        dirty_ext = self.root / "ext_mod" / ".dirty_mod.o.cmd"

        _write_with_mtime(warm_kernel, "warm", _BASE_NS - 10 * _SEC)
        _write_with_mtime(warm_ext, "warm", _BASE_NS - 5 * _SEC)
        _write_with_mtime(boundary_file, "margin", _BASE_NS - 1 * _SEC)
        _write_with_mtime(self.sentinel, "", _BASE_NS)
        _write_with_mtime(dirty_kernel, "dirty", _BASE_NS + 1 * _SEC)
        _write_with_mtime(dirty_cmd, "$(wildcard ", _BASE_NS + 1 * _SEC)
        _write_with_mtime(dirty_ext, "$(wildcard ", _BASE_NS + 2 * _SEC)

        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            cache_dir_rollback.main(self.root, self.sentinel, 2.0)

        self.assertTrue(warm_kernel.exists())
        self.assertTrue(warm_ext.exists())
        self.assertFalse(boundary_file.exists())
        self.assertFalse(dirty_kernel.exists())
        self.assertFalse(dirty_cmd.exists())
        self.assertFalse(dirty_ext.exists())
        self.assertTrue((self.root / "common").is_dir())
        self.assertTrue((self.root / "ext_mod").is_dir())
        self.assertIn("INFO: Previous build in", stderr.getvalue())
        self.assertIn("removed 4 dirty files.", stderr.getvalue())

    def test_preserves_config_tags_and_sentinel_mtime(self):
        tags = self.root / "kleaf_config_tags.json"
        _write_with_mtime(self.sentinel, "", _BASE_NS)
        _write_with_mtime(tags, "{}\n", _BASE_NS + 5 * _SEC)

        removed = cache_dir_rollback.rollback_dir(self.root, self.sentinel)

        self.assertEqual(removed, 0)
        self.assertTrue(tags.exists())
        self.assertTrue(self.sentinel.exists())
        self.assertEqual(os.lstat(self.sentinel).st_mtime_ns, _BASE_NS)

    def test_removes_stray_depfile_and_paired_target_and_cmd_even_if_old(self):
        old_ns = _BASE_NS - 3600 * _SEC
        dep = self.root / "ext_mod" / ".foo.o.d"
        obj = self.root / "ext_mod" / "foo.o"
        cmd = self.root / "ext_mod" / ".foo.o.cmd"
        unrelated = self.root / "ext_mod" / "bar.o"

        _write_with_mtime(dep, "foo.o: foo.c\n", old_ns)
        _write_with_mtime(obj, "partial", old_ns)
        _write_with_mtime(cmd, "truncated", old_ns)
        _write_with_mtime(unrelated, "good", old_ns)
        _write_with_mtime(self.sentinel, "", _BASE_NS)

        removed = cache_dir_rollback.rollback_dir(self.root, self.sentinel)

        self.assertEqual(removed, 3)
        self.assertFalse(dep.exists())
        self.assertFalse(obj.exists())
        self.assertFalse(cmd.exists())
        self.assertTrue(unrelated.exists())

    def test_does_not_traverse_symlinks_and_handles_broken_symlinks(self):
        outside = pathlib.Path(self.tempdir.name) / "outside_src"
        outside_file = outside / "kernel.c"
        _write_with_mtime(outside_file, "int main(void) {}", _BASE_NS + 5 * _SEC)

        src_link = self.root / "common" / "source"
        src_link.parent.mkdir(parents=True, exist_ok=True)
        os.symlink(outside, src_link)
        os.utime(src_link, ns=(_BASE_NS - 10 * _SEC, _BASE_NS - 10 * _SEC), follow_symlinks=False)

        broken_link = self.root / "common" / "broken"
        os.symlink(outside / "nonexistent", broken_link)
        os.utime(broken_link, ns=(_BASE_NS + 1 * _SEC, _BASE_NS + 1 * _SEC), follow_symlinks=False)

        _write_with_mtime(self.sentinel, "", _BASE_NS)

        removed = cache_dir_rollback.rollback_dir(self.root, self.sentinel)

        self.assertEqual(removed, 1)
        self.assertTrue(outside_file.exists())
        self.assertTrue(src_link.is_symlink())
        self.assertFalse(broken_link.is_symlink())

    def test_removes_dirty_file_in_readonly_subdirectory(self):
        subdir = self.root / "common" / "ro_dir"
        dirty = subdir / "dirty.o"
        _write_with_mtime(dirty, "dirty", _BASE_NS + 1 * _SEC)
        _write_with_mtime(self.sentinel, "", _BASE_NS)
        os.chmod(subdir, 0o555)

        removed = cache_dir_rollback.rollback_dir(self.root, self.sentinel)

        self.assertEqual(removed, 1)
        self.assertFalse(dirty.exists())


if __name__ == "__main__":
    absltest.main()
