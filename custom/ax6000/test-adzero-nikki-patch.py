import importlib.util
from pathlib import Path
import unittest

spec = importlib.util.spec_from_file_location('patch', Path(__file__).with_name('patch-adzero-nikki.py'))
patch = importlib.util.module_from_spec(spec)
spec.loader.exec_module(patch)


class PatchContract(unittest.TestCase):
    def test_exact_anchor_and_idempotence(self):
        original = 'before\n' + patch.ANCHOR + patch.RESTART + 'after\n'
        result = patch.patched(original)
        self.assertEqual(result.replace(patch.PATCH, '').replace(patch.CACHE_HOOK, ''), original)
        self.assertEqual(patch.patched(result), result)

    def test_upstream_drift_is_rejected(self):
        with self.assertRaises(AssertionError):
            patch.patched('different adapter')
        with self.assertRaises(AssertionError):
            patch.patched(patch.ANCHOR * 2)

    def test_modified_local_patch_is_rejected(self):
        with self.assertRaises(AssertionError):
            patch.patched(patch.MARKER + '\n')


if __name__ == '__main__':
    unittest.main()
