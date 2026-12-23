"""Клиент публичного Fortnite-API (https://fortnite-api.com). Аккаунт Epic Games не нужен."""
from __future__ import annotations

import asyncio
import logging
import re
import time
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from typing import Any

import httpx

log = logging.getLogger(__name__)

BASE_URL = "https://fortnite-api.com"
SHOP_TTL = 120  # секунд кеша магазина


class FortniteAPIError(Exception):
    pass


class NotFoundError(FortniteAPIError):
    pass


@dataclass
class ShopItem:
    offer_id: str
    name: str
    type: str
    rarity: str
    category: str
    image: str
    price: int
    regular_price: int
    in_date: str | None
    out_date: str | None
    is_bundle: bool
    item_ids: list[str] = field(default_factory=list)
    cosmetic_id: str | None = None
    # id предмета -> дата предыдущего появления в магазине (YYYY-MM-DD).
    # "" = история есть, но раньше не было; ключа нет = история в ответе не пришла.
    prev_seen: dict[str, str] = field(default_factory=dict)


@dataclass
class Shop:
    date: str | None
    items: list[ShopItem]
    fetched_at: float


def _first(*values: Any) -> str:
    for v in values:
        if isinstance(v, str) and v:
            return v
    return ""


def _img(images: dict | None) -> str:
    images = images or {}
    return _first(images.get("icon"), images.get("smallIcon"), images.get("featured"))


def previous_seen(history: list | None, cutoff: str) -> str:
    """Последняя дата из истории магазина строго раньше cutoff (YYYY-MM-DD). '' если такой нет."""
    days = [str(d)[:10] for d in (history or []) if str(d)[:10] < cutoff]
    return max(days) if days else ""


def parse_shop(data: dict) -> Shop:
    items: list[ShopItem] = []
    for e in data.get("entries") or []:
        br = e.get("brItems") or []
        bundle = e.get("bundle") or None
        layout = e.get("layout") or {}
        first_br = br[0] if br else {}
        extra = _first_extra(e)

        name = _first(
            (bundle or {}).get("name"), first_br.get("name"), extra.get("name"), e.get("devName"), "Item"
        )
        if bundle:
            kind = "Bundle"
        elif br:
            kind = (first_br.get("type") or {}).get("displayValue") or "Item"
        else:
            kind = extra.get("kind") or "Item"

        display = e.get("newDisplayAsset") or {}
        display_imgs: list[str] = []
        for mi in display.get("materialInstances") or []:
            imgs = mi.get("images") or {}
            display_imgs += [imgs.get("OfferImage") or "", imgs.get("Background") or ""]
        for ri in display.get("renderImages") or []:
            display_imgs.append(ri.get("image") or "")
        image = _first((bundle or {}).get("image"), _img(first_br.get("images")), *display_imgs)

        ids = [b["id"] for b in br if b.get("id")]
        cutoff = str(e.get("inDate") or data.get("date") or "")[:10]
        prev = {
            b["id"]: previous_seen(b["shopHistory"], cutoff)
            for b in br
            if b.get("id") and isinstance(b.get("shopHistory"), list) and cutoff
        }
        items.append(
            ShopItem(
                offer_id=str(e.get("offerId") or e.get("devName") or name),
                name=name,
                type=kind,
                rarity=((first_br.get("rarity") or {}).get("value") or "").lower(),
                category=_first(layout.get("name"), layout.get("category"), "Other"),
                image=image,
                price=int(e.get("finalPrice") or 0),
                regular_price=int(e.get("regularPrice") or e.get("finalPrice") or 0),
                in_date=e.get("inDate"),
                out_date=e.get("outDate"),
                is_bundle=bool(bundle),
                item_ids=ids,
                cosmetic_id=ids[0] if (not bundle and len(ids) == 1) else None,
                prev_seen=prev,
            )
        )
    return Shop(date=data.get("date"), items=items, fetched_at=time.time())


def _first_extra(entry: dict) -> dict:
    for key, kind, field_name in (
        ("tracks", "Jam Track", "title"),
        ("cars", "Car", "name"),
        ("instruments", "Instrument", "name"),
        ("legoKits", "LEGO", "name"),
    ):
        arr = entry.get(key) or []
        if arr:
            return {"name": arr[0].get(field_name), "kind": kind}
    return {}


def normalize_cosmetic(c: dict) -> dict:
    hist = c.get("shopHistory") or []
    rarity = c.get("rarity") or {}
    return {
        "id": c["id"],
        "name": c.get("name") or c["id"],
        "description": c.get("description") or "",
        "type": (c.get("type") or {}).get("displayValue") or "",
        "rarity": rarity.get("displayValue") or "",
        "rarity_key": (rarity.get("value") or "").lower(),
        "image": _img(c.get("images")),
        "last_seen": str(hist[-1])[:10] if hist else None,
    }


class FortniteAPI:
    def __init__(self, api_key: str = "", retries: int = 3, timeout: float = 20.0) -> None:
        self.api_key = api_key
        self.retries = retries
        self.timeout = timeout
        self._client: httpx.AsyncClient | None = None
        self._shop_cache: dict[str, Shop] = {}
        self._shop_lock = asyncio.Lock()
        self._prev_cache: dict[tuple[str, str], str] = {}

    async def start(self) -> None:
        headers = {"User-Agent": "fortnite-tracker-bot/1.0"}
        if self.api_key:
            headers["Authorization"] = self.api_key
            headers["x-api-key"] = self.api_key
        self._client = httpx.AsyncClient(base_url=BASE_URL, headers=headers, timeout=self.timeout)

    async def close(self) -> None:
        if self._client:
            await self._client.aclose()
            self._client = None

    async def _get(self, path: str, params: dict | None = None) -> Any:
        assert self._client, "FortniteAPI.start() не вызван"
        last_error: Exception | None = None
        for attempt in range(self.retries):
            delay = float(2**attempt)
            try:
                r = await self._client.get(path, params=params)
            except httpx.HTTPError as e:
                last_error = e
            else:
                if r.status_code == 404:
                    raise NotFoundError(path)
                if r.status_code == 429 or r.status_code >= 500:
                    last_error = FortniteAPIError(f"HTTP {r.status_code}")
                    retry_after = r.headers.get("Retry-After", "")
                    if retry_after.isdigit():
                        delay = float(retry_after)
                elif r.status_code != 200:
                    raise FortniteAPIError(f"HTTP {r.status_code}: {r.text[:200]}")
                else:
                    try:
                        return r.json().get("data")
                    except ValueError as e:
                        last_error = e
            if attempt < self.retries - 1:
                log.warning("Fortnite API %s: попытка %d не удалась (%s)", path, attempt + 1, last_error)
                await asyncio.sleep(min(delay, 30))
        raise FortniteAPIError(f"{path}: {last_error}")

    # ---- магазин -----------------------------------------------------------
    async def get_shop(self, language: str = "en", force: bool = False) -> Shop:
        async with self._shop_lock:
            cached = self._shop_cache.get(language)
            if cached and not force and time.time() - cached.fetched_at < SHOP_TTL:
                return cached
            data = await self._get("/v2/shop", {"language": language})
            if not isinstance(data, dict):
                raise FortniteAPIError("Неожиданный ответ /v2/shop")
            shop = parse_shop(data)
            self._shop_cache[language] = shop
            return shop

    # ---- косметика ------------------------------------------------------------
    async def _search_raw(self, name: str, language: str) -> list[dict]:
        try:
            data = await self._get(
                "/v2/cosmetics/br/search/all",
                {"name": name, "matchMethod": "contains", "language": language},
            )
        except NotFoundError:
            return []
        return [c for c in (data or []) if isinstance(c, dict) and c.get("id")]

    async def search(self, query: str, language: str = "en", limit: int = 25) -> list[dict]:
        """Поиск по частичному названию + запасной поиск по отдельным словам с ранжированием по похожести."""
        q = query.strip()
        if len(q) < 2:
            return []
        lang = "ru" if re.search(r"[а-яё]", q.lower()) else language
        found = await self._search_raw(q, lang)
        if not found:
            words = sorted({w for w in re.findall(r"\w+", q) if len(w) >= 3}, key=len, reverse=True)
            for w in words[:3]:
                if w.lower() == q.lower():
                    continue
                found += await self._search_raw(w, lang)
        ql = q.lower()
        unique: dict[str, dict] = {}
        for c in found:
            unique.setdefault(c["id"], c)

        def score(c: dict) -> float:
            n = (c.get("name") or "").lower()
            s = SequenceMatcher(None, ql, n).ratio()
            if n == ql:
                s += 2
            elif n.startswith(ql):
                s += 1
            elif ql in n:
                s += 0.5
            return s

        ranked = sorted(unique.values(), key=score, reverse=True)[:limit]
        return [normalize_cosmetic(c) for c in ranked]

    async def get_previous_seen(self, cosmetic_id: str, before: str) -> str | None:
        """Дата предыдущего появления предмета. '' — раньше не было, None — данных получить не удалось."""
        key = (cosmetic_id, before[:10])
        if key in self._prev_cache:
            return self._prev_cache[key]
        try:
            data = await self._get(f"/v2/cosmetics/br/{cosmetic_id}", {"language": "en"})
        except FortniteAPIError:
            return None
        if not isinstance(data, dict) or not isinstance(data.get("shopHistory"), list):
            return None
        result = previous_seen(data["shopHistory"], before[:10])
        self._prev_cache[key] = result
        return result

    async def get_cosmetic(self, cosmetic_id: str, language: str = "en") -> dict | None:
        try:
            data = await self._get(f"/v2/cosmetics/br/{cosmetic_id}", {"language": language})
        except NotFoundError:
            return None
        if not isinstance(data, dict) or not data.get("id"):
            return None
        return normalize_cosmetic(data)
