import math
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select, func
from sqlalchemy.ext.asyncio import AsyncSession

from database import get_db
from models import Advertisement, SwapOffer, Conversation, User, Rating
from schemas import (
    AdvertisementCreate,
    AdvertisementUpdate,
    AdvertisementOut,
    SwapOfferCreate,
    SwapOfferStatusUpdate,
    SwapOfferOut,
    RatingCreate,
    RatingOut,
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
    from sqlalchemy.exc import IntegrityError

    u1, u2 = min(user_a_id, user_b_id), max(user_a_id, user_b_id)
    conv = await db.scalar(
        select(Conversation).where(
            Conversation.user1_id == u1, Conversation.user2_id == u2
        )
    )
    if conv:
        return conv

    try:
        async with db.begin_nested():
            conv = Conversation(user1_id=u1, user2_id=u2)
            db.add(conv)
        # flush happens automatically when the nested transaction exits
    except IntegrityError:
        conv = await db.scalar(
            select(Conversation).where(
                Conversation.user1_id == u1, Conversation.user2_id == u2
            )
        )
    if conv is None:
        raise HTTPException(status_code=503, detail="Could not establish conversation — please retry")
    return conv


async def _offer_count(db: AsyncSession, ad_id: int) -> int:
    result = await db.scalar(
        select(func.count(SwapOffer.id)).where(SwapOffer.advertisement_id == ad_id)
    )
    return result or 0


async def _build_ad_out(db: AsyncSession, ad: Advertisement) -> AdvertisementOut:
    count = await _offer_count(db, ad.id)
    return AdvertisementOut.model_validate({**ad.__dict__, "offer_count": count})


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
        category=payload.category or "other",
        image_url=payload.image_url or "",
        desired_items=payload.desired_items or "",
        city=payload.city,
        country=payload.country,
        latitude=payload.latitude,
        longitude=payload.longitude,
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
    if payload.category is not None:
        ad.category = payload.category
    if payload.image_url is not None:
        ad.image_url = payload.image_url
    if payload.desired_items is not None:
        ad.desired_items = payload.desired_items
    if payload.city is not None:
        ad.city = payload.city
    if payload.country is not None:
        ad.country = payload.country
    if payload.latitude is not None:
        ad.latitude = payload.latitude
    if payload.longitude is not None:
        ad.longitude = payload.longitude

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

    # Prevent the same user from submitting multiple offers on the same ad
    existing_offer = await db.scalar(
        select(SwapOffer).where(
            SwapOffer.advertisement_id == ad_id,
            SwapOffer.proposer_id == me.id,
        )
    )
    if existing_offer:
        raise HTTPException(status_code=409, detail="You already submitted an offer on this advertisement")

    conv = await _get_or_create_conversation(db, me.id, ad.owner_id)

    offer = SwapOffer(
        advertisement_id=ad_id,
        proposer_id=me.id,
        offered_item=payload.offered_item.strip(),
        offered_item_image_url=payload.offered_item_image_url or "",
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


async def _finalize_accepted_offer(db: AsyncSession, ad: Advertisement, accepted_offer_id: int) -> None:
    """Auto-decline all other offers on the ad and close the ad."""
    other_offers = await db.execute(
        select(SwapOffer).where(
            SwapOffer.advertisement_id == ad.id,
            SwapOffer.id != accepted_offer_id,
            SwapOffer.status.in_(["pending", "owner_accepted"]),
        )
    )
    for offer in other_offers.scalars().all():
        offer.status = "declined"
    ad.status = "closed"


@router.patch(
    "/{ad_id}/offers/{offer_id}",
    response_model=SwapOfferOut,
    summary="Owner: accept/decline offer (pending→owner_accepted|declined). Proposer: confirm/reject owner acceptance (owner_accepted→accepted|declined).",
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

    offer = await db.get(SwapOffer, offer_id)
    if not offer or offer.advertisement_id != ad_id:
        raise HTTPException(status_code=404, detail="Offer not found")

    is_owner = me.id == ad.owner_id
    is_proposer = me.id == offer.proposer_id

    if not is_owner and not is_proposer:
        raise HTTPException(status_code=403, detail="Not authorised to act on this offer")

    if is_owner:
        if offer.status != "pending":
            raise HTTPException(status_code=409, detail="Offer is no longer pending")
        if payload.status not in ("owner_accepted", "declined"):
            raise HTTPException(status_code=422, detail="Owner may set status to 'owner_accepted' or 'declined'")
        offer.status = payload.status

    else:  # is_proposer
        if offer.status != "owner_accepted":
            raise HTTPException(status_code=409, detail="Offer has not been accepted by the owner yet")
        if payload.status not in ("accepted", "declined"):
            raise HTTPException(status_code=422, detail="Proposer may set status to 'accepted' or 'declined'")
        offer.status = payload.status
        if payload.status == "accepted":
            await _finalize_accepted_offer(db, ad, offer.id)

    await db.commit()
    await db.refresh(offer)
    return offer


# ── My listings / my offers ───────────────────────────────────────────────────

@router.get(
    "/mine",
    response_model=list[AdvertisementOut],
    summary="List my own advertisements (all statuses, newest first)",
)
async def my_advertisements(
    db: AsyncSession = Depends(get_db),
    me: User = Depends(get_current_user),
):
    result = await db.execute(
        select(Advertisement)
        .where(Advertisement.owner_id == me.id)
        .order_by(Advertisement.created_at.desc())
    )
    ads = result.scalars().all()
    return [await _build_ad_out(db, ad) for ad in ads]


@router.get(
    "/offers/mine",
    response_model=list[SwapOfferOut],
    summary="List all swap offers I have submitted as proposer",
)
async def my_offers(
    db: AsyncSession = Depends(get_db),
    me: User = Depends(get_current_user),
):
    result = await db.execute(
        select(SwapOffer)
        .where(SwapOffer.proposer_id == me.id)
        .order_by(SwapOffer.created_at.desc())
    )
    return result.scalars().all()


# ── Two-sided confirmation ────────────────────────────────────────────────────

@router.post(
    "/{ad_id}/offers/{offer_id}/confirm",
    response_model=SwapOfferOut,
    summary="Owner or proposer confirms a mutually accepted offer. Both must confirm to reach 'confirmed' status.",
)
async def confirm_offer(
    ad_id: int,
    offer_id: int,
    db: AsyncSession = Depends(get_db),
    me: User = Depends(get_current_user),
):
    ad = await db.get(Advertisement, ad_id)
    if not ad:
        raise HTTPException(status_code=404, detail="Advertisement not found")

    offer = await db.get(SwapOffer, offer_id)
    if not offer or offer.advertisement_id != ad_id:
        raise HTTPException(status_code=404, detail="Offer not found")
    if offer.status != "accepted":
        raise HTTPException(status_code=409, detail="Offer must be in 'accepted' status before confirming")

    is_owner = me.id == ad.owner_id
    is_proposer = me.id == offer.proposer_id
    if not is_owner and not is_proposer:
        raise HTTPException(status_code=403, detail="Not a participant of this offer")

    if is_owner:
        if offer.confirmed_by_owner:
            raise HTTPException(status_code=409, detail="You have already confirmed this offer")
        offer.confirmed_by_owner = 1
    else:
        if offer.confirmed_by_offerer:
            raise HTTPException(status_code=409, detail="You have already confirmed this offer")
        offer.confirmed_by_offerer = 1

    if offer.confirmed_by_owner and offer.confirmed_by_offerer:
        offer.status = "confirmed"

    await db.commit()
    await db.refresh(offer)
    return offer


# ── Ratings ───────────────────────────────────────────────────────────────────

@router.post(
    "/{ad_id}/offers/{offer_id}/rate",
    response_model=RatingOut,
    status_code=201,
    summary="Rate the other party after an accepted or confirmed swap",
)
async def rate_offer(
    ad_id: int,
    offer_id: int,
    payload: RatingCreate,
    db: AsyncSession = Depends(get_db),
    me: User = Depends(get_current_user),
):
    ad = await db.get(Advertisement, ad_id)
    if not ad:
        raise HTTPException(status_code=404, detail="Advertisement not found")

    offer = await db.get(SwapOffer, offer_id)
    if not offer or offer.advertisement_id != ad_id:
        raise HTTPException(status_code=404, detail="Offer not found")
    if offer.status not in ("accepted", "confirmed"):
        raise HTTPException(status_code=409, detail="Can only rate after offer is accepted or confirmed")

    is_owner = me.id == ad.owner_id
    is_proposer = me.id == offer.proposer_id
    if not is_owner and not is_proposer:
        raise HTTPException(status_code=403, detail="Not a participant of this offer")

    to_user_id = offer.proposer_id if is_owner else ad.owner_id

    existing = await db.scalar(
        select(Rating).where(
            Rating.offer_id == offer_id,
            Rating.from_user_id == me.id,
        )
    )
    if existing:
        raise HTTPException(status_code=409, detail="You have already rated this swap")

    score = max(1, min(5, payload.score))
    rating = Rating(
        offer_id=offer_id,
        from_user_id=me.id,
        to_user_id=to_user_id,
        score=score,
        comment=payload.comment or "",
    )
    db.add(rating)

    to_user = await db.get(User, to_user_id)
    to_user.rating_sum = (to_user.rating_sum or 0.0) + score
    to_user.rating_count = (to_user.rating_count or 0) + 1

    await db.commit()
    await db.refresh(rating)
    return rating
