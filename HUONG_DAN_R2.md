# Lưu ảnh chấm công trên Cloudflare R2

Ảnh mới: nhân viên chấm công → ảnh vào MongoDB → vài giây sau app chuyển sang R2 và xoá khỏi MongoDB.
R2 lỗi thì nhân viên vẫn chấm công được, ảnh nằm lại trong MongoDB và app tự thử lại mỗi 10 phút trong 3 ngày.

Trong MongoDB chỉ còn trường `PhotoPath`, ví dụ `2026/12/2026-12-24_S005_074545_checkin_<id>.jpg`, là tên file trong bucket.
**Không đổi tên hay xoá file trong bucket**, trang danh sách sẽ mất ảnh.

## 1. Tạo kho ảnh (https://dash.cloudflare.com → R2 Object Storage)

1. Kích hoạt R2.
2. Create bucket → tên `chamcong-photos`, Location để Automatic, Storage class **Standard** (chỉ Standard có mức miễn phí).
   Không bật Public access / r2.dev.
3. Overview → Account Details → API Tokens → **Manage** → Create Account API token:
   - Permissions: **Object Read & Write**
   - Specify bucket: chỉ chọn `chamcong-photos`
   - TTL: Forever (đặt hạn thì khi hết hạn ảnh sẽ không lên R2 được nữa)
4. Chép ngay *Access Key ID* và *Secret Access Key*, trang này chỉ hiện một lần. *Account ID* nằm ở trang Overview của R2.

## 2. Thêm biến trên Railway, cho CẢ HAI app (trang chấm công và trang danh sách)

| Biến | Giá trị |
|---|---|
| `R2_ACCOUNT_ID` | Account ID |
| `R2_ACCESS_KEY_ID` | Access Key ID |
| `R2_SECRET_ACCESS_KEY` | Secret Access Key |
| `R2_BUCKET` | `chamcong-photos` |

## 3. Tải ảnh cũ lên

```powershell
python -m pip install boto3 pymongo
railway.cmd run python migrate_photos.py --check
railway.cmd run python migrate_photos.py --upload-folder anh_cham_cong_backup
railway.cmd run python migrate_photos.py --run
railway.cmd run python migrate_photos.py
```

`--check` thử quyền; `--upload-folder` tải ảnh đã nằm trên máy lên R2; `--run` chuyển ảnh còn trong MongoDB;
lệnh cuối chỉ đếm, đúng thì phải báo **THIẾU trên R2: 0**. Bị ngắt giữa chừng thì chạy lại là tiếp tục.

## 4. Cần nhớ

- Mức miễn phí mỗi tháng: 10 GB, 1 triệu lượt ghi, 10 triệu lượt đọc. Vượt mới tính tiền.
- Token bị xoá hoặc hết hạn thì ảnh mới nằm lại trong MongoDB và làm đầy database trở lại. Tạo token mới, cập nhật Railway, rồi chạy `migrate_photos.py --run`.
