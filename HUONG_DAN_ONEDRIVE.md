# Lưu ảnh chấm công trên OneDrive

Ảnh mới: nhân viên chấm công → ảnh vào MongoDB → vài giây sau app chuyển sang OneDrive và xoá khỏi MongoDB.
OneDrive lỗi thì nhân viên vẫn chấm công được, ảnh nằm lại trong MongoDB và app tự thử lại mỗi 10 phút trong 3 ngày.

Trong MongoDB chỉ còn trường `PhotoPath`, ví dụ `2026/12/2026-12-24_S005_074545_checkin_<id>.jpg`,
tính từ thư mục ảnh. **Không đổi tên, di chuyển hay xoá file trong thư mục này**, trang danh sách sẽ mất ảnh.

## 1. Chuyển ảnh cũ ngay (không cần quyền admin)

Chạy trên máy đang đồng bộ thư mục OneDrive. `<THƯ MỤC>` là đường dẫn thư mục ảnh trên máy.

```powershell
railway run python migrate_photos.py
railway run python migrate_photos.py --run --limit 20 --to-folder "<THƯ MỤC>"
railway run python migrate_photos.py --run --to-folder "<THƯ MỤC>"
```

Lệnh đầu chỉ đếm. Bản dự phòng nằm ở `anh_cham_cong_backup`; giữ lại đến khi OneDrive đồng bộ xong và trang danh sách hiện đủ ảnh.
Ảnh đã chuyển sẽ **chưa hiện** trên trang danh sách cho đến khi làm xong phần 2.

## 2. Cấp quyền cho app (làm một lần)

App chỉ được cấp quyền vào đúng thư mục ảnh, không đọc được phần còn lại của OneDrive.

**Admin Microsoft 365**, tại https://entra.microsoft.com → App registrations:

1. New registration → đặt tên `ChamCong-Photos` → Accounts in this organizational directory only → Register.
2. Trang Overview: chép *Directory (tenant) ID* → `MS_TENANT_ID`, *Application (client) ID* → `MS_CLIENT_ID`.
3. Certificates & secrets → New client secret → chép cột *Value* → `MS_CLIENT_SECRET`. Ghi lại ngày hết hạn.
4. API permissions → Add a permission → Microsoft Graph → **Application permissions** → `Files.SelectedOperations.Selected` → Add → **Grant admin consent**.

**Chủ tài khoản OneDrive chứa thư mục ảnh**, tại https://developer.microsoft.com/graph/graph-explorer (đăng nhập đúng tài khoản đó, tab Modify permissions → Consent `Files.ReadWrite`):

5. `GET https://graph.microsoft.com/v1.0/me/drive/root:/<TÊN THƯ MỤC>`
   → `id` là `MS_FOLDER_ID`, `parentReference.driveId` là `MS_DRIVE_ID`.
6. `POST https://graph.microsoft.com/v1.0/drives/<MS_DRIVE_ID>/items/<MS_FOLDER_ID>/permissions` với nội dung:

   ```json
   {"grantedToV2": {"application": {"id": "<MS_CLIENT_ID>"}}, "roles": ["write"]}
   ```

   Thành công thì trả về `201 Created`.

**Trên Railway**: thêm 5 biến `MS_TENANT_ID`, `MS_CLIENT_ID`, `MS_CLIENT_SECRET`, `MS_DRIVE_ID`, `MS_FOLDER_ID` cho **cả hai app**
(trang chấm công và trang danh sách), rồi thử:

```powershell
railway run python migrate_photos.py --check
```

## 3. Cần nhớ

- **Secret hết hạn** thì ảnh mới sẽ nằm lại trong MongoDB và làm đầy database trở lại. Tạo secret mới, cập nhật Railway, rồi chạy `migrate_photos.py --run`.
- **Tài khoản chủ thư mục bị xoá** thì mặc định sau 30 ngày OneDrive đó bị gỡ, kéo theo toàn bộ ảnh. Muốn chắc hơn thì chuyển thư mục sang một site SharePoint chung và đổi `MS_DRIVE_ID`, `MS_FOLDER_ID`.
