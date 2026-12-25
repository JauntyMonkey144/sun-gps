"""Chuyển ảnh chấm công cũ từ MongoDB sang OneDrive của công ty.

Chạy bằng Railway CLI để lấy biến môi trường (MONGO_URI, DB_NAME, MS_*):

  railway run python migrate_photos.py                       Đếm ảnh còn trong MongoDB, KHÔNG thay đổi gì
  railway run python migrate_photos.py --run --limit 20      Chuyển thử 20 ảnh qua Microsoft Graph
  railway run python migrate_photos.py --run                 Chuyển hết
  railway run python migrate_photos.py --check               Thử quyền OneDrive: tải lên, đọc lại, xoá 1 file thử

Thêm --to-folder "<thư mục OneDrive đang đồng bộ trên máy>" để chép qua thư mục đồng bộ, không cần biến MS_*.

Mỗi ảnh: lưu một bản dự phòng xuống máy -> ghi vào OneDrive -> đọc lại so từng byte -> mới xoá khỏi MongoDB.
Dừng giữa chừng (Ctrl+C) hay lỗi mạng đều an toàn, chạy lại lệnh là tiếp tục phần còn lại.
"""
import argparse
import os
import sys
import time
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed

from pymongo import MongoClient

import photo_store


def human(n):
    return f"{n / 1024 / 1024:.1f} MB"


class SyncedFolder:
    """Thư mục OneDrive đồng bộ trên máy, dùng thay cho photo_store.OneDrive."""

    def __init__(self, root):
        self.root = root

    def _full(self, path):
        return os.path.join(self.root, *path.split("/"))

    def upload(self, path, data):
        os.makedirs(os.path.dirname(self._full(path)), exist_ok=True)
        with open(self._full(path), "wb") as f:
            f.write(data)

    def download(self, path):
        with open(self._full(path), "rb") as f:
            return f.read()


def check(store):
    data = b"\xff\xd8\xff" + os.urandom(2000)
    name = f"_thu_ket_noi/{uuid.uuid4().hex}.jpg"
    store.upload(name, data)
    same = store.download(name) == data
    store.delete(name)
    print("✅ OneDrive hoạt động: tải lên, đọc lại, xoá đều được." if same else "❌ File đọc lại khác file đã tải lên.")
    return 0 if same else 1


def report(col):
    row = next(iter(col.aggregate([
        {"$match": photo_store.PENDING},
        {"$group": {"_id": None, "n": {"$sum": 1}, "bytes": {"$sum": {"$strLenBytes": "$FaceImage"}}}},
    ])), None) or {"n": 0, "bytes": 0}
    print(f"Ảnh còn trong MongoDB: {row['n']} ảnh, {human(row['bytes'])}")
    return row["n"]


def run(store, col, backup_dir, limit, workers):
    cursor = col.find(photo_store.PENDING, {"_id": 1})
    ids = [r["_id"] for r in (cursor.limit(limit) if limit else cursor)]
    print(f"Bắt đầu chuyển {len(ids)} ảnh. Bản dự phòng: {os.path.abspath(backup_dir)}")
    done = moved = failed = in_a_row = 0
    start = time.time()
    pool = ThreadPoolExecutor(max_workers=workers)
    jobs = {pool.submit(photo_store.move_photo, store, col, i, SyncedFolder(backup_dir).upload, True): i for i in ids}
    try:
        for job in as_completed(jobs):
            done += 1
            try:
                moved += job.result()
                in_a_row = 0
            except Exception as e:
                failed += 1
                in_a_row += 1
                print(f"❌ {jobs[job]}: {e}")
                if in_a_row >= 10:
                    print("⛔ Lỗi 10 ảnh liên tiếp nên dừng lại. Ảnh chưa chuyển vẫn còn nguyên trong MongoDB.")
                    break
            if done % 50 == 0 or done == len(ids):
                left = (time.time() - start) / done * (len(ids) - done)
                print(f"  {done}/{len(ids)} - đã chuyển {human(moved)}, lỗi {failed}, còn khoảng {left / 60:.0f} phút")
    except KeyboardInterrupt:
        print("⏹ Đang dừng, chờ các ảnh đang chuyển dở...")
    finally:
        pool.shutdown(wait=True, cancel_futures=True)
    report(col)
    return 1 if failed else 0


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--check", action="store_true", help="chỉ thử kết nối OneDrive")
    ap.add_argument("--run", action="store_true", help="chuyển ảnh thật")
    ap.add_argument("--limit", type=int, default=0, help="chỉ chuyển N ảnh")
    ap.add_argument("--backup-dir", default="anh_cham_cong_backup", help="thư mục lưu bản dự phòng trên máy")
    ap.add_argument("--to-folder", metavar="DIR", help="chép vào thư mục OneDrive đồng bộ trên máy")
    ap.add_argument("--workers", type=int, default=4, choices=range(1, 9), metavar="1-8")
    args = ap.parse_args()
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")

    need = [] if args.check else ["MONGO_URI", "DB_NAME"]
    if args.check or (args.run and not args.to_folder):
        need += photo_store.ENV
    missing = [k for k in need if not os.environ.get(k)]
    if missing:
        print(f"❌ Thiếu biến môi trường: {', '.join(missing)}. Chạy bằng: railway run python migrate_photos.py")
        return 2
    if args.to_folder and not os.path.isdir(args.to_folder):
        print(f"❌ Không thấy thư mục {args.to_folder}")
        return 2
    store = SyncedFolder(args.to_folder) if args.to_folder and not args.check else photo_store.from_env()
    try:
        if args.check:
            return check(store)
        col = MongoClient(os.environ["MONGO_URI"])[os.environ["DB_NAME"]].alt_checkins
        if args.run:
            return run(store, col, args.backup_dir, args.limit, args.workers)
        if report(col):
            print("Chưa thay đổi gì. Thêm --run để chuyển thật.")
        return 0
    except photo_store.PhotoStoreError as e:
        print(f"❌ {e}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
