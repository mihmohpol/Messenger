from fastapi import UploadFile
from pydantic import BaseModel
from typing import Optional
from pydantic import BaseModel
from typing import List, Optional
from datetime import datetime

class UserCreate(BaseModel):
    email: str
    password: str

class UserLogin(BaseModel):
    email: str
    password: str

class Token(BaseModel):
    access_token: str
    token_type: str

class TokenData(BaseModel):
    email: Optional[str] = None

class ChatCreate(BaseModel):
    name: Optional[str] = None
    user_ids: List[int]

class ChatResponse(BaseModel):
    id: int
    name: Optional[str]
    is_group: bool
    created_at: datetime

class MessageCreate(BaseModel):
    content: str = None
    chat_id: int
    media_file: Optional[UploadFile] = None  # для загрузки файлов

class MessageResponse(BaseModel):
    id: int
    content: str
    sent_at: datetime
    delivered: bool
    read: bool
    sender_id: int
