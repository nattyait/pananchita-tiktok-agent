# Pananchita TikTok Agent

ระบบทำคลิป TikTok อัตโนมัติวันละ 3 คลิป (สินค้าเดียวกัน, 3 ช่อง, ไม่มีช็อตซ้ำ) แล้วส่งเข้า Buffer
เป็นโพสต์แบบ **notification** — ถึงเวลามือถือจะเด้งแจ้งเตือน → กดเข้า TikTok → ติดตะกร้า → โพสต์เอง

## ลำดับงานในแต่ละรอบ (07:00 ทุกวัน บน Railway)

| ขั้น | บทบาท | ทำอะไร |
|---|---|---|
| 1 | Video Editor | อ่านโฟลเดอร์ Dropbox `/Pananchita666/Tiktok-agent-clip/<สินค้า>/` หาคลิปใหม่/สินค้าใหม่ ตัดเป็นช็อตย่อย 1.5–5 วิ ตามจุดเปลี่ยนภาพ แล้วจดลงสมุดบัญชี (SQLite บน volume) |
| 2 | Video Editor | เลือกสินค้าที่ไม่ได้ใช้นานที่สุดและมีฟุตเทจพอ ≥ 90 วิ → จองช็อตที่ยังไม่เคยใช้ แบ่งให้ 3 คลิป คลิปละ 30 วิ ใช้เสียงต้นฉบับ |
| 3 | Content Editor (Claude) | ดูภาพจาก 3 คลิป → คิด hook / ข้อความบนคลิป / CTA / แคปชั่น คนละมุมขาย |
| 4 | Video Editor | ใส่ข้อความไทย (ฟอนต์ Kanit) ลงคลิป |
| 5 | Publisher | อัปโหลดเข้า Buffer → ช่อง 1/2/3 แบบ notification ห่างกัน 5 นาที |

## โฟลเดอร์ใน Dropbox

```
Tiktok-agent-clip/
├── _ข้อมูลแบรนด์/           ← ใช้กับทุกสินค้า: โทนเสียง คำต้องห้าม ตัวอย่างแคปชั่นที่ชอบ
├── Fiber/                  ← 1 โฟลเดอร์ = 1 สินค้า (ชื่อโฟลเดอร์ = ชื่อสินค้า)
│   ├── ข้อมูลสินค้า/          ← ใส่อะไรก็ได้: txt md pdf docx jpg png heic (ฉลาก ส่วนผสม โบรชัวร์ รีวิว แคปหน้าร้าน)
│   └── *.mov / *.mp4       ← ฟุตเทจ
├── Glownex/ ...
├── สินค้าใหม่/              ← สร้างโฟลเดอร์ใหม่ได้เลย รอบถัดไประบบเห็นเอง
├── _ผลงาน/                 ← ระบบเก็บคลิปที่ทำเสร็จ + captions.txt (โฟลเดอร์ที่ขึ้นต้นด้วย _ ระบบไม่เอาไปตัด)
├── _บันทึกการใช้คลิป.csv     ← ทุกช่วงของทุกไฟล์ที่ถูกใช้ไปแล้ว: วันที่ ไฟล์ วินาทีที่ใช้ คลิปที่ ช่อง
└── _ฟุตเทจคงเหลือ.txt        ← แต่ละสินค้า/ไฟล์: ยังไม่ใช้ / ใช้บางส่วน / ใช้หมดแล้ว และทำได้อีกกี่วัน
```

- เติมคลิปใหม่ในโฟลเดอร์สินค้าเดิมได้ตลอด — ระบบจะจัดทำดัชนีให้ในรอบถัดไป
- ไฟล์ที่วางไว้ที่ชั้นนอกสุด (ไม่ได้อยู่ในโฟลเดอร์สินค้า) จะไม่ถูกใช้
- อย่าแก้ไฟล์ที่ขึ้นต้นด้วย `_` — ระบบเขียนทับทุกรอบ สมุดบัญชีตัวจริงอยู่บน Railway volume

ช็อตที่ใช้ไปแล้วจะถูกทำเครื่องหมาย `used` และไม่ถูกเลือกอีก (ถ้าโพสต์ไม่สำเร็จ ช็อตจะถูกคืนกลับ)
ถ้าฟุตเทจใกล้หมด/หมด ระบบจะสร้าง **Idea ใน Buffer** เตือนให้เติมคลิป

## การตั้งค่า (Railway → service → Variables)

| ตัวแปร | ตัวอย่าง | หมายเหตุ |
|---|---|---|
| `DROPBOX_APP_KEY` / `DROPBOX_APP_SECRET` / `DROPBOX_REFRESH_TOKEN` | | ดูวิธีขอด้านล่าง (ลับ) |
| `DROPBOX_ROOT` | `/Pananchita666/Tiktok-agent-clip` | โฟลเดอร์หลัก (ข้างในแยกตามสินค้า) |
| `DROPBOX_OUTPUT_PATH` | `/Pananchita666/Tiktok-agent-clip/_ผลงาน` | เก็บคลิปที่ทำเสร็จ + captions.txt ไว้ดู |
| `BUFFER_CHANNEL_NAMES` | `coachkae6666,patchaya963,coachkaepanan` | ชื่อช่องที่แสดงในบันทึก |
| `ANTHROPIC_API_KEY` | | จาก console.anthropic.com (ลับ) |
| `CLAUDE_MODEL` | `claude-sonnet-5-5` | |
| `BUFFER_API_KEY` | | คีย์ของบัญชี Buffer ที่มี TikTok 3 ช่อง (ลับ) |
| `BUFFER_ORG_ID` | `6b1d67d2001f8c5ec54806a5` | |
| `BUFFER_CHANNEL_IDS` | `6b1d6a4c...,6b1d691f...,6b1d6867...` | ลำดับ = คลิป 1,2,3 |
| `BUFFER_SCHEDULING_TYPE` | `notification` | `automatic` = โพสต์เองเลย (ติดตะกร้าไม่ได้) |
| `CLIP_SECONDS` | `30` | |
| `DRY_RUN` | `1` | ทำคลิปแต่ไม่ส่ง Buffer (ใช้ทดสอบ) |
| `FORCE` | `1` | ให้รันซ้ำในวันเดียวกันได้ (ทดสอบ) |

ข้อมูลสินค้า: ใส่ไฟล์ใน `<สินค้า>/ข้อมูลสินค้า/` และ `_ข้อมูลแบรนด์/` ใน Dropbox (เพิ่ม/แก้เมื่อไรก็ได้ ไม่ต้อง deploy ใหม่)
- Content Editor อ่านทุกไฟล์ทุกรอบ: ข้อความ/Word เป็นตัวอักษร, PDF อ่านทั้งข้อความและภาพในหน้า, รูปย่อเหลือ ≤1568px (สูงสุด 12 รูปต่อชุด)
- สรรพคุณ ราคา โปร จะเขียนได้เฉพาะที่มีในไฟล์เหล่านี้ — ไม่มีก็ไม่แต่ง
- PDF ใหญ่เกิน 20 MB ข้าม, ไฟล์ชนิดอื่น (zip, วิดีโอ) ข้าม

## ขอ Dropbox refresh token (ทำครั้งเดียว)

1. https://www.dropbox.com/developers/apps → **Create app** → Scoped access → **Full Dropbox** → ตั้งชื่อ
2. แท็บ **Permissions** ติ๊ก `files.metadata.read`, `files.content.read`, `files.content.write` → **Submit**
3. แท็บ **Settings** จด App key / App secret
4. เปิดในเบราว์เซอร์ (แทน APP_KEY):
   `https://www.dropbox.com/oauth2/authorize?client_id=APP_KEY&response_type=code&token_access_type=offline`
   กด Allow แล้วคัดลอก code
5. ใน Terminal:
   ```
   curl https://api.dropboxapi.com/oauth2/token -d code=CODE -d grant_type=authorization_code -u APP_KEY:APP_SECRET
   ```
   เอาค่า `refresh_token` ไปใส่ `DROPBOX_REFRESH_TOKEN`

## Railway

- Deploy จาก repo นี้ (มี Dockerfile)
- Volume mount ที่ `/data` (เก็บสมุดบัญชีช็อต — ห้ามลบ ไม่งั้นระบบจะลืมว่าใช้ช็อตไหนไปแล้ว)
- Cron schedule: `0 0 * * *` (= 07:00 เวลาไทย)
- ดูฟุตเทจคงเหลือ: เปิด `_ฟุตเทจคงเหลือ.txt` ใน Dropbox (หรือ `python -m agent.run --status`)
