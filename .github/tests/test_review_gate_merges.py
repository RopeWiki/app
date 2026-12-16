import importlib.util
import io
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from contextlib import redirect_stdout
from unittest.mock import patch


SPEC = importlib.util.spec_from_file_location(
    "review_gate_merges", Path(__file__).parents[1] / "scripts" / "review_gate_merges.py")
merges = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(merges)


class MergeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.verifier = merges.MergeVerifier(self.temp.name)
        self.verifier.git("init", "--bare", "--template=")
        self.verifier.env.update(
            GIT_AUTHOR_NAME="Author", GIT_AUTHOR_EMAIL="author@example.com",
            GIT_COMMITTER_NAME="Committer", GIT_COMMITTER_EMAIL="committer@example.com")

    def git_input(self, *args, data=b""):
        result = subprocess.run(["git", "-C", self.temp.name, *args],
                                env=self.verifier.env, input=data,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=True)
        return result.stdout.strip().decode()

    def commit(self, files, parents=()):
        entries = []
        for name, content in sorted(files.items()):
            mode, content = content if isinstance(content, tuple) else ("100644", content)
            blob = self.git_input("hash-object", "-w", "--stdin", data=content)
            entries.append(f"{mode} blob {blob}\t{name}".encode() + b"\0")
        tree = self.git_input("mktree", "-z", data=b"".join(entries))
        return self.git_input("commit-tree", tree,
                              *[arg for parent in parents for arg in ("-p", parent)],
                              data=b"Fixture\n")

    def history(self, base, left, right, resolved):
        root = self.commit(base)
        before = self.commit(left, [root])
        master = self.commit(right, [root])
        head = self.commit(resolved, [before, master])
        return before, head, master

    def test_clean_merge_and_extra_edit(self):
        before, head, master = self.history(
            {"a": b"A\n", "b": b"A\n"},
            {"a": b"A\nB\n", "b": b"A\n"},
            {"a": b"A\n", "b": b"A\nC\n"},
            {"a": b"A\nB\n", "b": b"A\nC\n"})
        self.assertTrue(self.verifier.verify(before, head, master))
        edited = self.commit({"a": b"A\nB\n", "b": b"A\nC\nextra\n"}, [before, master])
        self.assertFalse(self.verifier.verify(before, edited, master))

    def test_additive_conflict_accepts_both_orders(self):
        for resolved in (b"A\nB\nC\n", b"A\nC\nB\n"):
            with self.subTest(resolved=resolved):
                history = self.history({"a": b"A\n"}, {"a": b"A\nB\n"},
                                       {"a": b"A\nC\n"}, {"a": resolved})
                self.assertTrue(self.verifier.verify(*history))

    def test_each_conflict_can_choose_its_own_order(self):
        history = self.history(
            {"a": b"A\n", "b": b"D\n"},
            {"a": b"A\nB\n", "b": b"D\nE\n"},
            {"a": b"A\nC\n", "b": b"D\nF\n"},
            {"a": b"A\nC\nB\n", "b": b"D\nE\nF\n"})
        self.assertTrue(self.verifier.verify(*history))

    def test_multiple_hunks_and_nonconflicting_replacement(self):
        middle = b"".join(f"context {i}\n".encode() for i in range(20))
        base = b"start\n" + middle + b"end\n"
        left = b"start\nB\n" + middle + b"end\nD\n"
        right = b"start\nC\n" + middle.replace(b"context 10\n", b"updated context 10\n") + b"end\nE\n"
        resolved = b"start\nB\nC\n" + middle.replace(b"context 10\n", b"updated context 10\n") + b"end\nE\nD\n"
        self.assertTrue(self.verifier.verify(*self.history(
            {"a": base}, {"a": left}, {"a": right}, {"a": resolved})))

    def test_common_added_context_is_not_duplicated(self):
        base, left, right = b"A\n", b"A\nshared\nB\nend\n", b"A\nshared\nC\nend\n"
        for resolved in (b"A\nshared\nB\nC\nend\n", b"A\nshared\nC\nB\nend\n"):
            self.assertTrue(self.verifier.verify(*self.history(
                {"a": base}, {"a": left}, {"a": right}, {"a": resolved})))

    def test_missing_modified_reordered_or_extra_additions_are_rejected(self):
        for resolved in (b"A\nB\n", b"A\nC\n", b"A\nC\nB\nextra\n",
                         b"A\nB changed\nC\n", b"A\nB2\nB1\nC\n",
                         b"A\nA\nB1\nB2\nC\n"):
            with self.subTest(resolved=resolved):
                history = self.history({"a": b"A\n"}, {"a": b"A\nB1\nB2\n"},
                                       {"a": b"A\nC\n"}, {"a": resolved})
                self.assertFalse(self.verifier.verify(*history))

    def test_nonconflicting_edits_in_a_conflicted_file_are_rejected(self):
        history = self.history({"a": b"A\n"}, {"a": b"A\nB\n"},
                               {"a": b"A\nC\n"}, {"a": b"edited A\nB\nC\n"})
        self.assertFalse(self.verifier.verify(*history))

    def test_replacement_or_deletion_conflicts_are_rejected(self):
        for left, right, resolved in (
                (b"B\n", b"C\n", b"B\nC\n"),
                (b"", b"A\nC\n", b"A\nC\n"),
                (b"A changed\n", b"A\nC\n", b"A changed\nC\n")):
            with self.subTest(left=left, right=right):
                self.assertFalse(self.verifier.verify(*self.history(
                    {"a": b"A\n"}, {"a": left}, {"a": right}, {"a": resolved})))

    def test_add_add_conflict_is_an_addition_to_an_empty_ancestor(self):
        self.assertTrue(self.verifier.verify(*self.history(
            {"unchanged": b"X\n"}, {"unchanged": b"X\n", "a": b"B\n"},
            {"unchanged": b"X\n", "a": b"C\n"},
            {"unchanged": b"X\n", "a": b"C\nB\n"})))

    def test_binary_symlink_and_mode_conflicts_are_rejected(self):
        for left, right, resolved in (
                (b"A\0B", b"A\0C", b"A\0B\0C"),
                (("120000", b"B"), ("120000", b"C"), ("120000", b"BC")),
                (("100755", b"A\nB\n"), b"A\nC\n", ("100755", b"A\nB\nC\n"))):
            with self.subTest(left=left):
                self.assertFalse(self.verifier.verify(*self.history(
                    {"a": b"A\n"}, {"a": left}, {"a": right}, {"a": resolved})))

    def test_extra_files_and_permissions_cannot_hide_in_a_merge(self):
        for resolved in ({"a": b"A\nB\nC\n", "extra": b"unreviewed"},
                         {"a": ("100755", b"A\nB\nC\n")}):
            self.assertFalse(self.verifier.verify(*self.history(
                {"a": b"A\n"}, {"a": b"A\nB\n"}, {"a": b"A\nC\n"}, resolved)))

    def test_preexisting_conflict_markers_are_rejected(self):
        prefix = b"<<<<<<< example\n"
        self.assertFalse(self.verifier.verify(*self.history(
            {"a": prefix + b"A\n"}, {"a": prefix + b"A\nB\n"},
            {"a": prefix + b"A\nC\n"}, {"a": prefix + b"A\nB\nC\n"})))

    def test_unrelated_second_parent_or_additional_substantive_commit_resets(self):
        before, head, master = self.history(
            {"a": b"A\n"}, {"a": b"A\nB\n"}, {"a": b"A\nC\n"}, {"a": b"A\nB\nC\n"})
        self.assertFalse(self.verifier.verify(before, head, before))
        extra = self.commit({"a": b"A\nB\n", "extra": b"new work"}, [before])
        disguised = self.commit({"a": b"A\nB\nC\n", "extra": b"new work"}, [extra, master])
        self.assertFalse(self.verifier.verify(before, disguised, master))
        ordinary = self.commit({"a": b"A\nB\nC\n"}, [before])
        self.assertFalse(self.verifier.verify(before, ordinary, master))
        octopus = self.commit({"a": b"A\nB\nC\n"}, [before, master, extra])
        self.assertFalse(self.verifier.verify(before, octopus, master))

    def test_substantive_work_before_sync_starts_a_new_baseline(self):
        before, head, master = self.history(
            {"a": b"A\n"}, {"a": b"A\nB\n"}, {"a": b"A\nC\n"}, {"a": b"A\nB\nC\n"})
        self.assertTrue(self.verifier.verify(before, head, master))
        # The same tree may not inherit a baseline for a different earlier head.
        root = self.verifier.git("rev-parse", before + "^").stdout.decode().strip()
        self.assertFalse(self.verifier.verify(root, head, master))

    def test_hostile_environment_cannot_supply_credentials_or_merge_drivers(self):
        marker = Path(self.temp.name) / "executed"
        with patch.dict(os.environ, {"GH_TOKEN": "do-not-inherit", "GIT_CONFIG_COUNT": "1",
                                    "GIT_CONFIG_KEY_0": "merge.evil.driver",
                                    "GIT_CONFIG_VALUE_0": f"touch {marker}"}):
            isolated = merges.MergeVerifier(self.temp.name)
        self.assertNotIn("GH_TOKEN", isolated.env)
        self.assertNotIn("GIT_CONFIG_COUNT", isolated.env)
        files = {".gitattributes": b"a merge=evil\n", "a": b"A\n"}
        history = self.history(files, {**files, "a": b"A\nB\n"},
                               {**files, "a": b"A\nC\n"}, {**files, "a": b"A\nB\nC\n"})
        self.assertTrue(isolated.verify(*history))
        self.assertFalse(marker.exists())

    def test_fetches_only_fixed_upstream_refs_and_checks_the_head_snapshot(self):
        before, head, master = self.history(
            {"a": b"A\n"}, {"a": b"A\nB\n"}, {"a": b"A\nC\n"}, {"a": b"A\nB\nC\n"})
        self.verifier.git("update-ref", "refs/heads/master", master)
        self.verifier.git("update-ref", "refs/pull/1/head", head)
        original_git = merges.MergeVerifier.git
        fixture = self.temp.name
        test = self

        def local_fetch(verifier, *args, **kwargs):
            if args[0] == "fetch":
                test.assertEqual(args[3], "https://github.com/RopeWiki/app.git")
                test.assertEqual(args[4:], ("+refs/heads/master:refs/heads/master",
                                           "+refs/pull/1/head:refs/heads/pr"))
                args = (*args[:3], fixture, *args[4:])
            return original_git(verifier, *args, **kwargs)

        pr = {"number": 1, "head": {"sha": head}, "base": {"sha": master}}
        with patch.object(merges.MergeVerifier, "git", new=local_fetch):
            self.assertTrue(merges.is_master_sync(pr, before))
            pr["head"]["sha"] = before
            self.assertFalse(merges.is_master_sync(pr, before))

    def test_invalid_revisions_and_fetch_failure_do_not_exempt(self):
        self.assertFalse(self.verifier.verify("--help", "a" * 40, "b" * 40))
        pr = {"number": 1, "head": {"sha": "a" * 40}, "base": {"sha": "b" * 40}}
        with patch.object(merges.MergeVerifier, "git", side_effect=RuntimeError("offline")):
            with redirect_stdout(io.StringIO()):
                self.assertFalse(merges.is_master_sync(pr, "c" * 40))


if __name__ == "__main__":
    unittest.main()
