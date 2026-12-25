"""Lưu / đọc ảnh chấm công trên OneDrive của công ty qua Microsoft Graph.

File này giống hệt nhau ở 2 repo sun-gps và read_gps_data; sửa một bên thì sửa cả bên kia.

Biến môi trường (thiếu một biến là tính năng tự tắt, ảnh vẫn nằm trong MongoDB như cũ):
  MS_TENANT_ID, MS_CLIENT_ID, MS_CLIENT_SECRET : ứng dụng đăng ký trong Microsoft Entra
  MS_DRIVE_ID, MS_FOLDER_ID : OneDrive và thư mục chứa ảnh. Cách lấy: xem HUONG_DAN_ONEDRIVE.md
"""
import base64
import binascii
import os
import re
import threading
import time
from urllib.parse import quote

import requests

ENV = ("MS_TENANT_ID", "MS_CLIENT_ID", "MS_CLIENT_SECRET", "MS_DRIVE_ID", "MS_FOLDER_ID")
GRAPH = "https://graph.microsoft.com/v1.0"
LOGIN = "https://login.microsoftonline.com"
TIMEOUT = (5, 30)
MAX_TRIES = 4
MAX_WAIT = 60  # giây, trần cho mỗi lần chờ theo Retry-After


class PhotoStoreError(Exception):
    pass


class OneDrive:
    def __init__(self, tenant, client_id, client_secret, drive_id, folder_id):
        self.tenant, self.client_id, self._secret = tenant, client_id, client_secret
        self._folder = f"{GRAPH}/drives/{quote(drive_id)}/items/{quote(folder_id)}"
        self._lock = threading.Lock()
        self._token, self._token_until = None, 0

    # ---- Nội bộ ----
    def _get_token(self, renew=False):
        with self._lock:
            if renew or not self._token or time.time() > self._token_until:
                r = requests.post(
                    f"{LOGIN}/{self.tenant}/oauth2/v2.0/token",
                    data={"client_id": self.client_id, "client_secret": self._secret,
                          "scope": "https://graph.microsoft.com/.default", "grant_type": "client_credentials"},
                    timeout=TIMEOUT)
                if r.status_code != 200:
                    raise PhotoStoreError(f"Không đăng nhập được Microsoft ({r.status_code}): {_reason(r)}")
                body = r.json()
                self._token = body["access_token"]
                self._token_until = time.time() + int(body.get("expires_in", 3600)) - 300
            return self._token

    def _call(self, method, url, **kw):
        headers = kw.pop("headers", {})
        renew = False
        for attempt in range(1, MAX_TRIES + 1):
            wait = 2 ** attempt
            try:
                r = requests.request(method, url, timeout=TIMEOUT, headers={
                    **headers, "Authorization": f"Bearer {self._get_token(renew)}",
                    "User-Agent": "NONISV|AttendancePhotos|1.0"}, **kw)
            except requests.RequestException as e:
                if attempt == MAX_TRIES:
                    raise PhotoStoreError(f"Không kết nối được OneDrive: {type(e).__name__}") from e
            else:
                if r.ok:
                    return r
                renew = r.status_code == 401
                if attempt == MAX_TRIES or r.status_code not in (401, 429, 500, 502, 503, 504):
                    raise PhotoStoreError(f"OneDrive trả lỗi {r.status_code}: {_reason(r)}")
                if renew:
                    wait = 0
                elif r.headers.get("Retry-After", "").isdigit():
                    wait = int(r.headers["Retry-After"])
            time.sleep(min(wait, MAX_WAIT))

    # ---- Dùng bên ngoài (path tính từ thư mục ảnh) ----
    def upload(self, path, data):
        """Trùng đường dẫn thì ghi đè nên chạy lại không sinh file thừa."""
        item = self._call("PUT", f"{self._folder}:/{quote(path)}:/content",
                          data=data, headers={"Content-Type": "image/jpeg"}).json()
        if item.get("size") != len(data):
            raise PhotoStoreError(f"Dung lượng trên OneDrive không khớp ({item.get('size')} / {len(data)} byte)")

    def download(self, path):
        # requests tự bỏ header Authorization khi Graph chuyển hướng sang máy chủ file
        return self._call("GET", f"{self._folder}:/{quote(path)}:/content").content

    def delete(self, path):
        self._call("DELETE", f"{self._folder}:/{quote(path)}")


def _reason(r):
    try:
        body = r.json()
        err = body.get("error")
        msg = err.get("message") if isinstance(err, dict) else body.get("error_description") or err
        return str(msg).splitlines()[0][:200]
    except (ValueError, AttributeError, IndexError):
        return r.reason


def from_env():
    """OneDrive đã cấu hình, hoặc None nếu thiếu biến môi trường."""
    need = [os.environ.get(k, "").strip() for k in ENV]
    return OneDrive(*need) if all(need) else None


def decode_photo(value):
    """Chuỗi FaceImage trong MongoDB (data URL hoặc base64 trần) -> byte ảnh."""
    text = value.split(",", 1)[1] if value.startswith("data:") and "," in value else value
    try:
        data = base64.b64decode(text, validate=True)
    except (binascii.Error, ValueError) as e:
        raise PhotoStoreError("FaceImage không phải ảnh base64 hợp lệ") from e
    if not data:
        raise PhotoStoreError("FaceImage rỗng")
    return data


def photo_path(rec):
    """2026/12/2026-12-24_S005_074545_checkin_<id>.jpg"""
    d, m, y = (rec.get("CheckinDate") or "").split("/") if re.fullmatch(r"\d\d/\d\d/\d{4}", rec.get("CheckinDate") or "") else ("00", "00", "0000")
    time_part = re.sub(r"\D", "", str(rec.get("CreationTime") or ""))[:6]
    parts = [f"{y}-{m}-{d}", rec.get("EmployeeId"), time_part, rec.get("CheckType"), rec["_id"]]
    name = "_".join(re.sub(r"[^\w-]", "", str(p)) for p in parts if p)
    return f"{y}/{m}/{name}.jpg"


# Bản ghi còn FaceImage dạng chuỗi = ảnh chưa được chuyển
PENDING = {"FaceImage": {"$type": "string", "$ne": ""}}
PATH_FIELDS = {"FaceImage": 1, "CheckinDate": 1, "CreationTime": 1, "EmployeeId": 1, "CheckType": 1}


def move_photo(store, collection, record_id, before_upload=None, verify=False):
    """Chuyển ảnh của một bản ghi từ MongoDB sang OneDrive, để lại PhotoPath trong bản ghi. Trả về số byte ảnh, 0 nếu không còn gì để chuyển.

    Chỉ xoá ảnh khỏi MongoDB sau khi OneDrive đã nhận đủ; lỗi giữa chừng thì ảnh vẫn còn nguyên trong MongoDB.
    """
    rec = collection.find_one({"_id": record_id, **PENDING}, PATH_FIELDS)
    if not rec:
        return 0
    data, path = decode_photo(rec["FaceImage"]), photo_path(rec)
    if before_upload:
        before_upload(path, data)
    store.upload(path, data)
    if verify and store.download(path) != data:
        raise PhotoStoreError("Ảnh tải lại từ OneDrive khác ảnh gốc")
    collection.update_one({"_id": record_id},
                          {"$set": {"PhotoPath": path}, "$unset": {"FaceImage": ""}})
    return len(data)
