import os
import json
import requests
from datetime import datetime, timedelta

import discord
from discord.ext import tasks
from deepface import DeepFace
from dotenv import load_dotenv

load_dotenv()

TOKEN = "Your bot token"
SERVER_URL = "http://127.0.0.1:8000"
MODEL_NAME = "ArcFace"
UPLOADS = "uploads"
ATTENDANCE_FILE = "attendance.json"
BREAK_FILE = "breaks.json"
GUILD_ID = 1244565678888 # replace with your server ID
LOG_CHANNEL_ID =  12323435345 # replace with your logs channel ID

pending_channels = {}  # user_id -> channel_id
registered_users = set()  # track which users already confirmed registration
verified_users = {}  # user_id -> (date_str, shift_name)

intents = discord.Intents.default()
intents.message_content = True
bot = discord.Client(intents=intents)
tree = discord.app_commands.CommandTree(bot)

# ---------- Attendance Helpers ----------
def load_attendance() -> dict:
    if os.path.exists(ATTENDANCE_FILE):
        try:
            with open(ATTENDANCE_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
        except:
            return {}
    return {}

def save_attendance(data: dict) -> None:
    with open(ATTENDANCE_FILE, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=4)

def _format_late(minutes: int) -> str:
    if minutes <= 0:
        return ""
    hrs, mins = divmod(minutes, 60)
    if hrs > 0:
        if mins > 0:
            return f" (Late by {hrs} hr {mins} min)"
        return f" (Late by {hrs} hr)"
    return f" (Late by {mins} min)"

def get_shift_info(now: datetime):
    today_str = now.strftime("%Y-%m-%d")
    hour = now.hour
    if 8 <= hour < 20:
        shift = "Morning (08:00 AM - 08:00 PM)"
        shift_start = datetime.strptime(f"{today_str} 08:00:00", "%Y-%m-%d %H:%M:%S")
    else:
        shift = "Night (08:00 PM - 08:00 AM)"
        if hour < 8:
            shift_start = datetime.strptime(f"{today_str} 20:00:00", "%Y-%m-%d %H:%M:%S") - timedelta(days=1)
        else:
            shift_start = datetime.strptime(f"{today_str} 20:00:00", "%Y-%m-%d %H:%M:%S")
    return shift, shift_start, today_str

def record_attendance(user_id: int, username: str):
    now = datetime.now()
    today_str = now.strftime("%Y-%m-%d")
    time_str = now.strftime("%H:%M:%S")

    shift, shift_start, today_str = get_shift_info(now)

    late_minutes = max(0, int((now - shift_start).total_seconds() // 60))
    status = "On time" if late_minutes == 0 else "Late"
    late_info = _format_late(late_minutes)

    data = load_attendance()
    if today_str not in data:
        data[today_str] = {}
    data[today_str][username] = {
        "time": time_str,
        "shift": shift,
        "status": status,
        "late_minutes": late_minutes,
    }
    save_attendance(data)

    return shift, status, late_info

# ---------- Break Helpers ----------
MAX_TOTAL_BREAK = 150  
MAX_SINGLE_BREAK = 30  

def load_breaks():
    if os.path.exists(BREAK_FILE):
        try:
            with open(BREAK_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
        except:
            return {}
    return {}

def save_breaks(data):
    with open(BREAK_FILE, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=4)

def get_today():
    return datetime.now().strftime("%Y-%m-%d")

# ---------- Logging ----------
async def log_command(user, command_name, response):
    channel = bot.get_channel(LOG_CHANNEL_ID)
    if channel and user:
        await channel.send(f"@{user.name} used `{command_name}`\nResponse:\n{response}")

# ---------- Slash Commands ----------
@tree.command(name="hello", description="Say hello to the bot")
async def hello(interaction: discord.Interaction):
    await interaction.response.send_message(f"Hello {interaction.user.mention}! 👋", ephemeral=True)
    await log_command(interaction.user, "hello", f"Hello sent to {interaction.user.name}")

@tree.command(name="register", description="Register your face for attendance")
async def register(interaction: discord.Interaction):
    os.makedirs(UPLOADS, exist_ok=True)
    ref_path = os.path.join(UPLOADS, f"{interaction.user.id}_ref.jpg")

    if os.path.exists(ref_path):
        await interaction.response.send_message(
            f"⚠️ {interaction.user.mention} you are already registered.", ephemeral=True
        )
        await log_command(interaction.user, "register", "Already registered")
        return

    try:
        r = requests.get(f"{SERVER_URL}/newtoken/register/{interaction.user.id}", timeout=10)
        j = r.json()
    except Exception:
        await interaction.response.send_message("❌ Could not reach the server to create a registration link.", ephemeral=True)
        return

    if "token" not in j:
        await interaction.response.send_message(f"❌ Could not create registration token: {j.get('error','unknown')}", ephemeral=True)
        return

    token = j["token"]
    link = f"{SERVER_URL}/register/{token}"
    await interaction.response.send_message(f"📷 Click here to register your face:\n{link}", ephemeral=True)
    await log_command(interaction.user, "register", f"Registration link sent: {link}")

@tree.command(name="verify", description="Verify your face for attendance")
async def verify(interaction: discord.Interaction):
    os.makedirs(UPLOADS, exist_ok=True)
    ref_path = os.path.join(UPLOADS, f"{interaction.user.id}_ref.jpg")

    if not os.path.exists(ref_path):
        await interaction.response.send_message(f"⚠️ {interaction.user.mention} you are not registered yet! Use `/register` first.", ephemeral=True)
        await log_command(interaction.user, "verify", "Not registered")
        return

    # --- ✅ Prevent multiple verifications in same shift ---
    now = datetime.now()
    shift, _, today_str = get_shift_info(now)
    last = verified_users.get(interaction.user.id)
    if last and last == (today_str, shift):
        await interaction.response.send_message(f"⚠️ {interaction.user.mention} you have already verified for this shift ({shift}).", ephemeral=True)
        await log_command(interaction.user, "verify", "Already verified this shift")
        return

    try:
        r = requests.get(f"{SERVER_URL}/newtoken/verify/{interaction.user.id}", timeout=10)
        j = r.json()
    except Exception:
        await interaction.response.send_message("❌ Could not reach the server to create a verification link.", ephemeral=True)
        return

    if "token" not in j:
        await interaction.response.send_message(f"❌ Could not create verification token: {j.get('error','unknown')}", ephemeral=True)
        return

    token = j["token"]
    pending_channels[interaction.user.id] = interaction.channel.id
    await interaction.response.send_message(f"📷 Click here to verify:\n{SERVER_URL}/verify/{token}", ephemeral=True)
    await log_command(interaction.user, "verify", f"Verification link sent: {SERVER_URL}/verify/{token}")

# ---------- Break Commands ----------
@tree.command(name="breakstart", description="Start your break")
async def breakstart(interaction: discord.Interaction):
    user_id = str(interaction.user.id)
    today = get_today()
    data = load_breaks()

    if today not in data:
        data[today] = {}
    if user_id not in data[today]:
        data[today][user_id] = {"total_remaining": MAX_TOTAL_BREAK, "current_start": None, "used_breaks": [], "violations": []}

    user_breaks = data[today][user_id]

    if user_breaks["total_remaining"] <= 0:
        await interaction.response.send_message("❌ You have no break time left today.", ephemeral=True)
        await log_command(interaction.user, "breakstart", "No break time left")
        return

    if user_breaks["current_start"] is not None:
        await interaction.response.send_message("⚠️ You are already on a break.", ephemeral=True)
        await log_command(interaction.user, "breakstart", "Already on break")
        return

    user_breaks["current_start"] = datetime.now().isoformat()
    save_breaks(data)

    hrs_total, mins_total = divmod(user_breaks["total_remaining"], 60)
    await interaction.response.send_message(
        f"✅ Break started at {datetime.now().strftime('%I:%M %p')}.\nRemaining this break: {MAX_SINGLE_BREAK} min\nRemaining total: {hrs_total}h {mins_total}m",
        ephemeral=True
    )
    await log_command(interaction.user, "breakstart", f"Break started. Total remaining: {hrs_total}h {mins_total}m")

@tree.command(name="breakstop", description="Stop your break")
async def breakstop(interaction: discord.Interaction):
    user_id = str(interaction.user.id)
    today = get_today()
    data = load_breaks()

    if today not in data or user_id not in data[today]:
        await interaction.response.send_message("❌ You haven't started any breaks today.", ephemeral=True)
        await log_command(interaction.user, "breakstop", "No break started")
        return

    user_breaks = data[today][user_id]

    if user_breaks["current_start"] is None:
        await interaction.response.send_message("⚠️ You are not on a break currently.", ephemeral=True)
        await log_command(interaction.user, "breakstop", "Not currently on break")
        return

    start_time = datetime.fromisoformat(user_breaks["current_start"])
    now = datetime.now()
    duration = int((now - start_time).total_seconds() // 60)

    if duration > MAX_SINGLE_BREAK:
        exceeded = duration - MAX_SINGLE_BREAK
        user_breaks["violations"].append({
            "type": "single_break_exceeded",
            "exceeded_by": exceeded,
            "timestamp": now.isoformat()
        })
        duration = MAX_SINGLE_BREAK  

    if user_breaks["total_remaining"] <= 0:
        await interaction.response.send_message("❌ You cannot take more breaks today.", ephemeral=True)
        await log_command(interaction.user, "breakstop", "Total break exceeded")
        user_breaks["current_start"] = None
        save_breaks(data)
        return

    used = min(duration, user_breaks["total_remaining"])
    user_breaks["total_remaining"] -= used
    user_breaks["used_breaks"].append(used)
    user_breaks["current_start"] = None
    save_breaks(data)

    hrs_total, mins_total = divmod(user_breaks["total_remaining"], 60)
    await interaction.response.send_message(
        f"⏹️ Break ended. You used {used} min.\nRemaining total: {hrs_total}h {mins_total}m",
        ephemeral=True
    )
    await log_command(interaction.user, "breakstop", f"Break stopped. Used: {used} min, Remaining total: {hrs_total}h {mins_total}m")

# ---------- Upload Checking ----------
@tasks.loop(seconds=3)
async def check_uploads():
    os.makedirs(UPLOADS, exist_ok=True)
    load_attendance()

    for file in list(os.listdir(UPLOADS)):
        # --- ✅ Registration confirmation ---
        if file.endswith("_ref.jpg"):
            try:
                user_id = int(file.split("_")[0])
            except ValueError:
                continue

            if user_id not in registered_users:
                user_obj = bot.get_user(user_id) or await bot.fetch_user(user_id)
                if user_obj:
                    # Always DM user + log + fallback to general if DM disabled
                    try:
                        await user_obj.send(f"✅ {user_obj.mention}, you are registered successfully!")
                    except:
                        channel = discord.utils.get(bot.get_all_channels(), name="general")
                        if channel:
                            await channel.send(f"✅ {user_obj.mention}, you are registered successfully!")
                    await log_command(user_obj, "Registration", "Registration successful")
                registered_users.add(user_id)
            continue

        # --- ✅ Verification handling ---
        if not file.endswith("_verify.jpg"):
            continue

        try:
            user_id = int(file.split("_")[0])
        except ValueError:
            continue

        verify_path = os.path.join(UPLOADS, file)
        ref_path = os.path.join(UPLOADS, f"{user_id}_ref.jpg")
        username = bot.get_user(user_id).name if bot.get_user(user_id) else f"user{user_id}"

        channel = None
        if user_id in pending_channels:
            channel = bot.get_channel(pending_channels[user_id])
        if channel is None:
            channel = discord.utils.get(bot.get_all_channels(), name="general")

        if not os.path.exists(ref_path):
            if channel:
                await channel.send(f"❌ <@{user_id}> not registered yet.")
            os.remove(verify_path)
            continue

        try:
            resp = DeepFace.verify(img1_path=ref_path, img2_path=verify_path, model_name=MODEL_NAME, enforce_detection=False)
            if channel:
                if resp.get("verified"):
                    shift, status, late_info = record_attendance(user_id, username)
                    verified_users[user_id] = (datetime.now().strftime("%Y-%m-%d"), shift)
                    response = f"✅ <@{user_id}> verified!\nShift: **{shift}** | Status: **{status}**{late_info}"
                    await channel.send(response)
                else:
                    dist = resp.get('distance')
                    dist_text = f"{dist:.4f}" if isinstance(dist, (int, float)) else "n/a"
                    response = f"❌ <@{user_id}> not verified! (dist: {dist_text})"
                    await channel.send(response)
                try:
                    user_obj = bot.get_user(user_id) or await bot.fetch_user(user_id)
                    if user_obj:
                        await log_command(user_obj, "Face Verification", response)
                except:
                    pass
        except Exception as e:
            if channel:
                await channel.send(f"⚠️ Verification error for <@{user_id}>.")
            print("DeepFace error:", e)
        finally:
            try:
                os.remove(verify_path)
            except Exception:
                pass
            pending_channels.pop(user_id, None)

# ---------- Bot Events ----------
@bot.event
async def on_ready():
    await tree.sync(guild=discord.Object(id=GUILD_ID))
    check_uploads.start()
    print(f"✅ Bot logged in as {bot.user}")

# ---------- Run ----------
bot.run(TOKEN)
