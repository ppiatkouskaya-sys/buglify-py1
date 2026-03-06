from datetime import datetime
from typing import Optional

from pydantic import BaseModel, EmailStr, field_validator
import re


# ── Requests ──────────────────────────────────────────────────────────────────

class RegisterRequest(BaseModel):
    email: EmailStr
    username: str
    password: str

    @field_validator("username")
    @classmethod
    def username_valid(cls, v: str) -> str:
        if not re.match(r"^[a-zA-Z0-9_]{3,50}$", v):
            raise ValueError(
                "Username must be 3-50 characters: letters, numbers, or underscores only"
            )
        return v

    @field_validator("password")
    @classmethod
    def password_strong(cls, v: str) -> str:
        if len(v) < 8:
            raise ValueError("Password must be at least 8 characters")
        return v


class LoginRequest(BaseModel):
    email: EmailStr
    password: str


# ── Responses ─────────────────────────────────────────────────────────────────

class AuthResponse(BaseModel):
    id: int
    username: str
    email: str
    access_token: str


class MeResponse(BaseModel):
    id: int
    username: str
    email: str
    rating: Optional[float]

    model_config = {"from_attributes": True}


class UserProfileResponse(BaseModel):
    id: int
    username: str
    email: str
    rating: Optional[float]
    created_at: datetime

    model_config = {"from_attributes": True}


# ── Chat ──────────────────────────────────────────────────────────────────────

class ConversationCreate(BaseModel):
    user_id: int


class SendMessageRequest(BaseModel):
    content: str


class PartnerOut(BaseModel):
    id: int
    username: str

    model_config = {"from_attributes": True}


class MessageOut(BaseModel):
    id: int
    conversation_id: int
    sender_id: int
    content: str
    is_read: bool
    created_at: datetime

    model_config = {"from_attributes": True}


class ConversationOut(BaseModel):
    id: int
    partner: PartnerOut
    last_message: Optional["MessageOut"]
    created_at: datetime


# ── Advertisements ─────────────────────────────────────────────────────────────

class AdvertisementCreate(BaseModel):
    title: str
    description: str
    category: Optional[str] = "other"
    image_url: Optional[str] = ""
    desired_items: Optional[str] = ""
    city: Optional[str] = None
    country: Optional[str] = None
    latitude: Optional[float] = None
    longitude: Optional[float] = None


class AdvertisementUpdate(BaseModel):
    title: Optional[str] = None
    description: Optional[str] = None
    status: Optional[str] = None  # "open" or "closed"
    category: Optional[str] = None
    image_url: Optional[str] = None
    desired_items: Optional[str] = None
    city: Optional[str] = None
    country: Optional[str] = None
    latitude: Optional[float] = None
    longitude: Optional[float] = None


class AdvertisementOut(BaseModel):
    id: int
    owner_id: int
    title: str
    description: str
    status: str
    category: Optional[str]
    image_url: Optional[str]
    desired_items: Optional[str]
    city: Optional[str]
    country: Optional[str]
    latitude: Optional[float]
    longitude: Optional[float]
    created_at: datetime
    offer_count: int = 0

    model_config = {"from_attributes": True}


# ── Swap Offers ────────────────────────────────────────────────────────────────

class SwapOfferCreate(BaseModel):
    offered_item: str
    offered_item_image_url: Optional[str] = ""
    city: Optional[str] = None
    country: Optional[str] = None
    latitude: Optional[float] = None
    longitude: Optional[float] = None


class SwapOfferStatusUpdate(BaseModel):
    status: str


class SwapOfferOut(BaseModel):
    id: int
    advertisement_id: int
    proposer_id: int
    offered_item: str
    offered_item_image_url: Optional[str]
    status: str
    confirmed_by_owner: int
    confirmed_by_offerer: int
    conversation_id: Optional[int]
    city: Optional[str]
    country: Optional[str]
    latitude: Optional[float]
    longitude: Optional[float]
    created_at: datetime

    model_config = {"from_attributes": True}


class RatingCreate(BaseModel):
    score: int  # 1-5
    comment: Optional[str] = ""


class RatingOut(BaseModel):
    id: int
    offer_id: int
    from_user_id: int
    to_user_id: int
    score: int
    comment: str

    model_config = {"from_attributes": True}
