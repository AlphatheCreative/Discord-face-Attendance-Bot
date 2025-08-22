from flask import Flask, render_template, request, jsonify, redirect
import os, base64, secrets, json
from datetime import datetime, timedelta
from apscheduler.schedulers.background import BackgroundScheduler

app = Flask(__name__, template_folder="templates")

UPLOAD_FOLDER = "uploads"
os.makedirs(UPLOAD_FOLDER, exist_ok=True)

TOKENS = {}
ATTENDANCE_FILE = "attendance.json"
BREAK_FILE = "breaks.json"
MAX_TOTAL_BREAK = 150

def load_attendance():
    if os.path.exists(ATTENDANCE_FILE):
        with open(ATTENDANCE_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    return {}

def save_attendance(data):
    with open(ATTENDANCE_FILE, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=4)

def current_shift(now):
    day_start = now.replace(hour=8, minute=0, second=0, microsecond=0)
    night_start = now.replace(hour=20, minute=0, second=0, microsecond=0)

    if day_start <= now < night_start:
        return (day_start, night_start, "day")
    else:
        if now >= night_start:
            return (night_start, day_start + timedelta(days=1), "night")
        else:
            prev_night = night_start - timedelta(days=1)
            return (prev_night, day_start, "night")

def mark_attendance(name, verify_time=None):
    now = datetime.now() if verify_time is None else verify_time
    today = now.strftime("%Y-%m-%d")
    attendance = load_attendance()

    shift_start = datetime.strptime(f"{today} 08:00", "%Y-%m-%d %H:%M")
    delta_minutes = int(max((now - shift_start).total_seconds() // 60, 0))
    status_full = "On Time" if delta_minutes == 0 else "Late"

    info = {
        "status_short": "P",
        "time12": now.strftime("%I:%M %p"),
        "status_full": status_full,
        "late_minutes": delta_minutes
    }

    if today not in attendance:
        attendance[today] = {}
    attendance[today][name] = info
    save_attendance(attendance)

def load_breaks():
    if os.path.exists(BREAK_FILE):
        with open(BREAK_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    return {}

def save_breaks(data):
    with open(BREAK_FILE, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=4)

def reset_breaks():
    data = load_breaks()
    today = datetime.now().strftime("%Y-%m-%d")
    # Reset per-user break usage for the new shift
    for user in data.get(today, {}):
        data[today][user]["used_breaks"] = []
        data[today][user]["total_remaining"] = MAX_TOTAL_BREAK
        data[today][user]["violations"] = []
    save_breaks(data)
    print("✅ Breaks reset at shift change:", datetime.now().strftime("%Y-%m-%d %I:%M %p"))

@app.route("/newtoken/<mode>/<name>")
def new_token(mode, name):
    if mode not in ["register", "verify"]:
        return jsonify({"error": "invalid mode"}), 400

    ref_path = os.path.join(UPLOAD_FOLDER, f"{name}_ref.jpg")
    if mode == "register" and os.path.exists(ref_path):
        return jsonify({"error": "already registered"}), 403

    token = secrets.token_urlsafe(16)
    TOKENS[token] = {"name": name, "mode": mode}
    return jsonify({"token": token})

@app.route("/register/<token>")
def register_page(token):
    if token not in TOKENS or TOKENS[token]["mode"] != "register":
        return "❌ Invalid or expired registration link", 403
    return render_template("register.html", token=token)

@app.route("/verify/<token>")
def verify_page(token):
    if token not in TOKENS or TOKENS[token]["mode"] != "verify":
        return "❌ Invalid or expired verification link", 403
    return render_template("verify.html", token=token)

@app.route("/upload/<token>", methods=["POST"])
def upload(token):
    if token not in TOKENS:
        return jsonify({"error": "Invalid token"}), 403

    entry = TOKENS.pop(token)
    name = entry["name"]
    mode = entry["mode"]

    data = request.json.get("image")
    if not data:
        return jsonify({"error": "No image provided"}), 400

    try:
        img_data = base64.b64decode(data.split(",")[1])
    except Exception:
        return jsonify({"error": "Invalid image format"}), 400

    if mode == "register":
        file_path = os.path.join(UPLOAD_FOLDER, f"{name}_ref.jpg")
    else:
        # --- Prevent multiple verifications in same shift ---
        attendance = load_attendance()
        now = datetime.now()
        shift_start, shift_end, shift_name = current_shift(now)

        for day, records in attendance.items():
            if name in records:
                ts_str = records[name].get("time12")
                if ts_str:
                    ts = datetime.strptime(f"{day} {ts_str}", "%Y-%m-%d %I:%M %p")
                    s_start, s_end, s_name = current_shift(ts)
                    if s_name == shift_name and s_start <= ts < s_end and shift_start <= now < shift_end:
                        return jsonify({"error": "Already verified in this shift"}), 403

        file_path = os.path.join(UPLOAD_FOLDER, f"{name}_verify.jpg")
        mark_attendance(name)

    with open(file_path, "wb") as f:
        f.write(img_data)

    return jsonify({"status": "ok", "name": name, "mode": mode})

@app.route("/admin")
def admin():
    attendance = load_attendance()
    breaks = load_breaks()
    users = [f.split("_")[0] for f in os.listdir(UPLOAD_FOLDER) if f.endswith("_ref.jpg")]
    today = datetime.now().strftime("%Y-%m-%d")

    if today not in attendance:
        attendance[today] = {}
    for u in users:
        if u not in attendance[today]:
            attendance[today][u] = {"status_short": "A", "time12": "", "status_full": "", "late_minutes": ""}

    break_info = {}
    for u in users:
        if today in breaks and u in breaks[today]:
            used = sum(breaks[today][u].get("used_breaks", []))
            remaining = breaks[today][u].get("total_remaining", MAX_TOTAL_BREAK)
            violations = breaks[today][u].get("violations", [])
        else:
            used = 0
            remaining = MAX_TOTAL_BREAK
            violations = []
        break_info[u] = {"used": used, "remaining": remaining, "violations": violations}

    users.sort()
    return render_template("admin.html", attendance=attendance, users=users, today=today, break_info=break_info)

@app.route("/")
def home():
    return redirect("/admin")

# --- Scheduler for automatic break reset at shift times ---
scheduler = BackgroundScheduler(timezone="Asia/Karachi")
scheduler.add_job(reset_breaks, "cron", hour=8, minute=0)   
scheduler.add_job(reset_breaks, "cron", hour=20, minute=0)  
scheduler.start()

if __name__ == "__main__":
    app.run(debug=True, host="0.0.0.0", port=8000)
