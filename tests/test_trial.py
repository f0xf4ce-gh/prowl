import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from trial import run as trial  # noqa: E402


class Scores(unittest.TestCase):
    def result(self, **fields):
        return {"bug": None, "found": False, "others": [], "unchecked": [], **fields}

    def test_an_incomplete_review_is_not_quiet(self):
        text = trial.summary([self.result(), self.result(unchecked=["x"]), self.result(others=[{}]),
                              self.result(bug="b", found=True), self.result(bug="b")])
        self.assertIn("Known bugs found: 1 of 2", text)
        self.assertIn("Clean ones kept quiet: 1 of 3", text)
        self.assertIn("to judge: 1", text)
        self.assertIn("Incomplete reviews: 1", text)

    def test_only_a_test_the_fix_passes_counts_as_the_known_bug(self):
        findings = [dict(test_path=p, test_code="", command="") for p in ("a", "b", "c", "exists")]
        codes = {"a": (0, ""), "b": (1, ""), "c": (None, ""), "exists": trial.ReviewError("exists")}
        with mock.patch.object(trial.cli, "workspace"), mock.patch.object(trial, "Checkout"), \
                mock.patch.object(trial.sandbox, "run_test", side_effect=codes.values()):
            self.assertEqual(trial.fixed_by(None, findings, {}), findings[:1])


if __name__ == "__main__":
    unittest.main()
