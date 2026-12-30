"""Bounded, local retrieval. Semantic hints use a small bilingual risk vocabulary."""
import re
from uuid import uuid4


_CONCEPTS = {
    "tls": ("tls", "https", "verify", "证书", "校验", "sec002"),
    "timeout": ("timeout", "超时", "requests", "网络", "rel001"),
    "dynamic": ("eval", "exec", "动态执行", "sec001"),
    "exception": ("exception", "except", "异常", "吞掉", "rel003"),
    "async": ("异步", "阻塞", "sleep", "async", "rel004"),
    "defaults": ("参数", "默认值", "default", "rel002"),
}


def concepts(text):
    text = text.casefold()
    words = set(re.findall(r"[a-z0-9_]{2,}|[\u4e00-\u9fff]", text))
    words.update(key for key, aliases in _CONCEPTS.items() if any(word in text for word in aliases))
    return words


class Memory:
    def __init__(self, db):
        self.db = db

    def put(self, tenant, repo, run_id, layer, content, ttl=86400):
        with self.db.transaction(write=True) as sql:
            self._put(sql, tenant, repo, run_id, layer, content, ttl)

    def _put(self, sql, tenant, repo, run_id, layer, content, ttl):
        if layer not in {"working", "episodic", "semantic"} or ttl <= 0:
            raise ValueError("无效的记忆层或有效期。")
        if layer == "working":
            self.clear_working(sql, tenant, repo, run_id)
        now = self.db.clock()
        sql("INSERT INTO pr_memory VALUES(?,?,?,?,?,?,?,?)",
            (uuid4().hex, tenant, repo, run_id, layer, content[:1500], now, now + ttl))

    @staticmethod
    def clear_working(sql, tenant, repo, run_id):
        sql("DELETE FROM pr_memory WHERE tenant=? AND repo=? AND run_id=? AND layer='working'",
            (tenant, repo, run_id))

    def recall(self, tenant, repo, run_id, query, limit=6):
        keys = concepts(query[:16000])
        matches = []
        with self.db.transaction() as sql:
            for layer in ("working", "episodic", "semantic"):
                extra = " AND run_id=?" if layer == "working" else ""
                params = (tenant, repo, layer, self.db.clock())
                if layer == "working":
                    params += (run_id,)
                rows = sql(
                    "SELECT run_id, layer, content, created FROM pr_memory "
                    "WHERE tenant=? AND repo=? AND layer=? AND expiry>?" + extra +
                    " ORDER BY created DESC, id DESC LIMIT 120", params)
                for row in rows:
                    tokens = concepts(row["content"])
                    overlap = len(keys & tokens) / max(1, len(tokens | keys))
                    matches.append((layer == "working", overlap, row["created"], dict(row)))
        matches.sort(key=lambda item: item[:3], reverse=True)
        return [entry[-1] for entry in matches[:max(0, min(limit, 20))]]

    def gc(self, tenant):
        with self.db.transaction(write=True) as sql:
            return sql("DELETE FROM pr_memory WHERE tenant=? AND expiry<=?",
                       (tenant, self.db.clock())).rowcount
