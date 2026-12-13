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

- `karaoke` — หยุดเซิร์ฟเวอร์คาราโอเกะตัวเดิมบนพอร์ตเดียวกัน (ถ้ามี) แล้วเปิดตัวใหม่ที่ IP หลักของเครื่อง (IP ที่ใช้ออกอินเทอร์เน็ต เช่น `192.168.1.203:8000`) ลิงก์และ QR Code ทุกอันชี้ไปที่ IP นี้ และเปิด `localhost` ไว้ด้วยเพื่อให้หน้า Stage บนเครื่องนี้ปรับคีย์ได้
- `karaoke stop` — หยุดอย่างเดียว

จะหยุดเฉพาะโปรเซสที่เป็นเซิร์ฟเวอร์นี้ (`app.main:app`) ถ้าพอร์ตถูกโปรแกรมอื่นใช้อยู่จะแจ้งแล้วไม่ทำอะไร อาร์กิวเมนต์เพิ่มเติมส่งต่อให้ uvicorn เช่น `karaoke --port 8080` หรือ `karaoke --reload` และใช้ตัวแปร `KARAOKE_HOST` (กำหนด IP เอง เช่น `0.0.0.0` ให้ฟังทุก interface) / `KARAOKE_PORT` ได้ ถ้าเปลี่ยน Wi-Fi หรือ IP เปลี่ยน ให้สั่ง `karaoke` ใหม่

## จับคู่เนื้อเพลงกับเสียงร้อง (ไฮไลท์ซับ)

หลัง AI แยกเสียงร้องเสร็จ ระบบใช้โมเดลรู้จำเสียงพูดภาษาไทย (`airesearch/wav2vec2-large-xlsr-53-th`) ฟังเสียงร้อง แล้วหาว่าแต่ละบรรทัดของเนื้อเพลงถูกร้องตอนไหน รองรับ MV ที่ลำดับไม่ตรงกับไฟล์เนื้อเพลง (มีบทพูดคั่น ข้ามท่อน ร้องฮุกซ้ำ) และไฮไลท์ทีละตัวอักษรตามเสียงจริง
- ครั้งแรกที่ใช้ระบบจะดาวน์โหลดโมเดลประมาณ 1.2–2.4 GB (ใน Docker เก็บไว้ใน volume `/app/.cache/huggingface`)
- ฟังไปพร้อมกับการแยกเสียง จึงเสร็จหลังแยกเสียงเสร็จเพียงไม่กี่วินาทีบน Apple Silicon หรือ Nvidia (บน CPU ช้ากว่าหลายเท่า) ผลเก็บไว้ที่ `.cache/{id}.ctc.npy`
- ใช้ตรวจว่าเนื้อเพลงที่ค้นได้เป็นเพลงเดียวกับที่ร้องจริงด้วย ถ้าไม่ใช่จะไม่แสดง (เลือกเนื้อเพลงเองได้จากหน้า Control)
- ปิดได้ด้วย `KARAOKE_LYRIC_ALIGN=0` (จะกลับไปใช้การจับจังหวะจากความดังเสียงร้อง)

## เครื่องที่ใช้: Mac, Nvidia หรือ CPU อย่างเดียว

ระบบเลือกตัวประมวลผลเองตอนเริ่ม ดูได้จาก log บรรทัด `[AI Vocal] separating vocals on ...` และ `[Lyric Align] ... on ...`

| เครื่อง | แยกเสียงร้อง/ดนตรี | ฟังเสียงร้อง | ติดตั้งด้วย |
|---|---|---|---|
| Mac Apple Silicon | CoreML (GPU + Neural Engine) ทีละ 2 ช่วง | GPU (`mps`) | `requirements.txt` |
| Nvidia (Linux / Windows) | CUDA ทีละ 2 ช่วง | GPU (`cuda`) | `requirements-nvidia.txt` |
| CPU อย่างเดียว | CPU ทีละ 1 ช่วง | CPU | `requirements.txt` |

**Nvidia:** ต้องมีไดรเวอร์ Nvidia รุ่น 525 ขึ้นไป ไม่ต้องลง CUDA Toolkit เพราะไลบรารี CUDA และ cuDNN มากับ pip ติดตั้งใน virtual environment ใหม่ (อย่าลงทับ `requirements.txt` เพราะ `onnxruntime` กับ `onnxruntime-gpu` ชนกัน):

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements-nvidia.txt
.venv/bin/python -c "import torch, onnxruntime as o; print(torch.cuda.is_available(), o.get_available_providers())"
```

บรรทัดสุดท้ายต้องได้ `True` และมี `CUDAExecutionProvider` ในรายการ บน Docker ใช้ (ต้องมี NVIDIA Container Toolkit):

```bash
docker compose -f docker-compose.yml -f docker-compose.nvidia.yml up -d --build
```

**CPU อย่างเดียว:** ใช้ได้ทุกฟีเจอร์แต่ช้ากว่า การแยกเสียงบน CPU ช้ากว่า CoreML ราว 2.6 เท่า (วัดบน M4) เพลงยังเริ่มเล่นได้เร็วเพราะช่วงแรกสั้น แต่การเตรียมเพลงถัดไปในคิวนานขึ้น

**ความคมชัดของภาพ:** เลือกได้ที่หน้าควบคุม > ตั้งค่า > ความละเอียดภาพ (720p, 1080p, 2K, 4K ค่าเริ่มต้น 1080p จำค่าไว้ใน `.cache/settings.json`) ระบบดาวน์โหลดภาพแยกกับเสียงแล้วรวมเป็น MP4 ถึง 1080p ใช้ H.264 ที่ทุกเบราว์เซอร์เล่นลื่น 2K/4K YouTube มีแต่ VP9/AV1 จึงต้องใช้เครื่องหน้าเวทีที่ถอดรหัส VP9 ด้วยฮาร์ดแวร์ได้ เพลงในคิวที่เคยโหลดไว้ต่ำกว่าค่าที่เลือกจะได้ภาพใหม่ระหว่างรอคิว (โหลดเฉพาะภาพ ใช้เสียงเดิม เสียงที่แยกไว้และเวลาซับจึงไม่เปลี่ยน) การดาวน์โหลดเบื้องหลังทำทีละเพลง เว้นระยะ 4–9 วินาที เพื่อไม่ให้ YouTube มองว่าเป็นบอท ไฟล์ 1080p ใหญ่ราว 3–4 เท่าของ 360p และ 4K ราว 5–10 เท่าของ 1080p พื้นที่แคชเริ่มต้น 20 GB เก็บได้ราว 130 เพลงที่ 1080p หรือราว 50 เพลงที่ 4K ปรับได้ด้วย `KARAOKE_CACHE_GB`

ปรับเองได้ด้วย `KARAOKE_AI_WORKERS` (จำนวนช่วงที่แยกเสียงพร้อมกัน 1–4) และ `KARAOKE_ALIGN_DEVICE=cpu|cuda|mps`

**Windows:** สคริปต์ `scripts/karaoke` ใช้ได้เฉพาะ Mac/Linux บน Windows ให้สั่ง `.venv\Scripts\uvicorn app.main:app --host 0.0.0.0 --port 8000` เอง และต้องมี `ffmpeg` กับ `node` ใน `PATH`

## หน้าเว็บที่ใช้งาน
- `/` — หน้าเลือกบทบาท แสดง URL วง LAN และ QR Code สำหรับขอเพลง
- `/stage` — หน้าจอโปรเจ็คเตอร์และเครื่องเสียง
- `/control` — หน้าควบคุมสำหรับ Host (ต้องใส่ PIN)
- `/join` — หน้าขอเพลงสำหรับ Guest (สแกนผ่าน QR Code)

> **หมายเหตุ:** การปรับคีย์เพลง (`Pitch Shift`) บนเบราว์เซอร์ต้องใช้ Secure Context (`localhost` หรือ `https://`) จึงแนะนำให้เปิด `/stage` บนเครื่องเซิร์ฟเวอร์ผ่าน `http://localhost:8000/stage`
