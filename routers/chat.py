from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, WebSocket, WebSocketDisconnect
from sqlalchemy import select, func, desc
from sqlalchemy.ext.asyncio import AsyncSession

from chat_manager import manager
from database import get_db, AsyncSessionLocal
from models import Conversation, Message, User
from schemas import ConversationCreate, ConversationOut, MessageOut, PartnerOut, SendMessageRequest
from security import decode_token, get_current_user

router = APIRouter(prefix="/chat", tags=["chat"])


# ── helpers ───────────────────────────────────────────────────────────────────

def _ordered_ids(a: int, b: int):
    """Always store smaller id as user1 to prevent duplicate pairs."""
    return (min(a, b), max(a, b))


async def _last_message(db: AsyncSession, conversation_id: int) -> Optional[Message]:
    result = await db.execute(
        select(Message)
        .where(Message.conversation_id == conversation_id)
        .order_by(desc(Message.created_at))
        .limit(1)
    )
    return result.scalars().first()


async def _build_conversation_out(
    db: AsyncSession, conv: Conversation, me_id: int
) -> ConversationOut:
    partner_id = conv.user2_id if conv.user1_id == me_id else conv.user1_id
    partner = await db.get(User, partner_id)
    last_msg = await _last_message(db, conv.id)
    return ConversationOut(
        id=conv.id,
        partner=PartnerOut.model_validate(partner),
        last_message=MessageOut.model_validate(last_msg) if last_msg else None,
        created_at=conv.created_at,
    )


# ── REST endpoints ────────────────────────────────────────────────────────────

@router.post(
    "/conversations",
    response_model=ConversationOut,
    status_code=201,
    summary="Start or retrieve a DM conversation with another user",
)
async def get_or_create_conversation(
    payload: ConversationCreate,
    db: AsyncSession = Depends(get_db),
    me: User = Depends(get_current_user),
):
    if payload.user_id == me.id:
        raise HTTPException(status_code=400, detail="Cannot start a conversation with yourself")

    other = await db.get(User, payload.user_id)
    if not other:
        raise HTTPException(status_code=404, detail="User not found")

    u1, u2 = _ordered_ids(me.id, payload.user_id)
    conv = await db.scalar(
        select(Conversation).where(
            Conversation.user1_id == u1, Conversation.user2_id == u2
        )
    )
    if not conv:
        conv = Conversation(user1_id=u1, user2_id=u2)
        db.add(conv)
        await db.commit()
        await db.refresh(conv)

    return await _build_conversation_out(db, conv, me.id)


@router.get(
    "/conversations",
    response_model=list[ConversationOut],
    summary="List my conversations, newest activity first",
)
async def list_conversations(
    db: AsyncSession = Depends(get_db),
    me: User = Depends(get_current_user),
):
    result = await db.execute(
        select(Conversation).where(
            (Conversation.user1_id == me.id) | (Conversation.user2_id == me.id)
        )
    )
    convs = result.scalars().all()

    # Sort by latest message created_at descending (conversations with no messages go last)
    out = [await _build_conversation_out(db, c, me.id) for c in convs]
    out.sort(
        key=lambda c: c.last_message.created_at if c.last_message else c.created_at,
        reverse=True,
    )
    return out


@router.get(
    "/conversations/{conversation_id}/messages",
    response_model=list[MessageOut],
    summary="Paginated message history (cursor-based, newest first)",
)
async def get_messages(
    conversation_id: int,
    limit: int = Query(50, ge=1, le=200),
    before_id: Optional[int] = Query(None, description="Return messages with id < before_id"),
    db: AsyncSession = Depends(get_db),
    me: User = Depends(get_current_user),
):
    conv = await db.get(Conversation, conversation_id)
    if not conv or me.id not in (conv.user1_id, conv.user2_id):
        raise HTTPException(status_code=403, detail="Not a participant")

    q = select(Message).where(Message.conversation_id == conversation_id)
    if before_id is not None:
        q = q.where(Message.id < before_id)
    q = q.order_by(desc(Message.id)).limit(limit)

    result = await db.execute(q)
    return result.scalars().all()


@router.post(
    "/conversations/{conversation_id}/messages",
    response_model=MessageOut,
    status_code=201,
    summary="Send a message — also pushes it to any connected WebSocket clients",
)
async def send_message(
    conversation_id: int,
    payload: SendMessageRequest,
    db: AsyncSession = Depends(get_db),
    me: User = Depends(get_current_user),
):
    conv = await db.get(Conversation, conversation_id)
    if not conv or me.id not in (conv.user1_id, conv.user2_id):
        raise HTTPException(status_code=403, detail="Not a participant")

    content = payload.content.strip()
    if not content:
        raise HTTPException(status_code=422, detail="Message content cannot be empty")
    if len(content) > 4000:
        raise HTTPException(status_code=422, detail="Message too long (max 4000 chars)")

    msg = Message(conversation_id=conversation_id, sender_id=me.id, content=content)
    db.add(msg)
    await db.commit()
    await db.refresh(msg)

    # Push to any open WebSocket connections in real time
    await manager.broadcast(
        {
            "id": msg.id,
            "conversation_id": msg.conversation_id,
            "sender_id": msg.sender_id,
            "content": msg.content,
            "is_read": msg.is_read,
            "created_at": msg.created_at.isoformat(),
        },
        conversation_id,
    )
    return msg


# ── WebSocket ─────────────────────────────────────────────────────────────────

@router.websocket("/ws/{conversation_id}")
async def websocket_chat(
    ws: WebSocket,
    conversation_id: int,
    token: str = Query(..., description="JWT access token"),
):
    # 1. Authenticate — WS can't carry Authorization header
    user_id = decode_token(token)
    if user_id is None:
        await ws.close(code=4001, reason="Invalid token")
        return

    # 2. Authorize — must be a participant
    async with AsyncSessionLocal() as db:
        conv = await db.get(Conversation, conversation_id)
        if not conv or user_id not in (conv.user1_id, conv.user2_id):
            await ws.close(code=4003, reason="Not a participant")
            return

    # 3. Accept and register
    await manager.connect(ws, conversation_id)
    try:
        while True:
            data = await ws.receive_json()
            content = (data.get("content") or "").strip()

            if not content:
                await ws.send_json({"error": "Empty message"})
                continue
            if len(content) > 4000:
                await ws.send_json({"error": "Message too long (max 4000 chars)"})
                continue

            # 4. Persist
            async with AsyncSessionLocal() as db:
                msg = Message(
                    conversation_id=conversation_id,
                    sender_id=user_id,
                    content=content,
                )
                db.add(msg)
                await db.commit()
                await db.refresh(msg)

            # 5. Broadcast to everyone in the conversation (sender included)
            await manager.broadcast(
                {
                    "id": msg.id,
                    "conversation_id": msg.conversation_id,
                    "sender_id": msg.sender_id,
                    "content": msg.content,
                    "is_read": msg.is_read,
                    "created_at": msg.created_at.isoformat(),
                },
                conversation_id,
            )

    except WebSocketDisconnect:
        manager.disconnect(ws, conversation_id)
