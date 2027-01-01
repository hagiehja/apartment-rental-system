import base64
import hashlib
import http.client
import io
import json
import tracemalloc
import unittest
from unittest.mock import Mock

from prism.database import Conflict
from prism.diffing import MAX_BYTES
from prism.github import GitHubClient, GitHubError, repository


SHA = "a" * 40
BASE = "b" * 40
DATE = "2026-12-27T01:12:22Z"
REPO = "team/app"
META = {"full_name": REPO, "id": 1234, "private": False, "language": "Java", "default_branch": "main"}
PR = {"title": "修订说明", "number": 3, "state": "open", "updated_at": DATE,
      "user": {"login": "reviewer"}, "head": {"sha": SHA},
      "base": {"sha": BASE, "repo": META}, "changed_files": 1, "additions": 1, "deletions": 1}
COMMIT = {"sha": SHA, "author": None, "commit": {"message": "更新 docs\n\n不可见正文",
          "committer": {"date": DATE}, "author": {"name": "Jane", "date": DATE}}}
DIFF = b"diff --git a/x.py b/x.py\n--- a/x.py\n+++ b/x.py\n@@ -1 +1 @@\n-a\n+b\n"


def response(body, status=200, headers=None):
    data = body if isinstance(body, bytes) else json.dumps(body).encode("utf-8")
    resp = Mock(status=status, read=io.BytesIO(data).read)
    resp.getheader.side_effect = (headers or {}).get
    return resp


class GitHubClientTests(unittest.TestCase):
    def test_python_context_uses_the_pinned_commit_and_encoded_original_path(self):
        path = "src/任务 #1.py"
        raw = "def load():\r\n    return 3\r\n".encode("utf-8")
        blob = hashlib.sha1(b"blob %d\0" % len(raw) + raw).hexdigest()
        item = dict(type="file", path=path, size=len(raw), sha=blob, encoding="base64",
                    content=base64.encodebytes(raw).decode(), download_url="https://unused.test/ignore")
        client = self.mock(response(item))
        self.assertEqual(client.python_file(REPO, SHA, path), raw.decode())
        self.assertEqual(self.connection.request.call_args[0][:2],
                         ("GET", "/repos/team/app/contents/src/%E4%BB%BB%E5%8A%A1%20%231.py?ref=" + SHA))
        self.factory.assert_called_once_with("api.github.com", timeout=12)
        for change in (dict(sha="f" * 40), dict(size=len(raw) + 1), dict(path="other.py"),
                       dict(content="!!"), dict(type="symlink"), dict(encoding="none"),
                       dict(size=262145), dict(submodule_git_url="https://unused.test")):
            with self.subTest(change=change), self.assertRaises(GitHubError):
                self.mock(response(dict(item, **change))).python_file(REPO, SHA, path)

    def test_invalid_context_paths_and_unpinned_references_never_request_content(self):
        for sha, path in [(SHA, "../a.py"), (SHA, "foo.env"), (SHA, ".env.test.py"), ("main", "a.py")]:
            client = self.mock()
            with self.subTest(path=path), self.assertRaises((ValueError, GitHubError)):
                client.python_file(REPO, sha, path)
            self.factory.assert_not_called()

    def mock(self, *replies):
        self.factory = Mock()
        self.connection = self.factory.return_value
        self.connection.getresponse.side_effect = replies
        return GitHubClient(connection_factory=self.factory)

    def test_repository_normalizes_only_an_exact_public_github_location(self):
        for value in [REPO, "team/app.git", " https://github.com/team/app/ ", "https://github.com/team/app.git"]:
            self.assertEqual(repository(value), REPO)
        for value in ["", "\x00", {}, 42, None, "x/y/z", "team/..", "-user/app", "team/.", "x/.git",
                      "https://github.com./team/app", "https://github.com@evil.example/team/app",
                      "https://github.com/evil/app?x=1", "x/a#b", "team/%2e%2e",
                      "http://github.com/team/app", "https://github.com:8443/team/app", "team/pa\\th",
                      "https://github.com/team/app/pull/1", "team/a\nb", "a/" + "q" * 100]:
            with self.subTest(value=value), self.assertRaises(ValueError):
                repository(value)

    def test_compact_public_snapshot_uses_fixed_host_read_only_and_no_secrets(self):
        client = self.mock(response(META), response([PR]), response([COMMIT]))
        info = client.snapshot("Team/App")
        self.assertEqual(info["repo"], REPO)
        self.assertEqual(info["repo_id"], "1234")
        self.assertEqual(info["language"], "Java")
        self.assertEqual(info["branch"], "main")
        self.assertEqual(info["pulls"][0]["id"], "3")
        self.assertEqual(info["pulls"][0]["base_sha"], BASE)
        self.assertEqual(info["commits"][0]["title"], "更新 docs")
        self.assertEqual(info["commits"][0]["id"], SHA)
        self.assertNotIn("不可见正文", json.dumps(info, ensure_ascii=False))
        for args, kwargs in self.factory.call_args_list:
            self.assertEqual(args[0], "api.github.com")
            self.assertTrue(0 < kwargs["timeout"] <= 20)
        calls = self.connection.request.call_args_list
        self.assertEqual(len(calls), 3)
        self.assertIn("/pulls?", calls[1].args[1])
        self.assertIn("state=open", calls[1].args[1])
        self.assertIn("/commits?", calls[2].args[1])
        for args, kw in calls:
            self.assertEqual(args[0], "GET")
            self.assertTrue(args[1].lower().startswith("/repos/" + REPO))
            self.assertNotIn("authorization", str(kw).lower())

    def test_empty_repository_and_null_language(self):
        client = self.mock(response(dict(META, language=None)), response([]), response({}, 409))
        info = client.snapshot(REPO)
        self.assertFalse(info["commits"])
        self.assertFalse(info["pulls"])

    def test_branch_switch_pins_listing_to_verified_head(self):
        named = "feature/订单&fix"
        rows = [dict(name="main", commit={"sha": BASE}), dict(name=named, commit={"sha": SHA})]
        meta = dict(META, has_pull_requests=False)
        client = self.mock(response(rows), response(meta), response(rows), response([COMMIT]))
        self.assertEqual(client.branches(REPO), {"main": BASE, named: SHA})
        info = client.snapshot(REPO, branch=named)
        self.assertEqual(info["branch"], "main")
        self.assertEqual(info["commit_branch"], named)
        self.assertEqual(info["commits"][0]["sha"], SHA)
        paths = [x.args[1] for x in self.connection.request.call_args_list]
        self.assertEqual(paths[0], "/repos/team/app/branches?per_page=100")
        self.assertIn("sha=" + SHA, paths[-1])
        self.assertNotIn("feature", str(paths))
        for commits in ([], [dict(COMMIT, sha=BASE)]):
            with self.assertRaises(Conflict):
                self.mock(response(meta), response(rows), response(commits)).snapshot(REPO, branch=named)
        with self.assertRaises(Conflict):
            self.mock(response(meta), response(rows)).snapshot(REPO, branch="missing")

    def test_branch_responses_are_bounded_unique_and_not_urls(self):
        row = dict(name="topic/name", commit={"sha": SHA})
        for data in ({}, [row, row], [dict(row, name="")], [dict(row, name="a\nb")],
                     [dict(row, commit={"sha": "fake"})], [None], [row] * 101):
            with self.subTest(data=str(data)[:45]), self.assertRaises(GitHubError):
                self.mock(response(data)).branches(REPO)
        self.assertEqual(self.mock(response([])).branches(REPO), {})

    def test_pull_requests_disabled_is_distinct_from_an_empty_open_list(self):
        client = self.mock(response(dict(META, has_pull_requests=False)), response([COMMIT]))
        info = client.snapshot(REPO)
        self.assertFalse(info["pulls_enabled"])
        self.assertEqual(info["pulls"], [])
        self.assertEqual(info["commits"][0]["id"], SHA)
        self.assertFalse(any("/pulls" in call.args[1] for call in self.connection.request.call_args_list))
        client = self.mock(response(META), response([]), response([COMMIT]))
        self.assertTrue(client.snapshot(REPO)["pulls_enabled"])
        with self.assertRaises(GitHubError):
            self.mock(response(META), response({}, 404)).snapshot(REPO)

    def test_invalid_and_inaccessible_metadata_never_bound(self):
        for actual in [dict(META, private=True), dict(META, full_name="other/app"), {}, None, 15, b"<!doctype html>"]:
            with self.subTest(actual=actual), self.assertRaises(GitHubError):
                self.mock(response(actual)).snapshot(REPO)
        for item in [dict(PR, number=-1), dict(PR, head={"sha": "trunk"}), [], None]:
            with self.subTest(item=item), self.assertRaises(GitHubError):
                self.mock(response(META), response([item])).snapshot(REPO)
        with self.assertRaises(GitHubError):
            self.mock(response(META), response([]), response([dict(COMMIT, sha="../../p")])).snapshot(REPO)

    def test_network_errors_do_not_expose_api_bodies_or_follow_redirects(self):
        for status in [301, 302, 403, 404, 429, 503]:
            client = self.mock(response({"message": "secret-marker"}, status, {"Location": "https://other.test"}))
            with self.subTest(status=status), self.assertRaises(GitHubError) as exc:
                client.snapshot(REPO)
            self.assertNotIn("secret-marker", str(exc.exception))
            self.assertEqual(self.connection.request.call_count, 1)
            self.assertTrue(self.connection.close.called)
        for failure in [TimeoutError("secret-marker"), OSError("secret-marker"), http.client.HTTPException()]:
            with self.assertRaises(GitHubError) as exc:
                self.mock(failure).snapshot(REPO)
            self.assertNotIn("secret-marker", str(exc.exception))

    def test_pull_must_still_match_both_ends_and_file_count(self):
        item = {"id": "3", "sha": SHA, "base_sha": BASE}
        client = self.mock(response(PR), response(DIFF), response(PR))
        self.assertEqual(client.diff(REPO, "pull", item).text, DIFF.decode())
        self.assertEqual(self.connection.request.call_args_list[1].kwargs["headers"]["Accept"],
                         "application/vnd.github.diff")
        for change in [dict(head={"sha": "c" * 40}), dict(base={"sha": "c" * 40}),
                       dict(state="closed"), dict(number=4)]:
            with self.subTest(change=change), self.assertRaises(Conflict):
                self.mock(response(PR), response(DIFF), response(dict(PR, **change))).diff(REPO, "pull", item)
        with self.assertRaises(Conflict):
            self.mock(response(dict(PR, head={"sha": "d" * 40}))).diff(REPO, "pull", item)
        truncated = dict(PR, changed_files=2)
        with self.assertRaises(ValueError):
            self.mock(response(truncated), response(DIFF), response(truncated)).diff(REPO, "pull", item)

    def test_pull_rejects_a_missing_complete_hunk_even_when_file_count_matches(self):
        item = dict(id="3", sha=SHA, base_sha=BASE)
        for field, tail in (("additions", b"@@ -10,0 +11 @@\n+check()\n"),
                            ("deletions", b"@@ -10 +9,0 @@\n-check()\n")):
            meta = dict(PR, **{field: 2})
            full = DIFF + tail
            client = self.mock(response(meta), response(full), response(meta))
            self.assertEqual(client.diff(REPO, "pull", item).text, full.decode())
            with self.subTest(field=field), self.assertRaisesRegex(ValueError, "行数"):
                self.mock(response(meta), response(DIFF), response(meta)).diff(REPO, "pull", item)

    def test_pull_totals_apply_to_the_download_before_file_selection(self):
        item = dict(id="3", sha=SHA, base_sha=BASE)
        other = DIFF.replace(b"x.py", b"other.py").replace(b"+b\n", b"+\xff\n")
        meta = dict(PR, changed_files=2, additions=2, deletions=2)
        client = self.mock(response(meta), response(DIFF + other), response(meta))
        selected = client.diff(REPO, "pull", item, ["x.py"])
        self.assertEqual((selected.text, selected.total_files), (DIFF.decode(), 2))
        incomplete = dict(meta, additions=3)
        with self.assertRaisesRegex(ValueError, "行数"):
            self.mock(response(incomplete), response(DIFF + other), response(incomplete)).diff(
                REPO, "pull", item, ["x.py"])

    def test_pull_counts_content_but_not_headers_or_binary_metadata(self):
        item = dict(id="3", sha=SHA, base_sha=BASE)
        text = DIFF.replace(b"-a\n+b\n", b"--- before\n+++ after\n\\ No newline at end of file\n")
        binary = b"diff --git a/image.png b/image.png\nBinary files a/image.png and b/image.png differ\n"
        rename = b"diff --git a/old b/new\nsimilarity index 100%\nrename from old\nrename to new\n"
        meta = dict(PR, changed_files=3)
        raw = text + binary + rename
        client = self.mock(response(meta), response(raw), response(meta))
        self.assertEqual(client.diff(REPO, "pull", item).text, raw.decode())

    def test_pull_manifest_rejects_changing_or_invalid_line_totals(self):
        item = dict(id="3", sha=SHA, base_sha=BASE)
        for first, last in ((PR, dict(PR, deletions=2)), (dict(PR, additions=2), PR)):
            with self.assertRaisesRegex(ValueError, "行数"):
                self.mock(response(first), response(DIFF), response(last)).files(REPO, "pull", item)
        for field in ("additions", "deletions"):
            for value in (None, True, -1, "1"):
                bad = dict(PR, **{field: value})
                with self.subTest(field=field, value=value), self.assertRaises(GitHubError):
                    self.mock(response(bad), response(DIFF), response(bad)).files(REPO, "pull", item)

    def test_replaced_repository_cannot_borrow_pull_identity(self):
        changed = dict(PR, base=dict(PR["base"], repo=dict(META, id=5678)))
        client = self.mock(response(META), response([changed]), response([]))
        with self.assertRaises(Conflict):
            client.snapshot(REPO)
        item = dict(id="3", sha=SHA, base_sha=BASE, repo_id=str(META["id"]))
        with self.assertRaises(Conflict):
            self.mock(response(changed), response(DIFF), response(changed)).diff(REPO, "pull", item)
        with self.assertRaises(Conflict):
            self.mock(response(PR), response(DIFF), response(changed)).files(REPO, "pull", item)

    def test_commit_request_is_pinned_and_bounded(self):
        item = {"id": SHA, "sha": SHA}
        client = self.mock(response(DIFF))
        loaded = client.diff(REPO, "commit", item)
        self.assertEqual(loaded.text, DIFF.decode())
        self.assertFalse(loaded.converted)
        self.assertEqual(self.connection.request.call_args.args[1], "/repos/team/app/commits/" + SHA)
        for invalid in [b"x" * (MAX_BYTES + 1), b"", b"\xff", b"<html>"]:
            with self.assertRaises(ValueError):
                self.mock(response(invalid)).diff(REPO, "commit", item)
        with self.assertRaises(GitHubError):
            self.mock(response(DIFF, headers={"Content-Length": str(len(DIFF)+20)})).diff(REPO, "commit", item)
        for kind, value in [("compare", "1"), ("pull", "../head"), ("commit", "main")]:
            client = self.mock()
            with self.assertRaises(ValueError):
                client.diff(REPO, kind, {"id": value, "sha": value})
            self.assertFalse(self.connection.request.called)

    def test_allow_reversible_chinese_text_file_conversions_only(self):
        item = {"id": SHA, "sha": SHA}
        txt = DIFF.replace(b"x.py", b"note.txt").replace(b"+b\n", b"+" + "中文说明".encode("gb18030") + b"\n")
        loaded = self.mock(response(DIFF + txt)).diff(REPO, "commit", item)
        self.assertIn("+中文说明", loaded.text)
        self.assertTrue(loaded.text.startswith(DIFF.decode()))
        self.assertEqual(loaded.converted, ("note.txt",))
        for raw in [txt.replace(b"note.txt", b"main.py"), txt.replace(b"note.txt", b"main.java"),
                    txt.replace(b"note.txt", b"\xc4\xe3.txt"), txt.replace(b"note.txt", b"main.xml")]:
            with self.assertRaises(ValueError):
                self.mock(response(raw)).diff(REPO, "commit", item)

    def test_legacy_file_decodes_each_side_consistently_and_preserves_utf8_paths(self):
        item = {"id": SHA, "sha": SHA}
        header = ("diff --git a/说明.txt b/说明.txt\n--- a/说明.txt\n+++ b/说明.txt\n"
                  "@@ -1 +1,2 @@\n-保留原文\n").encode("utf-8")
        # The GB18030 bytes of 目录 also decode as syntactically valid but wrong UTF-8.
        added = "+中文说明\n+目录\n".encode("gb18030")
        loaded = self.mock(response(header + added + DIFF)).diff(REPO, "commit", item)
        self.assertEqual(loaded.text, header.decode() + "+中文说明\n+目录\n" + DIFF.decode())
        self.assertEqual(loaded.converted, ("说明.txt",))

    def test_large_commit_listing_and_selection_do_not_decode_excluded_code(self):
        item = {"id": SHA, "sha": SHA}
        bad = DIFF.replace(b"x.py", b"old.bin").replace(b"+b\n", b"+\xff\n")
        large = DIFF.replace(b"x.py", b"big.md").replace(b"+b\n", b"+" + b"a" * MAX_BYTES + b"\n")
        binary = b"diff --git a/media.png b/media.png\nindex 1111111..2222222 100644\nBinary files a/media.png and b/media.png differ\n"
        raw = large + DIFF + bad + binary
        client = self.mock(response(raw), response(raw), response(raw))
        files = client.files(REPO, "commit", item)
        self.assertEqual([r["path"] for r in files], ["big.md", "x.py", "old.bin", "media.png"])
        self.assertEqual(files[1], dict(path="x.py", bytes=len(DIFF), hunks=1, binary=False))
        self.assertTrue(files[3]["binary"])
        partial = client.diff(REPO, "commit", item, ["x.py"])
        self.assertEqual(partial.text, DIFF.decode())
        self.assertEqual(partial.total_files, 4)
        with self.assertRaisesRegex(ValueError, "选择文件"):
            client.diff(REPO, "commit", item)

    def test_file_selection_is_exact_and_cannot_expand_bounds(self):
        item = {"id": SHA, "sha": SHA}
        for selection in [[], [1], [""], ["x.py", "x.py"], ["elsewhere.py"],
                          ["../x.py"], ["*.py"], [str(i) for i in range(129)]]:
            with self.subTest(selection=selection), self.assertRaises(ValueError):
                self.mock(response(DIFF)).diff(REPO, "commit", item, selection)
        for bad in [DIFF + DIFF, b"<html>not found</html>", DIFF.replace(b"x.py", b"../test.py")]:
            with self.assertRaises(ValueError):
                self.mock(response(bad)).files(REPO, "commit", item)
        with self.assertRaises(ValueError):
            self.mock(response(b"", headers={"Content-Length": str(20 * MAX_BYTES)})).files(REPO, "commit", item)

    def test_large_pr_selection_is_pinned_like_a_full_review(self):
        item = {"id": "3", "sha": SHA, "base_sha": BASE}
        big = dict(PR, changed_files=129, additions=129, deletions=129)
        content = b"".join(DIFF.replace(b"x.py", ("part%d.py" % i).encode()) for i in range(129))
        client = self.mock(response(big), response(content), response(big))
        loaded = client.diff(REPO, "pull", item, ["part3.py"])
        self.assertEqual(loaded.total_files, 129)
        self.assertEqual(loaded.text, DIFF.decode().replace("x.py", "part3.py"))
        client = self.mock(response(big), response(content), response(dict(big, state="closed")))
        with self.assertRaises(Conflict):
            client.files(REPO, "pull", item)
        client = self.mock(response(big), response(DIFF), response(big))
        with self.assertRaises(ValueError):
            client.diff(REPO, "pull", item, ["x.py"])

    def test_large_pr_does_not_copy_excluded_or_oversized_bodies(self):
        if tracemalloc.is_tracing():
            self.skipTest("保留调用方的内存跟踪状态")
        item = dict(id="3", sha=SHA, base_sha=BASE)
        meta = dict(PR, changed_files=2, additions=2, deletions=2)
        large = DIFF.replace(b"x.py", b"big.txt").replace(b"+b\n", b"+" + b"x" * (4 * MAX_BYTES) + b"\n")
        raw = large + DIFF
        client = GitHubClient()
        # Measure only the allocations after the response has already been read.
        client._get = Mock(side_effect=[meta, raw, meta] * 3)
        tracemalloc.start()
        try:
            manifest = client.files(REPO, "pull", item)
            selected = client.diff(REPO, "pull", item, ["x.py"])
            with self.assertRaisesRegex(ValueError, "1 MiB"):
                client.diff(REPO, "pull", item, ["big.txt", "x.py"])
            _, peak = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()
        self.assertEqual(manifest[0]["bytes"], len(large))
        self.assertEqual(selected.text, DIFF.decode())
        self.assertLess(peak, MAX_BYTES)

    def test_selection_preserves_git_order_and_embedded_header_text(self):
        first = DIFF.replace(b"+b\n", b"+diff --git a/fake.py b/fake.py\n")
        ignored = DIFF.replace(b"x.py", b"skip.py").replace(b"+b\n", b"+\xff\n")
        last = DIFF.replace(b"x.py", b"z.py").rstrip(b"\n")
        client = self.mock(response(first + ignored + last))
        loaded = client.diff(REPO, "commit", dict(id=SHA, sha=SHA), ["z.py", "x.py"])
        self.assertEqual(loaded.text, (first + last).decode())
        self.assertEqual(loaded.total_files, 3)

    def test_manifest_accepts_exactly_the_file_limit(self):
        item = dict(id=SHA, sha=SHA)
        raw = b"".join(DIFF.replace(b"x.py", ("%d.py" % n).encode()) for n in range(2000))
        client = self.mock(response(raw), response(raw + DIFF))
        self.assertEqual(len(client.files(REPO, "commit", item)), 2000)
        with self.assertRaisesRegex(ValueError, "2000"):
            client.files(REPO, "commit", item)
