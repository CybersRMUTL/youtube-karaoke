# YouTube Karaoke System

ระบบคาราโอเกะผ่าน YouTube แยกหน้าจอเวที (Stage) เครื่องควบคุม (Host Controller) และหน้าขอเพลงผ่าน QR Code สำหรับผู้ร่วมร้อง (Guest)

## ความสามารถหลัก
- **หน้าจอ Stage (`/stage`)**: ต่อภาพออกโปรเจ็คเตอร์และเสียงออกเครื่องเสียง, แสดงเนื้อเพลงวิ่งแบบคาราโอเกะ (ดึงคลิปคาราโอเกะอัตโนมัติ หรือดึงซับไตเติลจาก YouTube มาทำตัวหนังสือวิ่ง), ตัดเสียงร้องแบบเรียลไทม์, ปรับคีย์ (`-6` ถึง `+6`), และ 5-Band Equalizer
- **หน้าจอ Host Controller (`/control`)**: ป้องกันด้วยรหัส PIN, ค้นหาเพลง, จัดคิว, ปุ่มคีย์ผู้ชาย (`-4`) / ปกติ (`0`) / คีย์ผู้หญิง (`+4`), Preset EQ คาราโอเกะ, และเปิด/ปิดระบบขอเพลงจาก Guest
- **หน้าจอ Guest (`/join`)**: สแกน QR Code จากมือถือ, บังคับระบุชื่อก่อนขอเพลง, แสดงเลขลำดับคิว, และกู้คืนรายการเดิมเมื่อเปิดใหม่

---

## วิธีติดตั้งและรันด้วย Docker (แนะนำ)

```bash
# กำหนดรหัส PIN สำหรับหน้า /control (ถ้าไม่กำหนด ระบบจะสุ่มและแสดงใน log)
KARAOKE_ADMIN_PIN=123456 docker compose up -d --build

# (ตัวเลือกเสริม) ให้อัปเดต yt-dlp อัตโนมัติตอนสตาร์ต (มี timeout 15 วิ ถ้าไม่มีเน็ตจะข้ามไปเปิดเซิร์ฟเวอร์ทันที)
KARAOKE_ADMIN_PIN=123456 AUTO_UPDATE_YTDLP=true docker compose up -d
```

ดูรหัส PIN ที่ระบบสุ่มให้ (กรณีไม่ได้ตั้ง `KARAOKE_ADMIN_PIN`):
```bash
docker compose logs -f karaoke
```

---

## วิธีรันแบบ Python (Local)

ต้องมี Python 3.11+, `ffmpeg`, และ `node` ติดตั้งในเครื่อง:

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
KARAOKE_ADMIN_PIN=123456 .venv/bin/uvicorn app.main:app --host 0.0.0.0 --port 8000
```

### รันจากโฟลเดอร์ไหนก็ได้

ลิงก์สคริปต์ `scripts/karaoke` เข้าไปในโฟลเดอร์ที่อยู่ใน `PATH` ครั้งเดียว:

```bash
ln -sfn "$PWD/scripts/karaoke" ~/.local/bin/karaoke
```

จากนั้นใช้ได้จากทุกที่:

- `karaoke` — หยุดเซิร์ฟเวอร์คาราโอเกะตัวเดิมบนพอร์ตเดียวกัน (ถ้ามี) แล้วเปิดตัวใหม่ (ค่าเริ่มต้น `0.0.0.0:8000`)
- `karaoke stop` — หยุดอย่างเดียว

จะหยุดเฉพาะโปรเซสที่เป็นเซิร์ฟเวอร์นี้ (`app.main:app`) ถ้าพอร์ตถูกโปรแกรมอื่นใช้อยู่จะแจ้งแล้วไม่ทำอะไร อาร์กิวเมนต์เพิ่มเติมส่งต่อให้ uvicorn เช่น `karaoke --port 8080` หรือ `karaoke --reload` และใช้ตัวแปร `KARAOKE_HOST` / `KARAOKE_PORT` ได้

## หน้าเว็บที่ใช้งาน
- `/` — หน้าเลือกบทบาทและแสดง URL วง LAN
- `/stage` — หน้าจอโปรเจ็คเตอร์และเครื่องเสียง
- `/control` — หน้าควบคุมสำหรับ Host (ต้องใส่ PIN)
- `/join` — หน้าขอเพลงสำหรับ Guest (สแกนผ่าน QR Code)

> **หมายเหตุ:** การปรับคีย์เพลง (`Pitch Shift`) บนเบราว์เซอร์ต้องใช้ Secure Context (`localhost` หรือ `https://`) จึงแนะนำให้เปิด `/stage` บนเครื่องเซิร์ฟเวอร์ผ่าน `http://localhost:8000/stage`
