#!/usr/bin/env python3
"""exp11 -- Composite file permissions.

Run on Linux from the project root with the patched Swift checkout:
    python3 experiments/bug_fix/exp11_composite_save_file_mode.py --swift-src ../EC528_swift
"""

import os
import stat

from composite_save_support import CompositeCase, make_composite, run


class TestCompositeSaveFileMode(CompositeCase):
    def test_save_does_not_change_file_mode(self):
        cb, cb_file = self.composite, str(self.path)
        for mode in (0o600, 0o640, 0o644, 0o660, 0o664):
            with self.subTest(mode=oct(mode)):
                os.chmod(cb_file, mode)
                for _ in range(3):
                    cb.version += 1
                    cb.save(cb_file)
                    new_mode = stat.S_IMODE(os.stat(cb_file).st_mode)
                    self.assertEqual(mode, new_mode,
                                     'save changed mode from %04o to %04o'
                                     % (mode, new_mode))
                    self.assertEqual(
                        cb.version,
                        self.module.CompositeRingBuilder.load(cb_file).version)

    def test_first_save_mode_within_umask(self):
        directory = self.path.parent / 'first-save'
        directory.mkdir()
        fresh = make_composite(self.module, directory)
        probe = directory / 'probe.json'
        path = directory / 'first-save.json'
        previous = os.umask(0o022)
        try:
            probe.write_text('{}')
            fresh.save(str(path))
        finally:
            os.umask(previous)
        plain = stat.S_IMODE(probe.stat().st_mode)
        actual = stat.S_IMODE(path.stat().st_mode)
        self.assertEqual(0, actual & ~plain,
                         'first save gave %04o, plain create gives %04o'
                         % (actual, plain))


if __name__ == '__main__':
    raise SystemExit(run('Composite file permissions.',
                         TestCompositeSaveFileMode, __file__))
