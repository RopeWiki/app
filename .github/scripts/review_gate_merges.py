"""Recognize mechanical master updates without checking out or running PR code."""

import os
import re
import subprocess
import tempfile


SHA = re.compile(r"[0-9a-f]{40}")
MARKER = re.compile(br"^(?:<{7,}|\|{7,}|={7,}|>{7,})(?: |\r?$)", re.MULTILINE)
MAX_TEXT = 1024 * 1024


def insertions(base, side):
    """Extract only insertions, preserving every base line byte for byte.

    Repeated lines can make the alignment ambiguous. The earliest match is a
    deterministic, conservative choice; false negatives simply restart the wait.
    """
    result = []
    cursor = 0
    for line in base:
        try:
            found = side.index(line, cursor)
        except ValueError:
            return None
        result.append(side[cursor:found])
        cursor = found + 1
    result.append(side[cursor:])
    return result


def both_orders(left, right):
    # Preserve common added context once, as well as the common ancestor.
    prefix = 0
    while prefix < min(len(left), len(right)) and left[prefix] == right[prefix]:
        prefix += 1
    end = 0
    while (end < min(len(left), len(right)) - prefix and
           left[len(left) - end - 1] == right[len(right) - end - 1]):
        end += 1
    common_start = b"".join(left[:prefix])
    common_end = b"".join(left[len(left) - end:]) if end else b""
    left_middle = b"".join(left[prefix:len(left) - end])
    right_middle = b"".join(right[prefix:len(right) - end])
    return (common_start + left_middle + right_middle + common_end,
            common_start + right_middle + left_middle + common_end)


def match_additions(base, left, right, actual, cursor):
    left_additions, right_additions = insertions(base, left), insertions(base, right)
    if left_additions is None or right_additions is None:
        return None
    for index in range(len(base) + 1):
        choices = both_orders(left_additions[index], right_additions[index])
        if not any(actual.startswith(choice, cursor) for choice in choices):
            return None
        cursor += len(choices[0])  # Either ordering has the same length.
        if index < len(base):
            if not actual.startswith(base[index], cursor):
                return None
            cursor += len(base[index])
    return cursor


def additive_resolution(marked, actual):
    """Match diff3 conflict blocks; require all other bytes to be unchanged."""
    lines = marked.splitlines(keepends=True)
    index = cursor = conflicts = 0
    while index < len(lines):
        line = lines[index]
        if not line.startswith(b"<<<<<<< "):
            if MARKER.match(line) or not actual.startswith(line, cursor):
                return False
            cursor += len(line)
            index += 1
            continue
        index += 1
        sections = []
        for terminator in (b"||||||| ", b"=======\n", b">>>>>>> "):
            section = []
            while index < len(lines):
                line = lines[index]
                if (line.startswith(terminator) if terminator != b"=======\n"
                        else line in (b"=======\n", b"=======\r\n")):
                    break
                if MARKER.match(line):
                    return False
                section.append(line)
                index += 1
            if index == len(lines):
                return False
            sections.append(section)
            index += 1
        left, base, right = sections
        cursor = match_additions(base, left, right, actual, cursor)
        if cursor is None:
            return False
        conflicts += 1
    return conflicts > 0 and cursor == len(actual)


class MergeVerifier:
    """Use an empty bare repo, a fixed public origin, and no credentials/hooks."""

    def __init__(self, directory):
        self.directory = str(directory)
        # Do not inherit GH_TOKEN, Git config injection, credential helpers,
        # filters, external merge drivers, or the caller's object store.
        self.env = {
            "PATH": os.environ.get("PATH", os.defpath),
            "HOME": self.directory,
            "LC_ALL": "C",
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_ATTR_NOSYSTEM": "1",
            "GIT_TERMINAL_PROMPT": "0",
        }

    def git(self, *args, check=True):
        result = subprocess.run(
            ["git", "-c", "core.hooksPath=" + os.devnull,
             "-c", "core.attributesFile=" + os.devnull,
             "-c", "merge.conflictStyle=diff3",
             "-C", self.directory, *args],
            env=self.env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=45)
        if check and result.returncode:
            # Avoid printing attacker-controlled paths or Git output as Actions
            # workflow commands. The caller reports a fixed diagnostic.
            raise RuntimeError("Git object inspection failed")
        return result

    def tree(self, revision):
        entries = {}
        for entry in self.git("ls-tree", "-r", "-z", revision).stdout.split(b"\0"):
            if entry:
                metadata, path = entry.split(b"\t", 1)
                mode, kind, sha = metadata.split()
                entries[path] = (mode, kind, sha)
        return entries

    def blob(self, sha):
        size = int(self.git("cat-file", "-s", sha.decode()).stdout)
        if size > MAX_TEXT:
            raise ValueError("Conflict file is too large")
        return self.git("cat-file", "blob", sha.decode()).stdout

    def verify(self, before, head, master):
        if not all(isinstance(sha, str) and SHA.fullmatch(sha)
                   for sha in (before, head, master)):
            return False
        parents = self.git("rev-list", "--parents", "-n", "1", head).stdout.decode().split()
        if len(parents) != 3 or parents[1] != before:
            return False
        incoming = parents[2]
        if self.git("merge-base", "--is-ancestor", incoming, master, check=False).returncode:
            return False
        merged = self.git("merge-tree", "--write-tree", "-z", before, incoming, check=False)
        if merged.returncode not in (0, 1):
            raise RuntimeError("Git merge inspection failed")
        sections = merged.stdout.split(b"\0")
        expected_tree = sections[0].decode().strip()
        actual_tree = self.git("rev-parse", head + "^{tree}").stdout.decode().strip()
        if merged.returncode == 0:
            return expected_tree == actual_tree

        conflicts = {}
        for entry in sections[1:]:
            if not entry:
                break
            metadata, path = entry.split(b"\t", 1)
            mode, sha, stage = metadata.split()
            conflicts.setdefault(path, {})[int(stage)] = (mode, b"blob", sha)
        if not conflicts:
            return False
        ancestors = self.git("merge-base", "--all", before, incoming).stdout.decode().split()
        if len(ancestors) != 1:
            return False  # Do not interpret conflicts against virtual ancestors.
        base, left, right = (self.tree(rev) for rev in (ancestors[0], before, incoming))
        expected, actual = self.tree(expected_tree), self.tree(head)
        if expected.keys() != actual.keys():
            return False
        for path, entry in expected.items():
            if path not in conflicts:
                if actual[path] != entry:
                    return False
                continue
            stages = conflicts[path]
            if set(stages) not in ({1, 2, 3}, {2, 3}):
                return False
            # This excludes rename/delete, symlink, submodule, and mode conflicts.
            if any(stages.get(stage) != tree.get(path)
                   for stage, tree in ((1, base), (2, left), (3, right))):
                return False
            modes = {value[0] for value in stages.values()}
            if len(modes) != 1 or not modes <= {b"100644", b"100755"}:
                return False
            if actual[path][:2] != entry[:2] or entry[0] not in modes:
                return False
            sources = [self.blob(value[2]) for value in stages.values()]
            if any(b"\0" in source or MARKER.search(source) for source in sources):
                return False  # Literal marker lines cannot be safely interpreted.
            marked, resolved = self.blob(entry[2]), self.blob(actual[path][2])
            if not additive_resolution(marked, resolved):
                return False
        return conflicts.keys() <= expected.keys()


def is_master_sync(pr, before):
    """Uncertain, unavailable, or unsupported merges are ordinary resetting pushes."""
    try:
        number, head, master = pr["number"], pr["head"]["sha"], pr["base"]["sha"]
        if (not isinstance(number, int) or number <= 0 or
                not all(isinstance(sha, str) and SHA.fullmatch(sha)
                        for sha in (before, head, master))):
            return False
        with tempfile.TemporaryDirectory(prefix="review-gate-merge-") as directory:
            verifier = MergeVerifier(directory)
            verifier.git("init", "--bare", "--template=")
            verifier.git("fetch", "--no-tags", "--no-recurse-submodules",
                         "https://github.com/RopeWiki/app.git",
                         "+refs/heads/master:refs/heads/master",
                         f"+refs/pull/{number}/head:refs/heads/pr")
            # Never substitute a newer PR head for the snapshot being evaluated.
            fetched = verifier.git("rev-parse", "refs/heads/pr").stdout.decode().strip()
            if fetched != head:
                return False
            if verifier.git("merge-base", "--is-ancestor", master, "refs/heads/master",
                            check=False).returncode:
                return False
            return verifier.verify(before, head, master)
    except (KeyError, ValueError, OSError, RuntimeError, subprocess.SubprocessError):
        print(f"PR #{pr.get('number', '?')}: merge could not be verified; restarting quiet period")
        return False
