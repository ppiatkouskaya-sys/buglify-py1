# Mutual Offer Acceptance Implementation Plan

> **For Claude:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task.

**Goal:** Replace the single-step owner-only offer acceptance with a two-phase mutual acceptance: owner accepts first (`owner_accepted`), then proposer confirms (`accepted`) which auto-declines all other offers and closes the ad.

**Architecture:** Only `routers/advertisements.py` changes. The existing `PATCH /advertisements/{ad_id}/offers/{offer_id}` endpoint becomes role-aware: owner transitions `pending → owner_accepted | declined`; proposer transitions `owner_accepted → accepted | declined`. On `accepted`, a helper auto-declines remaining offers and closes the ad in a single commit. The `SwapOfferStatusUpdate` schema already accepts any `str`, so no schema change is needed.

**Tech Stack:** FastAPI, SQLAlchemy 2.x async, existing patterns in `routers/advertisements.py`

---

### Task 1: Rewrite `update_offer_status` with two-phase mutual acceptance

**Files:**
- Modify: `routers/advertisements.py`

**Current state (lines 277–308):**
- Endpoint is owner-only
- Allows `pending → accepted | declined`
- No auto-decline of other offers
- No ad closing

**New state machine:**
```
Owner calls PATCH:
  pending        → owner_accepted   (owner signals interest)
  pending        → declined         (owner rejects)

Proposer calls PATCH:
  owner_accepted → accepted         (proposer confirms → auto-decline others, close ad)
  owner_accepted → declined         (proposer rejects → ad stays open)
```

**Step 1: Add `_finalize_accepted_offer` helper above the PATCH endpoint**

Insert this function just before the `@router.patch("/{ad_id}/offers/{offer_id}", ...)` decorator:

```python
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
```

**Step 2: Replace the entire `update_offer_status` function body**

Replace the existing function (keeping the decorator) with:

```python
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
        # Owner can only act on pending offers
        if offer.status != "pending":
            raise HTTPException(status_code=409, detail="Offer is no longer pending")
        if payload.status not in ("owner_accepted", "declined"):
            raise HTTPException(status_code=422, detail="Owner may set status to 'owner_accepted' or 'declined'")
        offer.status = payload.status

    else:  # is_proposer
        # Proposer can only act on owner_accepted offers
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
```

**Step 3: Verify import check**

```bash
cd /Users/palinapia/IdeaProjects/buglify-py && .venv/bin/python -c "from routers.advertisements import router; print('OK')"
```

Expected: `OK`

**Step 4: Verify all 8 routes still registered**

```bash
cd /Users/palinapia/IdeaProjects/buglify-py && .venv/bin/python -c "
from main import app
for r in app.routes:
    if hasattr(r, 'methods') and '/advertisements' in r.path:
        print(sorted(r.methods), r.path)
"
```

Expected: same 8 routes as before.

---

### Task 2: Smoke test the new flow

**Step 1: Restart the server**

```bash
pkill -f "uvicorn main:app" 2>/dev/null || true
sleep 1
cd /Users/palinapia/IdeaProjects/buglify-py
.venv/bin/uvicorn main:app --host 0.0.0.0 --port 8000 --reload > /tmp/buglify-server.log 2>&1 &
sleep 3
tail -3 /tmp/buglify-server.log
```

Expected last line: `Application startup complete.`

**Step 2: Happy path curl sequence**

```bash
BASE=http://localhost:8000

# Register users
TOKEN_A=$(curl -s -X POST $BASE/auth/register \
  -H "Content-Type: application/json" \
  -d '{"email":"aa@test.com","username":"userAA","password":"password1"}' \
  | python3 -c "import sys,json; print(json.load(sys.stdin)['access_token'])")

TOKEN_B=$(curl -s -X POST $BASE/auth/register \
  -H "Content-Type: application/json" \
  -d '{"email":"bb@test.com","username":"userBB","password":"password1"}' \
  | python3 -c "import sys,json; print(json.load(sys.stdin)['access_token'])")

TOKEN_C=$(curl -s -X POST $BASE/auth/register \
  -H "Content-Type: application/json" \
  -d '{"email":"cc@test.com","username":"userCC","password":"password1"}' \
  | python3 -c "import sys,json; print(json.load(sys.stdin)['access_token'])")

# A posts an ad
AD_ID=$(curl -s -X POST $BASE/advertisements \
  -H "Authorization: Bearer $TOKEN_A" \
  -H "Content-Type: application/json" \
  -d '{"title":"Guitar","description":"swap for synth"}' \
  | python3 -c "import sys,json; print(json.load(sys.stdin)['id'])")

# B and C both submit offers
OFFER_B=$(curl -s -X POST $BASE/advertisements/$AD_ID/offers \
  -H "Authorization: Bearer $TOKEN_B" \
  -H "Content-Type: application/json" \
  -d '{"offered_item":"Roland Juno"}' \
  | python3 -c "import sys,json; print(json.load(sys.stdin)['id'])")

OFFER_C=$(curl -s -X POST $BASE/advertisements/$AD_ID/offers \
  -H "Authorization: Bearer $TOKEN_C" \
  -H "Content-Type: application/json" \
  -d '{"offered_item":"Korg Minilogue"}' \
  | python3 -c "import sys,json; print(json.load(sys.stdin)['id'])")

echo "Ad: $AD_ID  Offer B: $OFFER_B  Offer C: $OFFER_C"

# A accepts offer B (should set status=owner_accepted)
curl -s -X PATCH $BASE/advertisements/$AD_ID/offers/$OFFER_B \
  -H "Authorization: Bearer $TOKEN_A" \
  -H "Content-Type: application/json" \
  -d '{"status":"owner_accepted"}' | python3 -c "import sys,json; d=json.load(sys.stdin); print('offer B status:', d['status'])"

# B confirms (should set status=accepted, auto-decline C's offer, close ad)
curl -s -X PATCH $BASE/advertisements/$AD_ID/offers/$OFFER_B \
  -H "Authorization: Bearer $TOKEN_B" \
  -H "Content-Type: application/json" \
  -d '{"status":"accepted"}' | python3 -c "import sys,json; d=json.load(sys.stdin); print('offer B status:', d['status'])"

# Verify ad is closed
curl -s $BASE/advertisements/$AD_ID | python3 -c "import sys,json; d=json.load(sys.stdin); print('expected 404, got:', d)"

# Verify C's offer is declined (A lists offers)
curl -s $BASE/advertisements/$AD_ID/offers \
  -H "Authorization: Bearer $TOKEN_A" \
  | python3 -c "import sys,json; offers=json.load(sys.stdin); [print(f'offer {o[\"id\"]}: {o[\"status\"]}') for o in offers]"
```

Expected output:
```
offer B status: owner_accepted
offer B status: accepted
expected 404, got: {"detail":"Advertisement not found"}
offer <B_id>: accepted
offer <C_id>: declined
```
