# Advertisements & Swap Offers Implementation Plan

> **For Claude:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task.

**Goal:** Add advertisement listings and per-offer swap requests that automatically open/reuse DM conversations between the ad owner and the proposer.

**Architecture:** Two new SQLAlchemy models (`Advertisement`, `SwapOffer`) added to `models.py`; new schemas in `schemas.py`; a new `routers/advertisements.py` router registered in `main.py`. Distance sorting uses an in-process Haversine formula — no PostGIS required.

**Tech Stack:** FastAPI, SQLAlchemy 2.x async, Pydantic v2, Python `math` stdlib (Haversine)

---

### Task 1: Add models to `models.py`

**Files:**
- Modify: `models.py`

**Step 1: Add `Advertisement` and `SwapOffer` classes at the bottom of `models.py`**

Append after the `Message` class:

```python
class Advertisement(Base):
    __tablename__ = "advertisements"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    owner_id: Mapped[int] = mapped_column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="open")  # open / closed
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)

    offers: Mapped[list["SwapOffer"]] = relationship(
        "SwapOffer", back_populates="advertisement", lazy="noload"
    )


class SwapOffer(Base):
    __tablename__ = "swap_offers"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    advertisement_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("advertisements.id"), nullable=False, index=True
    )
    proposer_id: Mapped[int] = mapped_column(Integer, ForeignKey("users.id"), nullable=False)
    offered_item: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="pending")  # pending / accepted / declined
    conversation_id: Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("conversations.id"), nullable=True
    )
    city: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    country: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    latitude: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    longitude: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)

    advertisement: Mapped["Advertisement"] = relationship(
        "Advertisement", back_populates="offers", lazy="noload"
    )
```

**Step 2: Verify the import block at the top of `models.py` already has `Optional`**

The file already imports `Optional` from `typing`. No changes needed there.

**Step 3: Commit**

```bash
git add models.py
git commit -m "feat: add Advertisement and SwapOffer models"
```

---

### Task 2: Add schemas to `schemas.py`

**Files:**
- Modify: `schemas.py`

**Step 1: Append advertisement and swap offer schemas at the bottom of `schemas.py`**

```python
# ── Advertisements ─────────────────────────────────────────────────────────────

class AdvertisementCreate(BaseModel):
    title: str
    description: str


class AdvertisementUpdate(BaseModel):
    title: Optional[str] = None
    description: Optional[str] = None
    status: Optional[str] = None  # "open" or "closed"


class AdvertisementOut(BaseModel):
    id: int
    owner_id: int
    title: str
    description: str
    status: str
    created_at: datetime
    offer_count: int = 0

    model_config = {"from_attributes": True}


# ── Swap Offers ────────────────────────────────────────────────────────────────

class SwapOfferCreate(BaseModel):
    offered_item: str
    city: Optional[str] = None
    country: Optional[str] = None
    latitude: Optional[float] = None
    longitude: Optional[float] = None


class SwapOfferStatusUpdate(BaseModel):
    status: str  # "accepted" or "declined"


class SwapOfferOut(BaseModel):
    id: int
    advertisement_id: int
    proposer_id: int
    offered_item: str
    status: str
    conversation_id: Optional[int]
    city: Optional[str]
    country: Optional[str]
    latitude: Optional[float]
    longitude: Optional[float]
    created_at: datetime

    model_config = {"from_attributes": True}
```

**Step 2: Commit**

```bash
git add schemas.py
git commit -m "feat: add advertisement and swap offer schemas"
```

---

### Task 3: Create `routers/advertisements.py`

**Files:**
- Create: `routers/advertisements.py`

**Step 1: Create the file with the full implementation**

```python
import math
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select, func
from sqlalchemy.ext.asyncio import AsyncSession

from database import get_db
from models import Advertisement, SwapOffer, Conversation, User
from schemas import (
    AdvertisementCreate,
    AdvertisementUpdate,
    AdvertisementOut,
    SwapOfferCreate,
    SwapOfferStatusUpdate,
    SwapOfferOut,
)
from security import get_current_user

router = APIRouter(prefix="/advertisements", tags=["advertisements"])


# ── helpers ───────────────────────────────────────────────────────────────────

def _haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Great-circle distance in km between two lat/lon points."""
    R = 6371
    dlat = math.radians(lat2 - lat1)
    dlon = math.radians(lon2 - lon1)
    a = (
        math.sin(dlat / 2) ** 2
        + math.cos(math.radians(lat1))
        * math.cos(math.radians(lat2))
        * math.sin(dlon / 2) ** 2
    )
    return R * 2 * math.asin(math.sqrt(a))


async def _get_or_create_conversation(
    db: AsyncSession, user_a_id: int, user_b_id: int
) -> Conversation:
    """Return existing DM conversation between two users, or create one."""
    u1, u2 = min(user_a_id, user_b_id), max(user_a_id, user_b_id)
    conv = await db.scalar(
        select(Conversation).where(
            Conversation.user1_id == u1, Conversation.user2_id == u2
        )
    )
    if not conv:
        conv = Conversation(user1_id=u1, user2_id=u2)
        db.add(conv)
        await db.flush()  # assigns conv.id without committing yet
    return conv


async def _offer_count(db: AsyncSession, ad_id: int) -> int:
    result = await db.scalar(
        select(func.count()).where(SwapOffer.advertisement_id == ad_id)
    )
    return result or 0


async def _build_ad_out(db: AsyncSession, ad: Advertisement) -> AdvertisementOut:
    count = await _offer_count(db, ad.id)
    out = AdvertisementOut.model_validate(ad)
    out.offer_count = count
    return out


# ── Advertisement endpoints ───────────────────────────────────────────────────

@router.post(
    "",
    response_model=AdvertisementOut,
    status_code=201,
    summary="Post a new advertisement",
)
async def create_advertisement(
    payload: AdvertisementCreate,
    db: AsyncSession = Depends(get_db),
    me: User = Depends(get_current_user),
):
    ad = Advertisement(
        owner_id=me.id,
        title=payload.title.strip(),
        description=payload.description.strip(),
    )
    db.add(ad)
    await db.commit()
    await db.refresh(ad)
    return await _build_ad_out(db, ad)


@router.get(
    "",
    response_model=list[AdvertisementOut],
    summary="List open advertisements (newest first)",
)
async def list_advertisements(
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    db: AsyncSession = Depends(get_db),
):
    result = await db.execute(
        select(Advertisement)
        .where(Advertisement.status == "open")
        .order_by(Advertisement.created_at.desc())
        .limit(limit)
        .offset(offset)
    )
    ads = result.scalars().all()
    return [await _build_ad_out(db, ad) for ad in ads]


@router.get(
    "/{ad_id}",
    response_model=AdvertisementOut,
    summary="Get advertisement detail",
)
async def get_advertisement(
    ad_id: int,
    db: AsyncSession = Depends(get_db),
):
    ad = await db.get(Advertisement, ad_id)
    if not ad:
        raise HTTPException(status_code=404, detail="Advertisement not found")
    return await _build_ad_out(db, ad)


@router.patch(
    "/{ad_id}",
    response_model=AdvertisementOut,
    summary="Update advertisement (owner only)",
)
async def update_advertisement(
    ad_id: int,
    payload: AdvertisementUpdate,
    db: AsyncSession = Depends(get_db),
    me: User = Depends(get_current_user),
):
    ad = await db.get(Advertisement, ad_id)
    if not ad:
        raise HTTPException(status_code=404, detail="Advertisement not found")
    if ad.owner_id != me.id:
        raise HTTPException(status_code=403, detail="Not the owner")

    if payload.title is not None:
        ad.title = payload.title.strip()
    if payload.description is not None:
        ad.description = payload.description.strip()
    if payload.status is not None:
        if payload.status not in ("open", "closed"):
            raise HTTPException(status_code=422, detail="status must be 'open' or 'closed'")
        ad.status = payload.status

    await db.commit()
    await db.refresh(ad)
    return await _build_ad_out(db, ad)


@router.delete(
    "/{ad_id}",
    status_code=204,
    summary="Delete advertisement (owner only)",
)
async def delete_advertisement(
    ad_id: int,
    db: AsyncSession = Depends(get_db),
    me: User = Depends(get_current_user),
):
    ad = await db.get(Advertisement, ad_id)
    if not ad:
        raise HTTPException(status_code=404, detail="Advertisement not found")
    if ad.owner_id != me.id:
        raise HTTPException(status_code=403, detail="Not the owner")
    await db.delete(ad)
    await db.commit()


# ── Swap Offer endpoints ──────────────────────────────────────────────────────

@router.post(
    "/{ad_id}/offers",
    response_model=SwapOfferOut,
    status_code=201,
    summary="Submit a swap offer on an advertisement — opens or reuses DM",
)
async def create_offer(
    ad_id: int,
    payload: SwapOfferCreate,
    db: AsyncSession = Depends(get_db),
    me: User = Depends(get_current_user),
):
    ad = await db.get(Advertisement, ad_id)
    if not ad:
        raise HTTPException(status_code=404, detail="Advertisement not found")
    if ad.status != "open":
        raise HTTPException(status_code=409, detail="Advertisement is closed")
    if ad.owner_id == me.id:
        raise HTTPException(status_code=400, detail="Cannot offer on your own advertisement")

    conv = await _get_or_create_conversation(db, me.id, ad.owner_id)

    offer = SwapOffer(
        advertisement_id=ad_id,
        proposer_id=me.id,
        offered_item=payload.offered_item.strip(),
        conversation_id=conv.id,
        city=payload.city,
        country=payload.country,
        latitude=payload.latitude,
        longitude=payload.longitude,
    )
    db.add(offer)
    await db.commit()
    await db.refresh(offer)
    return offer


@router.get(
    "/{ad_id}/offers",
    response_model=list[SwapOfferOut],
    summary="List offers on an advertisement. Owner sees all; others see own only. Optional ?lat=&lng= sorts by distance.",
)
async def list_offers(
    ad_id: int,
    lat: Optional[float] = Query(None, description="Your latitude for distance sort"),
    lng: Optional[float] = Query(None, description="Your longitude for distance sort"),
    db: AsyncSession = Depends(get_db),
    me: User = Depends(get_current_user),
):
    ad = await db.get(Advertisement, ad_id)
    if not ad:
        raise HTTPException(status_code=404, detail="Advertisement not found")

    q = select(SwapOffer).where(SwapOffer.advertisement_id == ad_id)
    if ad.owner_id != me.id:
        q = q.where(SwapOffer.proposer_id == me.id)

    result = await db.execute(q)
    offers = list(result.scalars().all())

    if lat is not None and lng is not None:
        def sort_key(o: SwapOffer):
            if o.latitude is not None and o.longitude is not None:
                return _haversine_km(lat, lng, o.latitude, o.longitude)
            return float("inf")
        offers.sort(key=sort_key)

    return offers


@router.patch(
    "/{ad_id}/offers/{offer_id}",
    response_model=SwapOfferOut,
    summary="Accept or decline a swap offer (ad owner only)",
)
async def update_offer_status(
    ad_id: int,
    offer_id: int,
    payload: SwapOfferStatusUpdate,
    db: AsyncSession = Depends(get_db),
    me: User = Depends(get_current_user),
):
    ad = await db.get(Advertisement, ad_id)
    if not ad:
        raise HTTPException(status_code=404, detail="Advertisement not found")
    if ad.owner_id != me.id:
        raise HTTPException(status_code=403, detail="Not the owner")

    offer = await db.get(SwapOffer, offer_id)
    if not offer or offer.advertisement_id != ad_id:
        raise HTTPException(status_code=404, detail="Offer not found")

    if payload.status not in ("accepted", "declined"):
        raise HTTPException(status_code=422, detail="status must be 'accepted' or 'declined'")

    offer.status = payload.status
    await db.commit()
    await db.refresh(offer)
    return offer
```

**Step 2: Commit**

```bash
git add routers/advertisements.py
git commit -m "feat: add advertisements router with swap offer endpoints"
```

---

### Task 4: Register router in `main.py`

**Files:**
- Modify: `main.py`

**Step 1: Add the import and `include_router` call**

In `main.py`, change:
```python
from routers import auth, users, chat
```
to:
```python
from routers import auth, users, chat, advertisements
```

And add after `app.include_router(chat.router)`:
```python
app.include_router(advertisements.router)
```

**Step 2: Commit**

```bash
git add main.py
git commit -m "feat: register advertisements router"
```

---

### Task 5: Smoke test

**Step 1: Start the server**

```bash
cd /Users/palinapia/IdeaProjects/buglify-py
bash start.sh
```

**Step 2: Visit the auto-generated docs**

Open `http://localhost:8000/docs` — verify the following route groups appear:
- `advertisements` — POST, GET, GET `/{id}`, PATCH `/{id}`, DELETE `/{id}`
- `advertisements` — POST `/{id}/offers`, GET `/{id}/offers`, PATCH `/{id}/offers/{oid}`

**Step 3: Quick happy-path curl sequence**

```bash
# Register two users
TOKEN_A=$(curl -s -X POST http://localhost:8000/auth/register \
  -H "Content-Type: application/json" \
  -d '{"email":"a@test.com","username":"userA","password":"password1"}' | python3 -c "import sys,json; print(json.load(sys.stdin)['access_token'])")

TOKEN_B=$(curl -s -X POST http://localhost:8000/auth/register \
  -H "Content-Type: application/json" \
  -d '{"email":"b@test.com","username":"userB","password":"password1"}' | python3 -c "import sys,json; print(json.load(sys.stdin)['access_token'])")

# User A posts an advertisement
AD_ID=$(curl -s -X POST http://localhost:8000/advertisements \
  -H "Authorization: Bearer $TOKEN_A" \
  -H "Content-Type: application/json" \
  -d '{"title":"Vintage guitar","description":"Fender Stratocaster 1972, swap for synth"}' | python3 -c "import sys,json; print(json.load(sys.stdin)['id'])")

echo "Ad ID: $AD_ID"

# User B submits a swap offer with location
curl -s -X POST http://localhost:8000/advertisements/$AD_ID/offers \
  -H "Authorization: Bearer $TOKEN_B" \
  -H "Content-Type: application/json" \
  -d '{"offered_item":"Roland Juno-106 synthesizer","city":"Berlin","country":"Germany","latitude":52.52,"longitude":13.405}' | python3 -m json.tool

# User A lists offers
curl -s http://localhost:8000/advertisements/$AD_ID/offers \
  -H "Authorization: Bearer $TOKEN_A" | python3 -m json.tool

# User A accepts the offer (use offer id from previous response)
# curl -s -X PATCH http://localhost:8000/advertisements/$AD_ID/offers/1 \
#   -H "Authorization: Bearer $TOKEN_A" \
#   -H "Content-Type: application/json" \
#   -d '{"status":"accepted"}' | python3 -m json.tool
```

Expected: all requests return 2xx with correct JSON. The offer response includes a `conversation_id` pointing to the DM between user A and user B.
