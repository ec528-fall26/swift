#!/usr/bin/env python3
"""exp13 -- RingBuilder file permissions.

Run on Linux from the project root with the patched Swift checkout:
    python3 experiments/bug_fix/exp13_save_file_mode.py --swift-src ../EC528_swift
"""

import os
import stat

from atomic_save_support import BuilderCase, make_builder, run


class TestBuilderSaveFileMode(BuilderCase):
    def test_save_does_not_change_file_mode(self):
        rb, path = self.builder, str(self.path)
        initial_id = rb.id
        for mode in (0o600, 0o640, 0o644, 0o660, 0o664):
            with self.subTest(mode=oct(mode)):
                os.chmod(path, mode)
                for _ in range(3):
                    rb.version += 1
                    rb.save(path)
                    self.assertEqual(mode, stat.S_IMODE(os.stat(path).st_mode))
                    loaded = self.module.RingBuilder.load(path)
                    self.assertEqual(rb.version, loaded.version)
                    self.assertEqual(initial_id, loaded.id)

    def test_first_save_mode_within_umask(self):
        rb = make_builder(self.module)
        for mask in (0o022, 0o077, 0o277):
            with self.subTest(mask=oct(mask)):
                path = os.path.join(self.path.parent, '%03o.builder' % mask)
                previous = os.umask(mask)
                try:
                    rb.save(path)
                finally:
                    os.umask(previous)
                mode = stat.S_IMODE(os.stat(path).st_mode)
                self.assertEqual(0, mode & ~(0o666 & ~mask))


if __name__ == '__main__':
    raise SystemExit(run('RingBuilder file permissions.',
                         TestBuilderSaveFileMode, __file__))
