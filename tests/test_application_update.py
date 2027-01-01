import unittest
from unittest.mock import patch

from hcm import application_update


class ReleaseMetadataTest(unittest.TestCase):
    def test_release_is_read_only_and_stable(self):
        for draft, pre, tag in ((True, False, "v1.2.3"), (False, True, "v1.2.3"), (False, False, "bad")):
            with patch.object(application_update.versions, "fetch", return_value=application_update.json.dumps(
                    {"draft": draft, "prerelease": pre, "tag_name": tag})) as fetch:
                with self.assertRaises(ValueError):
                    application_update.stable_release_metadata()
                fetch.assert_called_once_with("api.github.com", "/repos/alexchwong/hermes-container-manager/releases/latest")
