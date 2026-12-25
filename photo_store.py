"""Lưu / đọc ảnh chấm công trên Cloudflare R2 (kho file tương thích S3).

File này giống hệt nhau ở 2 repo sun-gps và read_gps_data; sửa một bên thì sửa cả bên kia.

Biến môi trường (thiếu một biến là tính năng tự tắt, ảnh vẫn nằm trong MongoDB như cũ):
  R2_ACCOUNT_ID, R2_ACCESS_KEY_ID, R2_SECRET_ACCESS_KEY, R2_BUCKET : xem HUONG_DAN_R2.md
"""
import base64
import binascii
import hashlib
import os
import re

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

ENV = ("R2_ACCOUNT_ID", "R2_ACCESS_KEY_ID", "R2_SECRET_ACCESS_KEY", "R2_BUCKET")
ENDPOINT = "https://{}.r2.cloudflarestorage.com"


class PhotoStoreError(Exception):
    pass


class R2:
    def __init__(self, account_id, key_id, secret, bucket):
        self.bucket = bucket
        self._s3 = boto3.client(
            "s3", endpoint_url=ENDPOINT.format(account_id), region_name="auto",
            aws_access_key_id=key_id, aws_secret_access_key=secret,
            config=Config(connect_timeout=5, read_timeout=30, max_pool_connections=16,
                          retries={"mode": "standard", "max_attempts": 4},
                          request_checksum_calculation="when_required", response_checksum_validation="when_required"))

    def _call(self, name, **kw):
        try:
            result = getattr(self._s3, name)(Bucket=self.bucket, **kw)
            return result["Body"].read() if name == "get_object" else result
        except ClientError as e:
            err = e.response.get("Error", {})
            raise PhotoStoreError(f"R2 trả lỗi {err.get('Code')}: {err.get('Message')}") from e
        except BotoCoreError as e:
            raise PhotoStoreError(f"Không kết nối được R2: {type(e).__name__}") from e

    def upload(self, path, data):
        """R2 tự từ chối nếu dữ liệu nhận được sai MD5. Trùng đường dẫn thì ghi đè nên chạy lại không sinh file thừa."""
        md5 = base64.b64encode(hashlib.md5(data).digest()).decode()
        self._call("put_object", Key=path, Body=data, ContentType="image/jpeg", ContentMD5=md5)

    def download(self, path):
        return self._call("get_object", Key=path)

    def delete(self, path):
        self._call("delete_object", Key=path)

    def sizes(self):
        """{đường dẫn: số byte} của mọi file trong bucket."""
        found, page = {}, {}
        while True:
            r = self._call("list_objects_v2", **page)
            found.update((o["Key"], o["Size"]) for o in r.get("Contents", []))
            if not r.get("IsTruncated"):
                return found
            page = {"ContinuationToken": r["NextContinuationToken"]}


def from_env():
    """Kho R2 đã cấu hình, hoặc None nếu thiếu biến môi trường."""
    need = [os.environ.get(k, "").strip() for k in ENV]
    return R2(*need) if all(need) else None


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


# Bản ghi còn ảnh trong MongoDB. "data:," là ảnh rỗng, do bấm chụp khi camera chưa lên hình.
EMPTY = ["", "data:,"]
PENDING = {"FaceImage": {"$type": "string", "$nin": EMPTY}}
PATH_FIELDS = {"FaceImage": 1, "CheckinDate": 1, "CreationTime": 1, "EmployeeId": 1, "CheckType": 1}


def move_photo(store, collection, record_id, before_upload=None, verify=False):
    """Chuyển ảnh của một bản ghi từ MongoDB sang R2, để lại PhotoPath trong bản ghi. Trả về số byte ảnh, 0 nếu không còn gì để chuyển.

    Chỉ xoá ảnh khỏi MongoDB sau khi R2 đã nhận đủ; lỗi giữa chừng thì ảnh vẫn còn nguyên trong MongoDB.
    """
    rec = collection.find_one({"_id": record_id, **PENDING}, PATH_FIELDS)
    if not rec:
        return 0
    data, path = decode_photo(rec["FaceImage"]), photo_path(rec)
    if before_upload:
        before_upload(path, data)
    store.upload(path, data)
    if verify and store.download(path) != data:
        raise PhotoStoreError("Ảnh tải lại từ R2 khác ảnh gốc")
    collection.update_one({"_id": record_id},
                          {"$set": {"PhotoPath": path}, "$unset": {"FaceImage": ""}})
    return len(data)
