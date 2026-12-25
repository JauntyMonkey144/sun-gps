"""Đưa ảnh chấm công lên Cloudflare R2.

Chạy bằng Railway CLI để lấy biến môi trường (MONGO_URI, DB_NAME, R2_*):

  railway.cmd run python migrate_photos.py --check              Thử quyền R2: tải lên, đọc lại, xoá 1 file thử
  railway.cmd run python migrate_photos.py                      Đếm ảnh ở từng nơi, KHÔNG thay đổi gì
  railway.cmd run python migrate_photos.py --upload-folder DIR  Tải ảnh đã nằm trong thư mục trên máy lên R2
  railway.cmd run python migrate_photos.py --run                Chuyển ảnh còn trong MongoDB sang R2

Mỗi ảnh đều được đọc lại từ R2 và so từng byte. --run lưu thêm một bản dự phòng trên máy rồi mới xoá khỏi MongoDB.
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


def check(store):
    data = b"\xff\xd8\xff" + os.urandom(2000)
    name = f"_thu_ket_noi/{uuid.uuid4().hex}.jpg"
    store.upload(name, data)
    same = store.download(name) == data
    store.sizes()
    store.delete(name)
    print("✅ R2 hoạt động: tải lên, đọc lại, liệt kê, xoá đều được." if same else "❌ File đọc lại khác file đã tải lên.")
    return 0 if same else 1


def report(col, store):
    row = next(iter(col.aggregate([
        {"$match": photo_store.PENDING},
        {"$group": {"_id": None, "n": {"$sum": 1}, "bytes": {"$sum": {"$strLenBytes": "$FaceImage"}}}},
    ])), None) or {"n": 0, "bytes": 0}
    print(f"Ảnh còn trong MongoDB: {row['n']} ảnh, {human(row['bytes'])}")
    paths = {r["PhotoPath"] for r in col.find({"PhotoPath": {"$exists": True}}, {"PhotoPath": 1})}
    if not store:
        print(f"Ảnh đã rời MongoDB: {len(paths)}. Chưa có biến R2_* nên không kiểm tra được trên R2.")
        return
    on_r2 = store.sizes()
    print(f"Ảnh đã rời MongoDB: {len(paths)}, có trên R2: {len(paths & on_r2.keys())}, THIẾU trên R2: {len(paths - on_r2.keys())}")


def run_all(work, items, workers):
    """Chạy work(item) -> số byte cho mọi item. Trả về số lỗi."""
    done = moved = failed = in_a_row = 0
    start = time.time()
    pool = ThreadPoolExecutor(max_workers=workers)
    jobs = {pool.submit(work, i): i for i in items}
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
                    print("⛔ Lỗi 10 ảnh liên tiếp nên dừng lại. Ảnh chưa chuyển vẫn nằm nguyên chỗ cũ.")
                    break
            if done % 200 == 0 or done == len(items):
                left = (time.time() - start) / done * (len(items) - done)
                print(f"  {done}/{len(items)} - {human(moved)}, lỗi {failed}, còn khoảng {left / 60:.0f} phút")
    except KeyboardInterrupt:
        print("⏹ Đang dừng, chờ các ảnh đang chuyển dở...")
    finally:
        pool.shutdown(wait=True, cancel_futures=True)
    return failed


def upload_folder(store, root, limit, workers):
    local = {}
    for folder, _, names in os.walk(root):
        for n in names:
            if n.lower().endswith(".jpg"):
                full = os.path.join(folder, n)
                local[os.path.relpath(full, root).replace(os.sep, "/")] = full
    on_r2 = store.sizes()
    todo = sorted(p for p, full in local.items() if on_r2.get(p) != os.path.getsize(full))
    print(f"Trong thư mục có {len(local)} ảnh, đã có trên R2 {len(local) - len(todo)}, cần tải lên {len(todo)}")

    def work(path):
        with open(local[path], "rb") as f:
            data = f.read()
        store.upload(path, data)
        if store.download(path) != data:
            raise photo_store.PhotoStoreError("Ảnh đọc lại từ R2 khác ảnh trên máy")
        return len(data)
    return run_all(work, todo[:limit] if limit else todo, workers)


def move_from_db(store, col, backup_dir, limit, workers):
    def keep_copy(path, data):
        target = os.path.join(backup_dir, *path.split("/"))
        os.makedirs(os.path.dirname(target), exist_ok=True)
        with open(target, "wb") as f:
            f.write(data)
    cursor = col.find(photo_store.PENDING, {"_id": 1})
    ids = [r["_id"] for r in (cursor.limit(limit) if limit else cursor)]
    print(f"Chuyển {len(ids)} ảnh từ MongoDB. Bản dự phòng: {os.path.abspath(backup_dir)}")
    return run_all(lambda i: photo_store.move_photo(store, col, i, keep_copy, True), ids, workers)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true", help="chỉ thử quyền R2")
    mode.add_argument("--upload-folder", metavar="DIR", help="tải ảnh trong thư mục trên máy lên R2")
    mode.add_argument("--run", action="store_true", help="chuyển ảnh còn trong MongoDB sang R2")
    ap.add_argument("--limit", type=int, default=0, help="chỉ làm N ảnh")
    ap.add_argument("--backup-dir", default="anh_cham_cong_backup", help="thư mục lưu bản dự phòng trên máy")
    ap.add_argument("--workers", type=int, default=6, choices=range(1, 13), metavar="1-12")
    args = ap.parse_args()
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")

    need = [] if args.check else ["MONGO_URI", "DB_NAME"]
    if args.check or args.upload_folder or args.run:
        need += photo_store.ENV
    missing = [k for k in need if not os.environ.get(k)]
    if missing:
        print(f"❌ Thiếu biến môi trường: {', '.join(missing)}. Chạy bằng: railway.cmd run python migrate_photos.py")
        return 2
    if args.upload_folder and not os.path.isdir(args.upload_folder):
        print(f"❌ Không thấy thư mục {args.upload_folder}")
        return 2
    store = photo_store.from_env()
    try:
        if args.check:
            return check(store)
        col = MongoClient(os.environ["MONGO_URI"])[os.environ["DB_NAME"]].alt_checkins
        failed = 0
        if args.upload_folder:
            failed = upload_folder(store, args.upload_folder, args.limit, args.workers)
        elif args.run:
            failed = move_from_db(store, col, args.backup_dir, args.limit, args.workers)
        report(col, store)
        return 1 if failed else 0
    except photo_store.PhotoStoreError as e:
        print(f"❌ {e}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
