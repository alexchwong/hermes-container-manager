import unittest

from hcm.managed_profiles import remove_keys


class AgentFilesTest(unittest.TestCase):
    def test_copied_key_removal_preserves_crlf_and_unrelated_text(self):
        original = '# header\r\nexport LM_API_KEY="temporary"\r\nOTHER=value  # comment\r\n'
        self.assertEqual(remove_keys(original, {"LM_API_KEY"}), '# header\r\nOTHER=value  # comment\r\n')
        with self.assertRaisesRegex(ValueError, "multiline"):
            remove_keys('LM_API_KEY="line 1\nline 2"\n', {"LM_API_KEY"})
