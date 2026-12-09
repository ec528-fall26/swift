#!/usr/bin/env python3
"""exp12 -- RingBuilder save edge cases.

Run on Linux from the project root with the patched Swift checkout:
    python3 experiments/bug_fix/exp12_save_edge_cases.py --swift-src ../EC528_swift
"""

import os
import pickle
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from unittest import mock

from atomic_save_support import BuilderCase, run


class TestBuilderSaveEdgeCases(BuilderCase):
    def test_save_after_stale_temp_file(self):
        # A writer killed before its rename can leave a temporary file
        # behind; it must not block or be confused with a later save.
        rb = self.builder
        builder_file = str(self.path)
        stale_file = builder_file + 'stale'
        with open(stale_file, 'wb') as f:
            f.write(b'half-written builder')
        rb.version += 1
        rb.save(builder_file)
        self.assertEqual(rb.version,
                         self.module.RingBuilder.load(builder_file).version)
        with open(stale_file, 'rb') as f:
            self.assertEqual(b'half-written builder', f.read())
        self.assertEqual(
            sorted([self.path.name, self.path.name + 'stale']),
            sorted(os.listdir(self.path.parent)))

    def test_save_relative_path(self):
        # swift-ring-builder is commonly run from the ring directory with a
        # bare builder name.
        rb = self.builder
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(self.path.parent)
        rb.save('relative.builder')
        self.assertEqual(['relative.builder', self.path.name],
                         sorted(os.listdir(self.path.parent)))
        loaded_rb = self.module.RingBuilder.load(
            os.path.join(self.path.parent, 'relative.builder'))
        self.assertEqual(rb.version, loaded_rb.version)

    def test_save_repeatedly_leaves_no_temp_files(self):
        rb = self.builder
        builder_file = str(self.path)
        for _ in range(10):
            rb.version += 1
            rb.save(builder_file)
            self.assertEqual(rb.version,
                             self.module.RingBuilder.load(builder_file).version)
        self.assertEqual([self.path.name], os.listdir(self.path.parent))

    def test_save_to_new_path_leaves_original(self):
        rb = self.builder
        expected = self.previous
        target = os.path.join(self.path.parent, 'copy.builder')
        rb.version += 1
        rb.save(target)
        self.assert_previous()
        self.assertEqual(dict(expected, version=rb.version),
                         self.module.RingBuilder.load(target).to_dict())
        self.assertEqual(['copy.builder', self.path.name],
                         sorted(os.listdir(self.path.parent)))

    def test_save_readers_see_old_or_new_file(self):
        rb = self.builder
        path = str(self.path)
        old = self.module.RingBuilder.load(path).to_dict()
        rb.version += 1
        seen = []
        rename = os.rename

        def observe(src, dst):
            seen.append(self.module.RingBuilder.load(path).to_dict())
            rename(src, dst)
            seen.append(self.module.RingBuilder.load(path).to_dict())

        with mock.patch('os.rename', observe):
            rb.save(path)
        self.assertEqual([old, dict(old, version=rb.version)], seen)

    def test_save_with_concurrent_reader(self):
        rb = self.builder
        path = str(self.path)
        old = self.module.RingBuilder.load(path).to_dict()
        first = rb.version
        last = first + 20
        ready, updated, stop = Event(), Event(), Event()

        def read():
            while not stop.is_set():
                state = self.module.RingBuilder.load(path).to_dict()
                version = state['version']
                self.assertTrue(first <= version <= last)
                self.assertEqual(dict(old, version=version), state)
                ready.set()
                if version > first:
                    updated.set()
                stop.wait(0.001)

        with ThreadPoolExecutor(max_workers=1) as pool:
            reader = pool.submit(read)
            try:
                self.assertTrue(ready.wait(5), 'reader did not start')
                for version in range(first + 1, last + 1):
                    rb.version = version
                    rb.save(path)
                    if version == first + 1:
                        self.assertTrue(updated.wait(5), 'update unseen')
            finally:
                stop.set()
                reader.result(timeout=5)
        self.assertEqual(last, self.module.RingBuilder.load(path).version)

    def test_save_keeps_pickle_format(self):
        rb = self.builder
        path = str(self.path)
        rb.version += 1
        rb.save(path)
        with open(path, 'rb') as fp:
            self.assertEqual(b'\x80\x02', fp.read(2))  # Pickle protocol 2
            fp.seek(0)
            self.assertEqual(rb.to_dict(), pickle.load(fp))
            self.assertEqual(b'', fp.read())


if __name__ == '__main__':
    raise SystemExit(run('RingBuilder save edge cases.',
                         TestBuilderSaveEdgeCases, __file__))
