# bot.py
"""
Telegram File Sharing Bot
- Admin-only uploads
- Files stored permanently in MongoDB GridFS
- Permanent links
- Force-subscribe system
"""

import os
import uuid
import tempfile
import logging
from datetime import datetime

from dotenv import load_dotenv
from pyrogram import Client, filters
from pyrogram.errors import RPCError
from pymongo import MongoClient
from gridfs import GridFS
from bson import ObjectId

# ---- Load environment variables ----
load_dotenv()

BOT_TOKEN = os.environ.get("BOT_TOKEN")
API_ID = int(os.environ.get("API_ID", 0)) if os.environ.get("API_ID") else None
API_HASH = os.environ.get("API_HASH")
MONGO_URI = os.environ.get("MONGO_URI")
ADMIN_ID = int(os.environ.get("ADMIN_ID", "0"))
CHANNEL = os.environ.get("CHANNEL_USERNAME")

if not BOT_TOKEN or not MONGO_URI or not ADMIN_ID or not CHANNEL:
    print("❌ ERROR: Missing required environment variables. Please check Railway Variables.")
    exit(1)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(levelname)s - %(message)s"
)
logger = logging.getLogger(__name__)

# ---- MongoDB setup ----
mongo = MongoClient(MONGO_URI)
db = mongo.get_database("telefilebot")
fs = GridFS(db)
files_col = db.get_collection("files")

# ---- Pyrogram client ----
app = Client(
    "filebot",
    bot_token=BOT_TOKEN,
    api_id=API_ID,
    api_hash=API_HASH,
)

# ---- Helpers ----
def generate_token():
    return uuid.uuid4().hex

def save_file_to_gridfs(local_path, filename, content_type=None):
    with open(local_path, "rb") as f:
        gridfs_id = fs.put(f, filename=filename, contentType=content_type)
    return gridfs_id

def human_size(n):
    for unit in ["B", "KB", "MB", "GB", "TB"]:
        if n < 1024.0:
            return f"{n:.2f}{unit}"
        n /= 1024.0
    return f"{n:.2f}PB"

# ---- Admin upload ----
@app.on_message(filters.private & (filters.document | filters.video | filters.audio | filters.photo))
async def handle_admin_upload(client, message):
    if message.from_user.id != ADMIN_ID:
        await message.reply_text("🚫 Only admin can upload files.")
        return

    await message.reply_text("📥 Saving your file...")

    tg_file_id = None
    filename, mime, size = None, None, None

    if message.document:
        doc = message.document
        tg_file_id, filename, mime, size = doc.file_id, doc.file_name, doc.mime_type, doc.file_size
    elif message.video:
        vid = message.video
        tg_file_id, filename, mime, size = vid.file_id, vid.file_name, vid.mime_type, vid.file_size
    elif message.audio:
        aud = message.audio
        tg_file_id, filename, mime, size = aud.file_id, aud.file_name, aud.mime_type, aud.file_size
    elif message.photo:
        photo = message.photo
        tg_file_id = photo.file_id
        filename, mime, size = f"photo_{generate_token()}.jpg", "image/jpeg", getattr(photo, "file_size", 0)

    token = generate_token()
    tmp_path = os.path.join(tempfile.gettempdir(), f"{token}.tmp")
    await message.download(file_name=tmp_path)

    gridfs_id = save_file_to_gridfs(tmp_path, filename, mime)
    os.remove(tmp_path)

    file_doc = {
        "token": token,
        "filename": filename,
        "mime": mime,
        "size": size or 0,
        "gridfs_id": gridfs_id,
        "tg_file_id": tg_file_id,
        "uploader": message.from_user.id,
        "created_at": datetime.utcnow(),
        "downloads": 0
    }
    files_col.insert_one(file_doc)

    me = await client.get_me()
    link = f"https://t.me/{me.username}?start=dl_{token}"

    await message.reply_text(
        f"✅ File saved!\n\n"
        f"📄 {filename}\n"
        f"📦 {human_size(file_doc['size'])}\n\n"
        f"🔗 Permanent link:\n{link}"
    )

# ---- /start ----
@app.on_message(filters.private & filters.command("start"))
async def start_handler(client, message):
    parts = message.text.split()
    param = parts[1] if len(parts) > 1 else ""

    if param.startswith("dl_"):
        token = param[3:]
        doc = files_col.find_one({"token": token})
        if not doc:
            await message.reply_text("❌ Invalid link or file not found.")
            return

        try:
            member = await client.get_chat_member(CHANNEL, message.from_user.id)
            if member.status in ("left", "kicked"):
                await message.reply_text(f"🚫 You must join {CHANNEL} to download this file.")
                return
        except RPCError:
            await message.reply_text(
                f"⚠️ Could not verify subscription. Make sure the bot is in {CHANNEL}."
            )
            return

        await message.reply_text("✅ Verified! Sending file...")
        if doc.get("tg_file_id"):
            await client.send_document(message.chat.id, doc["tg_file_id"], caption=doc.get("filename"))
        else:
            grid_out = fs.get(ObjectId(doc["gridfs_id"]))
            tmp_path = os.path.join(tempfile.gettempdir(), doc["filename"])
            with open(tmp_path, "wb") as f:
                f.write(grid_out.read())
            await client.send_document(message.chat.id, tmp_path, caption=doc.get("filename"))
            os.remove(tmp_path)

        files_col.update_one({"_id": doc["_id"]}, {"$inc": {"downloads": 1}})
    else:
        await message.reply_text("👋 Welcome! Send me files (admin only) to get permanent links.")

# ---- Run ----
if __name__ == "__main__":
    print("🚀 Bot is starting...")
    app.run()
