"""Xotiradagi (RAM) MongoDB'ga o'xshash baza: storage.py dagi so'rovlar o'zgarmasdan ishlaydi.

Ma'lumotlar Google Drive'da saqlanadi (drivedb.py), bot ishlayotganda esa shu yerda turadi.
- Hujjatlar har kolleksiyada {_id: hujjat} lug'atida; tez qidirish uchun «hash» indekslar
  (chat_id + msg_id kabi teng qiymatli maydonlar bo'yicha) — 100 minglab xabarda ham bir zumda topadi.
- Filtr tili ($regex, $in, $exists, $or, "edits.0" ...) mongomock'ning filter_applies'idan,
  aggregate ($match/$group/$sort/$limit) mongomock'dan olinadi — semantika MongoDB bilan bir xil.
- Saqlangan hujjat hech qachon joyida o'zgartirilmaydi (yangilanganda yangi nusxa qo'yiladi) — Drive'ga
  yozish paytida olingan ro'yxat o'zgarmaydi, chaqiruvchiga esa doim nusxa qaytariladi.
- Har bir o'zgarish db.pending ga yoziladi (kolleksiya -> {_id: hujjat yoki None=o'chirilgan}) —
  drivedb shuni har 30 soniyada Drive'ga jurnal qilib yuklaydi.
"""
import asyncio
import itertools
import math
import re
from datetime import datetime
from types import SimpleNamespace

from bson import ObjectId
from mongomock import aggregate as _aggregate
from mongomock import filtering
from pymongo.errors import BulkWriteError, DuplicateKeyError
from pymongo.operations import DeleteMany, DeleteOne, InsertOne, ReplaceOne, UpdateMany, UpdateOne

_MISSING = object()
_LOOSE = object()          # indeks qiymati massiv/lug'at — hash qilib bo'lmaydi, har doim nomzod
MAX_INDEX_COMBOS = 5000
ITER_YIELD = 500           # async for: shuncha hujjatdan keyin boshqa vazifalarga navbat beriladi


# ---------- yordamchilar ----------
def _copy(v):
    """JSON'simon hujjat nusxasi (deepcopy'dan ancha tez; bytes/ObjectId/sana o'zgarmas)."""
    if isinstance(v, dict):
        return {k: _copy(x) for k, x in v.items()}
    if isinstance(v, list):
        return [_copy(x) for x in v]
    return v


def _get(doc, path: str):
    cur = doc
    for p in path.split("."):
        if isinstance(cur, dict) and p in cur:
            cur = cur[p]
        elif isinstance(cur, list) and p.isdigit() and int(p) < len(cur):
            cur = cur[int(p)]
        else:
            return _MISSING
    return cur


def _set(doc: dict, path: str, value) -> None:
    parts = path.split(".")
    cur = doc
    for p in parts[:-1]:
        nxt = cur.get(p)
        if not isinstance(nxt, dict):
            nxt = cur[p] = {}
        cur = nxt
    cur[parts[-1]] = value


def _unset(doc: dict, path: str) -> None:
    parts = path.split(".")
    cur = doc
    for p in parts[:-1]:
        cur = cur.get(p)
        if not isinstance(cur, dict):
            return
    cur.pop(parts[-1], None)


def _rank(v):
    """MongoDB solishtirish tartibi: null < son < matn < obyekt < massiv < binar < ObjectId < bool < sana."""
    if v is _MISSING or v is None:
        return (1, 0)
    if isinstance(v, bool):
        return (8, v)
    if isinstance(v, (int, float)):
        return (2, -math.inf if v != v else v)
    if isinstance(v, str):
        return (3, v)
    if isinstance(v, dict):
        return (4, 0)
    if isinstance(v, list):
        return (5, 0)
    if isinstance(v, bytes):
        return (6, bytes(v))
    if isinstance(v, ObjectId):
        return (7, v.binary)
    if isinstance(v, datetime):
        return (9, v.timestamp() if v.tzinfo else v.replace().timestamp())
    return (10, str(v))


def _norm(v):
    """Indeks kaliti: True va 1 MongoDB'da teng emas (Python'da teng) — bool alohida belgilanadi."""
    return ("\0bool", v) if isinstance(v, bool) else v


def _eq_values(v):
    """Filtrdagi qiymatdan indeks bo'yicha qidiriladigan qiymatlar ro'yxati (bo'lmasa None)."""
    if isinstance(v, dict):
        if set(v) == {"$in"} and isinstance(v["$in"], (list, tuple, set)):
            vals = list(v["$in"])
            return vals if all(not isinstance(x, (dict, list, re.Pattern)) for x in vals) else None
        if set(v) == {"$eq"} and not isinstance(v["$eq"], (dict, list)):
            return [v["$eq"]]
        return None
    if isinstance(v, (list, re.Pattern)):
        return None
    return [v]


def _normalize_keys(keys) -> tuple[str, ...]:
    if isinstance(keys, str):
        return (keys,)
    return tuple(k if isinstance(k, str) else k[0] for k in keys)


def _seed_from_filter(flt: dict) -> dict:
    """Upsert: filtrdagi aniq tengliklardan yangi hujjat asosi (MongoDB kabi)."""
    seed: dict = {}
    for k, v in (flt or {}).items():
        if k == "$and":
            for sub in v:
                for sk, sv in _seed_from_filter(sub).items():
                    seed[sk] = sv
        elif k.startswith("$"):
            continue
        elif isinstance(v, dict) and v and all(x.startswith("$") for x in v):
            if set(v) == {"$eq"}:
                _set(seed, k, _copy(v["$eq"]))
        else:
            _set(seed, k, _copy(v))
    return seed


def _each(v):
    return list(v["$each"]) if isinstance(v, dict) and "$each" in v else [v]


def _apply(doc: dict, update: dict, inserting: bool) -> dict:
    """Yangilash operatorlarini doc ustida bajaradi (doc — allaqachon nusxa)."""
    if not any(k.startswith("$") for k in update):  # to'liq almashtirish
        keep = doc.get("_id", _MISSING)
        doc.clear()
        doc.update(_copy(update))
        if keep is not _MISSING:
            doc["_id"] = keep
        return doc
    for op, fields in update.items():
        if op == "$set":
            for k, v in fields.items():
                _set(doc, k, _copy(v))
        elif op == "$setOnInsert":
            if inserting:
                for k, v in fields.items():
                    _set(doc, k, _copy(v))
        elif op == "$unset":
            for k in fields:
                _unset(doc, k)
        elif op == "$inc":
            for k, v in fields.items():
                cur = _get(doc, k)
                _set(doc, k, v if cur is _MISSING or cur is None else cur + v)
        elif op in ("$max", "$min"):
            for k, v in fields.items():
                cur = _get(doc, k)
                if cur is _MISSING or (_rank(v) > _rank(cur) if op == "$max" else _rank(v) < _rank(cur)):
                    _set(doc, k, _copy(v))
        elif op in ("$push", "$addToSet"):
            for k, v in fields.items():
                cur = _get(doc, k)
                arr = [] if cur is _MISSING or cur is None else cur
                if not isinstance(arr, list):
                    raise TypeError(f"{op}: {k} massiv emas")
                arr = list(arr)
                for item in _each(v):
                    if op == "$push" or item not in arr:
                        arr.append(_copy(item))
                _set(doc, k, arr)
        elif op == "$pull":
            for k, v in fields.items():
                cur = _get(doc, k)
                if isinstance(cur, list):
                    _set(doc, k, [x for x in cur if x != v])
        else:
            raise NotImplementedError(f"memdb: {op} qo'llab-quvvatlanmaydi")
    return doc


def _project(doc: dict, proj) -> dict:
    if not proj:
        return _copy(doc)
    if isinstance(proj, (list, tuple)):
        proj = {k: 1 for k in proj}
    fields = {k: v for k, v in proj.items() if k != "_id"}
    with_id = bool(proj.get("_id", 1))
    if any(fields.values()) or (not fields and with_id):   # tanlab olish
        out: dict = {}
        if with_id and "_id" in doc:
            out["_id"] = doc["_id"]
        for k, on in fields.items():
            if on:
                v = _get(doc, k)
                if v is not _MISSING:
                    _set(out, k, _copy(v))
        return out
    out = _copy(doc)                                         # olib tashlash
    for k in fields:
        _unset(out, k)
    if not with_id:
        out.pop("_id", None)
    return out


def _sort_docs(docs: list, spec) -> list:
    if not spec:
        return docs
    for field, direction in reversed(spec):
        docs.sort(key=lambda d, f=field: _rank(_get(d, f)), reverse=direction < 0)
    return docs


def _sort_spec(key, direction=None) -> list[tuple[str, int]]:
    if isinstance(key, str):
        return [(key, 1 if direction is None else int(direction))]
    if isinstance(key, dict):
        return [(k, int(v)) for k, v in key.items()]
    return [(k, int(d)) for k, d in key]


# ---------- indeks ----------
class _Index:
    def __init__(self, fields: tuple[str, ...], unique: bool):
        self.fields, self.unique = fields, unique
        self.map: dict = {}
        self.loose: set = set()

    def key(self, doc):
        vals = []
        for f in self.fields:
            v = _get(doc, f)
            if v is _MISSING:
                v = None
            if isinstance(v, (dict, list)):
                return _LOOSE
            vals.append(_norm(v))
        return tuple(vals)

    def add(self, doc) -> None:
        k = self.key(doc)
        if k is _LOOSE:
            self.loose.add(doc["_id"])
        else:
            self.map.setdefault(k, set()).add(doc["_id"])

    def remove(self, doc) -> None:
        k = self.key(doc)
        if k is _LOOSE:
            self.loose.discard(doc["_id"])
            return
        ids = self.map.get(k)
        if ids is not None:
            ids.discard(doc["_id"])
            if not ids:
                del self.map[k]

    def conflict(self, doc) -> bool:
        if not self.unique:
            return False
        k = self.key(doc)
        if k is _LOOSE:
            return False
        ids = self.map.get(k)
        return bool(ids) and any(i != doc["_id"] for i in ids)


# ---------- kursor ----------
class Cursor:
    def __init__(self, coll: "Collection", flt=None, projection=None):
        self._coll, self._flt, self._proj = coll, flt or {}, projection
        self._sort: list = []
        self._skip = 0
        self._limit = 0

    def sort(self, key, direction=None):
        self._sort = _sort_spec(key, direction)
        return self

    def skip(self, n: int):
        self._skip = int(n or 0)
        return self

    def limit(self, n: int):
        self._limit = int(n or 0)
        return self

    def _refs(self) -> list[dict]:
        """Mos hujjatlarning o'zi (nusxa emas). Saqlangan hujjatlar joyida o'zgarmaydi — keyin nusxalash xavfsiz."""
        docs = self._coll._matching(self._flt)
        docs = _sort_docs(docs, self._sort)
        if self._skip:
            docs = docs[self._skip:]
        if self._limit:
            docs = docs[:self._limit]
        return docs

    def _rows(self) -> list[dict]:
        return [_project(d, self._proj) for d in self._refs()]

    async def to_list(self, length: int | None = None) -> list[dict]:
        refs = self._refs()
        return [_project(d, self._proj) for d in (refs[:length] if length else refs)]

    def __aiter__(self):
        return self._aiter()

    async def _aiter(self):
        # Bittadan nusxalanadi: butun kolleksiyani (masalan zaxira paytida) birdaniga nusxalash
        # xotirani ikki baravar qilib yuborardi. Har ITER_YIELD hujjatda bot boshqa ishlarga ham ulguradi.
        for i, doc in enumerate(self._refs(), 1):
            yield _project(doc, self._proj)
            if i % ITER_YIELD == 0:
                await asyncio.sleep(0)


class ListCursor:
    """aggregate() natijasi."""

    def __init__(self, rows: list[dict]):
        self._rows = rows

    async def to_list(self, length: int | None = None) -> list[dict]:
        return self._rows[:length] if length else list(self._rows)

    def __aiter__(self):
        return self._aiter()

    async def _aiter(self):
        for row in self._rows:
            yield row


# ---------- kolleksiya ----------
class Collection:
    def __init__(self, db: "Database", name: str):
        self._db, self.name = db, name
        self._docs: dict = {}
        self._order: dict = {}      # _id -> qo'shilish tartibi (indeks bilan topilganda tabiiy tartib)
        self._seq = itertools.count()
        self._indexes: dict[tuple, _Index] = {}

    # --- ichki ---
    def _changed(self, _id, doc) -> None:
        self._db._mark(self.name, _id, doc)

    def _check_unique(self, doc) -> None:
        for idx in self._indexes.values():
            if idx.conflict(doc):
                raise DuplicateKeyError(f"E11000 duplicate key: {self.name} {idx.fields}", 11000)

    def _put(self, doc: dict, track: bool = True) -> None:
        """Hujjatni qo'yadi (bor bo'lsa almashtiradi). Noyoblik tekshirilmaydi — chaqiruvchi tekshiradi."""
        _id = doc["_id"]
        old = self._docs.get(_id)
        if old is not None:
            for idx in self._indexes.values():
                idx.remove(old)
        else:
            self._order[_id] = next(self._seq)
        self._docs[_id] = doc
        for idx in self._indexes.values():
            idx.add(doc)
        if track:
            self._changed(_id, doc)

    def _remove(self, doc: dict, track: bool = True) -> None:
        _id = doc["_id"]
        if self._docs.pop(_id, None) is None:
            return
        self._order.pop(_id, None)
        for idx in self._indexes.values():
            idx.remove(doc)
        if track:
            self._changed(_id, None)

    def _insert(self, doc: dict) -> None:
        if doc["_id"] in self._docs:
            raise DuplicateKeyError(f"E11000 duplicate key: {self.name} _id", 11000)
        self._check_unique(doc)
        self._put(doc)

    def _replace(self, new: dict) -> None:
        self._check_unique(new)
        self._put(new)

    def _candidates(self, flt: dict) -> list:
        if not flt:
            return list(self._docs.values())
        if "_id" in flt:
            vals = _eq_values(flt["_id"])
            if vals is not None:
                out, seen = [], set()
                for v in vals:
                    d = self._docs.get(v)
                    if d is not None and v not in seen:
                        seen.add(v)
                        out.append(d)
                return out
        best = None
        for idx in self._indexes.values():
            if not all(f in flt for f in idx.fields):
                continue
            lists = [_eq_values(flt[f]) for f in idx.fields]
            if any(v is None for v in lists) or math.prod(len(v) for v in lists) > MAX_INDEX_COMBOS:
                continue
            ids = set(idx.loose)
            for combo in itertools.product(*lists):
                ids |= idx.map.get(tuple(_norm(v) for v in combo), set())
            if best is None or len(ids) < len(best):
                best = ids
        if best is None:
            return list(self._docs.values())
        return [self._docs[i] for i in sorted(best, key=lambda i: self._order.get(i, 0)) if i in self._docs]

    def _matching(self, flt) -> list:
        flt = flt or {}
        cands = self._candidates(flt)
        if not flt:
            return cands
        return [d for d in cands if filtering.filter_applies(flt, d)]

    def _load(self, doc: dict) -> None:
        """Drive'dan yuklash: tekshiruvsiz va jurnalga yozmasdan."""
        self._put(doc, track=False)

    # --- indekslar ---
    async def create_index(self, keys, unique: bool = False, **_ignored) -> str:
        fields = _normalize_keys(keys)
        if fields not in self._indexes:
            idx = _Index(fields, unique)
            for d in self._docs.values():
                if unique and idx.conflict(d):
                    raise DuplicateKeyError(f"E11000 {self.name} {fields}: mavjud hujjatlar takrorlanadi", 11000)
                idx.add(d)
            self._indexes[fields] = idx
        return "_".join(fields)

    # --- o'qish ---
    def find(self, filter=None, projection=None, **_ignored) -> Cursor:
        return Cursor(self, filter, projection)

    async def find_one(self, filter=None, projection=None, sort=None, **_ignored):
        cur = Cursor(self, filter, projection).limit(1)
        if sort:
            cur.sort(sort)
        rows = cur._rows()
        return rows[0] if rows else None

    async def count_documents(self, filter=None, **_ignored) -> int:
        return len(self._matching(filter))

    async def estimated_document_count(self, **_ignored) -> int:
        return len(self._docs)

    async def aggregate(self, pipeline: list, **_ignored) -> ListCursor:
        pipeline = list(pipeline)
        docs = list(self._docs.values())
        if pipeline and "$match" in pipeline[0] and len(pipeline[0]) == 1:
            docs = self._matching(pipeline.pop(0)["$match"])
        rows = list(_aggregate.process_pipeline(docs, None, pipeline, None)) if pipeline else docs
        return ListCursor([_copy(r) for r in rows])

    # --- yozish ---
    async def insert_one(self, doc: dict, **_ignored):
        if "_id" not in doc:
            doc["_id"] = ObjectId()
        self._insert(_copy(doc))
        return SimpleNamespace(inserted_id=doc["_id"], acknowledged=True)

    async def insert_many(self, docs: list[dict], ordered: bool = True, **_ignored):
        ids = []
        for doc in docs:
            res = await self.insert_one(doc)
            ids.append(res.inserted_id)
        return SimpleNamespace(inserted_ids=ids, acknowledged=True)

    def _update(self, flt, update, upsert: bool, multi: bool):
        matched = self._matching(flt)
        if not multi:
            matched = matched[:1]
        modified = 0
        for old in matched:
            new = _apply(_copy(old), update, inserting=False)
            if new != old:
                self._replace(new)
                modified += 1
        upserted_id = None
        if not matched and upsert:
            new = _apply(_seed_from_filter(flt), update, inserting=True)
            if "_id" not in new:
                new["_id"] = ObjectId()
            self._insert(new)
            upserted_id = new["_id"]
        return SimpleNamespace(matched_count=len(matched), modified_count=modified, upserted_id=upserted_id,
                               acknowledged=True)

    async def update_one(self, filter, update, upsert: bool = False, **_ignored):
        return self._update(filter, update, upsert, multi=False)

    async def update_many(self, filter, update, upsert: bool = False, **_ignored):
        return self._update(filter, update, upsert, multi=True)

    async def replace_one(self, filter, replacement, upsert: bool = False, **_ignored):
        if any(k.startswith("$") for k in replacement):
            raise ValueError("replace_one: operator emas, to'liq hujjat kerak")
        return self._update(filter, replacement, upsert, multi=False)

    def _delete(self, flt, multi: bool) -> int:
        matched = self._matching(flt)
        if not multi:
            matched = matched[:1]
        for d in matched:
            self._remove(d)
        return len(matched)

    async def delete_one(self, filter, **_ignored):
        return SimpleNamespace(deleted_count=self._delete(filter, multi=False), acknowledged=True)

    async def delete_many(self, filter, **_ignored):
        return SimpleNamespace(deleted_count=self._delete(filter, multi=True), acknowledged=True)

    async def bulk_write(self, requests: list, ordered: bool = True, **_ignored):
        res = SimpleNamespace(inserted_count=0, matched_count=0, modified_count=0, deleted_count=0,
                              upserted_count=0, upserted_ids={}, acknowledged=True)
        errors = []
        for i, op in enumerate(requests):
            try:
                if isinstance(op, InsertOne):
                    doc = op._doc
                    if "_id" not in doc:
                        doc["_id"] = ObjectId()
                    self._insert(_copy(doc))
                    res.inserted_count += 1
                    continue
                if isinstance(op, (DeleteOne, DeleteMany)):
                    res.deleted_count += self._delete(op._filter, multi=isinstance(op, DeleteMany))
                    continue
                if isinstance(op, ReplaceOne) and any(k.startswith("$") for k in op._doc):
                    raise ValueError("ReplaceOne: to'liq hujjat kerak")
                if not isinstance(op, (UpdateOne, UpdateMany, ReplaceOne)):
                    raise NotImplementedError(f"memdb bulk_write: {type(op).__name__}")
                r = self._update(op._filter, op._doc, bool(op._upsert), multi=isinstance(op, UpdateMany))
                res.matched_count += r.matched_count
                res.modified_count += r.modified_count
                if r.upserted_id is not None:
                    res.upserted_count += 1
                    res.upserted_ids[i] = r.upserted_id
            except DuplicateKeyError as e:
                errors.append({"index": i, "code": 11000, "errmsg": str(e), "op": op})
                if ordered:
                    break
        if errors:
            raise BulkWriteError({"writeErrors": errors, "nInserted": res.inserted_count,
                                  "nUpserted": res.upserted_count, "nMatched": res.matched_count,
                                  "nModified": res.modified_count, "nRemoved": res.deleted_count,
                                  "upserted": [], "writeConcernErrors": []})
        return res


# ---------- baza ----------
class Database:
    def __init__(self, name: str = "anna"):
        self.name = name
        self._colls: dict[str, Collection] = {}
        # Drive'ga hali yozilmagan o'zgarishlar: {kolleksiya: {_id: hujjat | None}}
        self.pending: dict[str, dict] = {}
        # oxirgi to'liq nusxadan (snapshot) keyin o'zgargan kolleksiyalar
        self.dirty: set[str] = set()

    def _mark(self, coll: str, _id, doc) -> None:
        self.pending.setdefault(coll, {})[_id] = doc
        self.dirty.add(coll)

    def take_pending(self) -> dict[str, dict]:
        out, self.pending = self.pending, {}
        return out

    def restore_pending(self, old: dict[str, dict]) -> None:
        """Drive'ga yozib bo'lmadi — o'zgarishlar qaytadi (keyin kelgan yangiroq holat ustun)."""
        for coll, items in old.items():
            cur = self.pending.setdefault(coll, {})
            for _id, doc in items.items():
                cur.setdefault(_id, doc)

    def __getattr__(self, name: str) -> Collection:
        if name.startswith("_"):
            raise AttributeError(name)
        return self[name]

    def __getitem__(self, name: str) -> Collection:
        coll = self._colls.get(name)
        if coll is None:
            coll = self._colls[name] = Collection(self, name)
        return coll

    def names(self) -> list[str]:
        return [n for n, c in self._colls.items() if c._docs]

    async def list_collection_names(self, **_ignored) -> list[str]:
        return self.names()

    async def command(self, cmd, *args, **kwargs) -> dict:
        if cmd == "ping":
            return {"ok": 1.0}
        raise NotImplementedError(f"memdb: {cmd} buyrug'i yo'q")
