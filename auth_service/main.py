import asyncio
from datetime import timedelta
import json
from fastapi import FastAPI, Depends, HTTPException, UploadFile, status, WebSocket, WebSocketDisconnect, File
from fastapi.security import OAuth2PasswordBearer, OAuth2PasswordRequestForm
from sqlalchemy.orm import Session
from typing import List, Dict
import auth, models, schemas, database
from sqlalchemy import create_engine
from database import Base

# В начале файла, после импорта
engine = create_engine("sqlite:///./auth.db")  # используйте тот же URL, что и в database.py

# Перед запуском приложения
Base.metadata.create_all(bind=engine)

app = FastAPI(title="Auth Service")

oauth2_scheme = OAuth2PasswordBearer(tokenUrl="token")

# Зависимость для получения сессии БД
def get_db():
    db = database.SessionLocal()
    try:
        yield db
    finally:
        db.close()

@app.post("/register", response_model=schemas.Token)
def register(user: schemas.UserCreate, db: Session = Depends(get_db)):
    # Проверяем, не существует ли пользователь
    existing_user = auth.get_user(db, user.email)
    if existing_user:
        raise HTTPException(
            status_code=400,
            detail="Email already registered"
        )
    
    # Хешируем пароль
    hashed_password = auth.get_password_hash(user.password)
    
    # Создаём пользователя
    db_user = models.User(email=user.email, hashed_password=hashed_password)
    db.add(db_user)
    db.commit()
    db.refresh(db_user)
    
    # Генерируем токен
    access_token = auth.create_access_token(
        data={"sub": user.email},
        expires_delta=timedelta(minutes=auth.ACCESS_TOKEN_EXPIRE_MINUTES)
    )
    return {"access_token": access_token, "token_type": "bearer"}

@app.post("/login", response_model=schemas.Token)
def login(form_data: OAuth2PasswordRequestForm = Depends(), db: Session = Depends(get_db)):
    user = auth.authenticate_user(db, form_data.username, form_data.password)
    if not user:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Incorrect email or password",
            headers={"WWW-Authenticate": "Bearer"},
        )
    access_token = auth.create_access_token(
        data={"sub": user.email},
        expires_delta=timedelta(minutes=auth.ACCESS_TOKEN_EXPIRE_MINUTES)
    )
    return {"access_token": access_token, "token_type": "bearer"}

@app.get("/users/me")
async def read_users_me(current_user: models.User = Depends(auth.get_current_user)):
    return current_user

class ConnectionManager:
    def __init__(self):
        self.active_connections: Dict[int, WebSocket] = {}

    async def connect(self, websocket: WebSocket, user_id: int):
        await websocket.accept()
        self.active_connections[user_id] = websocket

    def disconnect(self, user_id: int):
        if user_id in self.active_connections:
            del self.active_connections[user_id]

    async def send_personal_message(self, message: str, user_id: int):
        websocket = self.active_connections.get(user_id)
        if websocket:
            await websocket.send_text(message)

    async def broadcast_message(self, message: dict, chat_id: int, db: Session):
        """Отправляет сообщение всем участникам чата"""
        chat = db.query(models.Chat).filter(models.Chat.id == chat_id).first()
        for member in chat.users:
            websocket = self.active_connections.get(member.id)
            if websocket:
                await websocket.send_text(json.dumps(message))

manager = ConnectionManager()

@app.websocket("/ws/{user_id}")
async def websocket_endpoint(websocket: WebSocket, user_id: int, db: Session = Depends(get_db)):
    await manager.connect(websocket, user_id)
    try:
        while True:
            data = await websocket.receive_text()
            # Обрабатываем входящие сообщения (например, подтверждение доставки)
            message_data = json.loads(data)
            if message_data.get("type") == "delivery_confirmation":
                # Обновляем статус доставки в БД
                message_id = message_data["message_id"]
                db_message = db.query(models.Message).filter(models.Message.id == message_id).first()
                if db_message:
                    db_message.delivered = True
                    db.commit()
    except WebSocketDisconnect:
        manager.disconnect(user_id)

@app.post("/chats/", response_model=schemas.ChatResponse)
def create_chat(chat: schemas.ChatCreate, current_user: models.User = Depends(auth.get_current_user), db: Session = Depends(get_db)):
    # Проверяем, что пользователь входит в список участников
    if current_user.id not in chat.user_ids:
        raise HTTPException(status_code=400, detail="User must be in chat members")
    
    db_chat = models.Chat(name=chat.name, is_group=len(chat.user_ids) > 2)
    db.add(db_chat)
    db.commit()
    
    # Добавляем участников
    for user_id in chat.user_ids:
        member = models.ChatMember(chat_id=db_chat.id, user_id=user_id)
        db.add(member)
    db.commit()
    return db_chat

@app.get("/chats/{chat_id}/messages")
def get_messages(chat_id: int, current_user: models.User = Depends(auth.get_current_user), db: Session = Depends(get_db)):
    # Проверяем доступ пользователя к чату
    chat_member = db.query(models.ChatMember).filter(
        models.ChatMember.chat_id == chat_id,
        models.ChatMember.user_id == current_user.id
    ).first()
    if not chat_member:
        raise HTTPException(status_code=403, detail="Access denied")
    
    messages = db.query(models.Message).filter(models.Message.chat_id == chat_id).all()
    return messages

@app.post("/messages/")
async def send_message(
    message: schemas.MessageCreate,
    current_user: models.User = Depends(auth.get_current_user),
    db: Session = Depends(get_db)
):
    # Проверяем доступ к чату
    chat_member = db.query(models.ChatMember).filter(
        models.ChatMember.chat_id == message.chat_id,
        models.ChatMember.user_id == current_user.id
    ).first()
    if not chat_member:
        raise HTTPException(status_code=403, detail="Access denied")

    # Создаём сообщение
    db_message = models.Message(
        content=message.content,
        sender_id=current_user.id,
        chat_id=message.chat_id
    )
    db.add(db_message)
    db.commit()
    db.refresh(db_message)

    # Отправляем через WebSocket всем участникам чата (кроме отправителя)
    chat = db.query(models.Chat).filter(models.Chat.id == message.chat_id).first()
    for member in chat.users:
        if member.id != current_user.id:
            await manager.send_personal_message(
                f"New message from {current_user.email}",
                member.id
            )

    return {"status": "sent", "message_id": db_message.id}

@app.get("/chats/")
def get_user_chats(current_user: models.User = Depends(auth.get_current_user), db: Session = Depends(get_db)):
    # Получаем чаты пользователя через связь many-to-many
    chats = db.query(models.Chat).join(models.ChatMember).filter(
        models.ChatMember.user_id == current_user.id
    ).all()
    return chats

@app.put("/messages/{message_id}/read")
def mark_as_read(
    message_id: int,
    current_user: models.User = Depends(auth.get_current_user),
    db: Session = Depends(get_db)
):
    message = db.query(models.Message).filter(models.Message.id == message_id).first()
    if not message:
        raise HTTPException(status_code=404, detail="Message not found")

    # Проверяем, что пользователь — участник чата
    chat_member = db.query(models.ChatMember).filter(
        models.ChatMember.chat_id == message.chat_id,
        models.ChatMember.user_id == current_user.id
    ).first()
    if not chat_member:
        raise HTTPException(status_code=403, detail="Access denied")

    message.read = True
    db.commit()
    return {"status": "marked as read"}

@app.post("/upload/media/")
async def upload_media(
    file: UploadFile = File(...),
    current_user: models.User = Depends(auth.get_current_user)
):
    # Сохраняем файл локально или в облачное хранилище
    file_location = f"media/{file.filename}"
    with open(file_location, "wb+") as file_object:
        file_object.write(file.file.read())
    return {"file_url": file_location}