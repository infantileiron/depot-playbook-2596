import threading

from app.domain.conversation import build_index
from app.inventory import snapshot_digest
from app.releases import materialized

# 发布快照一旦写入 release_documents 即不可变；按 generation 缓存其校验结果与评分索引，
# 使高频查询不再为每个请求反序列化全量段落并重算校验和。
_MAX_VIEWS = 8


class _View:
    __slots__ = ("generation", "revision", "checksum", "rows", "index")

    def __init__(self, generation, revision, checksum, rows):
        self.generation = generation
        self.revision = revision
        self.checksum = checksum
        self.rows = rows
        self.index = build_index([body for _, _, body in rows])


class ReleaseViewCache:
    """进程内、按发布代次键控的只读快照缓存。

    扩馆发布只追加新的 generation 并原子切换 live，未完成的中断发布不会产生 release 行，
    因此缓存里的每个视图始终对应一个完整发布；回滚同样以新 generation 发布，不修改旧视图。
    """

    def __init__(self, limit=_MAX_VIEWS):
        self._lock = threading.Lock()
        self._views = {}
        self._order = []
        self._limit = limit

    def get(self, db, release):
        generation = release["generation"]
        with self._lock:
            view = self._views.get(generation)
        if view is not None:
            return view
        rows = materialized(db, generation)
        checksum = snapshot_digest(rows)
        if checksum != release["checksum"]:
            from app.errors import Conflict
            raise Conflict("Published snapshot does not match its checksum")
        view = _View(generation, release["revision"], checksum, rows)
        with self._lock:
            existing = self._views.get(generation)
            if existing is not None:
                return existing
            self._views[generation] = view
            self._order.append(generation)
            # 只保留最近 _limit 代；超出的最旧代次从字典移除并裁剪顺序表。
            if len(self._order) > self._limit:
                for stale in self._order[:-self._limit]:
                    self._views.pop(stale, None)
                del self._order[:-self._limit]
        return view

    def clear(self):
        with self._lock:
            self._views.clear()
            self._order.clear()


CACHE = ReleaseViewCache()


def cached_view(db, release):
    return CACHE.get(db, release)
