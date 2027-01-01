"""A read-only public repository per tenant. Network calls never hold DB locks."""
import json
from uuid import uuid4

from .database import Conflict, encode, stamp
from .github import CONTEXT_LIMIT, GitHubClient, GitHubError, repository, validate_selection


_STALE = "绑定或同步版本已变化，请刷新 GitHub 页面后重试。"


def _target(kind, item):
    if kind == "commit":
        return "commit/" + item["sha"]
    return "/".join(("pull", item["id"], item["base_sha"], item["sha"]))


def link_run(sql, lock, tenant, revision, source, run_id):
    """Fence against unbind/resync while downloading. Called inside Store.create."""
    row = sql("SELECT revision FROM pr_github WHERE tenant=?" + lock, (tenant,)).fetchone()
    if not row or row["revision"] != revision:
        raise Conflict(_STALE)
    sql("INSERT INTO pr_github_results(tenant,repo_id,target,run_id) VALUES(?,?,?,?) "
        "ON CONFLICT(tenant,repo_id,target) DO UPDATE SET run_id=excluded.run_id",
        (tenant, source["repo_id"], _target(source["kind"], source), run_id))


class GitHubBinding:
    def __init__(self, db, tenant, client=None):
        self.db, self.tenant = db, tenant
        self.client = client if client is not None else GitHubClient()

    def brief(self):
        with self.db.transaction() as sql:
            row = sql("SELECT repo FROM pr_github WHERE tenant=?", (self.tenant,)).fetchone()
            return {"repo": row["repo"]} if row else None

    def current(self):
        with self.db.transaction() as sql:
            row = sql("SELECT body FROM pr_github WHERE tenant=?", (self.tenant,)).fetchone()
            if not row:
                return None
            info = json.loads(row["body"])
            items = {_target(kind, item): item for kind in ("pull", "commit") for item in info[kind + "s"]}
            if items:
                slots = ",".join("?" for _ in items)
                rows = sql("SELECT g.target,g.run_id,r.summary,r.expiry FROM pr_github_results g JOIN pr_runs r "
                           "ON g.run_id=r.id AND r.tenant=g.tenant WHERE g.tenant=? AND g.repo_id=? "
                           "AND r.archived=0 AND g.target IN (" + slots + ")",
                           (self.tenant, info["repo_id"], *items))
                links = {r["target"]: r for r in rows}
                for key, item in items.items():
                    link = links.get(key)
                    item["run_id"] = link["run_id"] if link else None
                    if link:
                        summary = json.loads(link["summary"])
                        if summary["status"] == "running" and link["expiry"] <= self.db.clock():
                            summary["status"] = "paused"
                        fields = ("status", "verdict", "file_count", "total_files", "counts")
                        item["review"] = {k: summary[k] for k in fields if k in summary}
            return info

    def _expect(self, revision):
        cached = self.current()
        if not cached or not revision or cached["revision"] != revision:
            raise Conflict(_STALE)
        return cached

    def _save(self, snapshot, previous=None):
        info = dict(snapshot, revision=uuid4().hex, synced_at=stamp(self.db.clock()))
        with self.db.transaction(write=True) as sql:
            args = (info["repo"], info["revision"], encode(info), self.tenant)
            if previous is None:
                result = sql("INSERT INTO pr_github(repo,revision,body,tenant) VALUES(?,?,?,?) "
                             "ON CONFLICT(tenant) DO NOTHING", args)
            else:
                result = sql("UPDATE pr_github SET repo=?,revision=?,body=? WHERE tenant=? AND revision=?",
                             args + (previous,))
            if result.rowcount != 1:
                raise Conflict(_STALE)
        return self.current()

    def bind(self, repo):
        repo = repository(repo)
        if self.brief():
            raise Conflict("已有绑定的 GitHub 仓库，如需更换请先解绑。")
        return self._save(self.client.snapshot(repo))

    def branches(self, revision):
        cached = self._expect(revision)
        names = self.client.branches(cached["repo"])
        self._expect(revision)
        # Keep the default branch selectable even if it sorts beyond the first page.
        return list(dict.fromkeys([cached["branch"], *names]))

    def sync(self, revision, branch=None):
        cached = self._expect(revision)
        selected = branch if branch is not None else cached.get("commit_branch")
        if branch is not None or (selected and selected != cached["branch"]):
            info = self.client.snapshot(cached["repo"], branch=selected)
        else:
            info = self.client.snapshot(cached["repo"])
        if info["repo_id"] != cached["repo_id"]:
            raise Conflict("该地址对应的 GitHub 仓库已更换，请核对后重新绑定。")
        return self._save(info, revision)

    def unbind(self, revision):
        with self.db.transaction(write=True) as sql:
            if not isinstance(revision, str) or sql(
                    "DELETE FROM pr_github WHERE tenant=? AND revision=?",
                    (self.tenant, revision)).rowcount != 1:
                raise Conflict(_STALE)

    def _selection(self, revision, kind, key):
        cached = self._expect(revision)
        if kind not in ("pull", "commit") or not isinstance(key, str):
            raise ValueError("请选择有效的 PR 或提交。")
        item = next((x for x in cached[kind + "s"] if x["id"] == key), None)
        if item is None:
            raise ValueError("选择的变更不在本次同步列表中。")
        return cached, dict(item, repo_id=cached["repo_id"])

    def files(self, revision, kind, key):
        cached, item = self._selection(revision, kind, key)
        files = self.client.files(cached["repo"], kind, item)
        self._expect(revision)
        return files

    def python_sources(self, revision, source, paths, existing):
        """已授权的路径由报告确定。整个下载过程不持有数据库锁。"""
        validate_selection(paths)
        if len(paths) > 8:
            raise ValueError("每次最多补全 8 个文件。")
        cached = self._expect(revision)
        if source["repo_id"] != cached["repo_id"]:
            raise Conflict(_STALE)
        result = dict(existing)
        total = sum(len(text.encode("utf-8")) for text in result.values())
        for path in paths:
            try:
                text = self.client.python_file(cached["repo"], source["sha"], path)
            except GitHubError as exc:
                raise GitHubError("{} 读取失败。{}".format(path, exc), exc.status) from exc
            size = len(text.encode("utf-8"))
            total += size
            if not 0 < size <= CONTEXT_LIMIT or total > 1024 * 1024:
                raise ValueError("{} 超出读取限制。每个文件限 256 KiB，每份报告合计限 1 MiB。".format(path))
            result[path] = text
            self._expect(revision)
        return result

    def prepare(self, revision, kind, key, files=None):
        cached, item = self._selection(revision, kind, key)
        source = dict(provider="github", repo_id=cached["repo_id"], kind=kind, id=key, sha=item["sha"])
        if kind == "pull":
            source["base_sha"] = item["base_sha"]
        else:
            source["branch"] = cached.get("commit_branch", cached["branch"])
        diff = self.client.diff(cached["repo"], kind, item, files)
        if diff.total_files:
            source["total_files"] = diff.total_files
        if diff.converted:
            source["converted"] = list(diff.converted)
        label = "PR #" + key if kind == "pull" else key[:8]
        data = dict(title=(label + " · " + item["title"])[:120], repo=cached["repo"], diff=diff.text)
        return data, source
