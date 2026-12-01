# DASAN Firmware Rollout Platform — Nhóm 5
## KITS 2026 OJT · Track System Design · Đề số 1 (DASAN Vietnam)

Thiết kế nền tảng triển khai cập nhật firmware theo đợt (canary wave) cho khoảng 100.000 thiết bị mạng ONT/ONU/Router: phát hành & phê duyệt firmware, chiến dịch chia wave có auto-pause, giao thức PULL phía thiết bị với Dual-Bank A/B + Watchdog, bảo mật RBAC/HMAC, ước lượng năng lực và tính năng AI phân loại log lỗi. Đề bài gốc: [`KITS2026_OJT2_Assignments.pdf`](KITS2026_OJT2_Assignments.pdf).

---

## 1. NỘI DUNG

| Thành phần | Vị trí |
| :--- | :--- |
| Slide thuyết trình 16 trang | [`DASAN_OJT1_Group5_Presentation.pptx`](DASAN_OJT1_Group5_Presentation.pptx) |
| Kịch bản thuyết trình & bộ câu hỏi Q&A | [`DASAN_OJT1_Group5_Presentation_Script_and_QA.docx`](DASAN_OJT1_Group5_Presentation_Script_and_QA.docx) |
| Mã nguồn sơ đồ (ERD, kiến trúc, 3 sequence, 2 state machine, Dual-Bank, AI) | [`diagrams/`](diagrams/README.md) |
| Prototype Device Agent chạy được *(điểm cộng #15)* | [`prototype/`](prototype/README.md) |

```
DASAN_OJT1_Group5_Presentation.pptx
DASAN_OJT1_Group5_Presentation_Script_and_QA.docx
KITS2026_OJT2_Assignments.pdf      đề bài
diagrams/                          sơ đồ đặt tên NN_slideNN_<nội dung>.<đuôi>; assets/ là ảnh minh họa slide
prototype/                         FastAPI Device Agent + simulator + dashboard demo + test
```

---

## 2. PHÂN CÔNG

| Thành viên | Vai trò | Slide |
| :-: | :--- | :-: |
| **A** — Nguyễn Trí Dũng | Domain & Data Architect | 3, 4, 6 |
| **B** — Trần Nam Hải | Device & Edge Protocol (prototype trong repo này) | 5, 8 (phải), 9, 12 |
| **C** — Trần Đức Văn | Campaign Engine & Concurrency | 7, 8 (trái), 9 |
| **D** — Nguyễn Trọng Hiếu | Scale, Security, AI & điều phối slide | 1, 2, 10, 11, 13–16 |

---

## 3. CHẠY DEMO

```bash
cd prototype
./demo.sh        # Python 3.10+; lần đầu tự tạo .venv và cài thư viện
```

Script tạo dữ liệu 50 thiết bị, bật server, mở dashboard trên trình duyệt; bấm Enter để các thiết bị bắt đầu check-in. Chi tiết và các cách chạy khác: [`prototype/README.md`](prototype/README.md).
