"""
Gửi lại email "Yêu cầu duyệt nghỉ phép" bằng tay cho các đơn đang "Chờ duyệt".

Cách dùng (lấy biến môi trường từ Railway):
    railway run python send_fix_mail.py S006 S017      # gửi lại cho các mã nhân viên này
    railway run python send_fix_mail.py --all           # gửi lại cho MỌI đơn đang chờ duyệt
    railway run python send_fix_mail.py S006 --dry-run  # chỉ xem sẽ gửi gì, không gửi

Email gửi tới người duyệt hiện tại của đơn, CC cho nhân viên với email MỚI NHẤT
trong danh sách nhân viên (idx_collection).
"""
import os
import sys
import requests
from pymongo import MongoClient

# --- 1. CẤU HÌNH ---
RESEND_API_KEY = os.environ.get('RESEND_API_KEY')
RESEND_FROM_EMAIL = os.environ.get('RESEND_FROM_EMAIL')
MONGO_URI = os.environ.get('MONGO_URI')
DB_NAME = os.environ.get('DB_NAME')
# Domain của bạn: sun-chi-roan.up.railway.app
SERVER_NAME = os.environ.get('SERVER_NAME', 'sun-chi-roan.up.railway.app')


# --- 2. HÀM GỬI EMAIL ---
def send_email_manual(to_email, subject, body, cc=None):
    try:
        to_list = [to_email] if isinstance(to_email, str) else to_email
        payload = {
            "from": f"Sun Automation System <{RESEND_FROM_EMAIL}>",
            "to": to_list,
            "subject": subject,
            "html": f"""
            <div style="font-family: Arial, sans-serif; max-width: 600px; margin: 0 auto; padding: 20px; border: 1px solid #eee; border-radius: 10px;">
                <div style="background-color: #007bff; padding: 15px; border-radius: 8px 8px 0 0; text-align: center;">
                    <h1 style="color: #ffffff; margin: 0; font-size: 24px;">Sun Automation System</h1>
                </div>
                <div style="padding: 20px;">{body}</div>
            </div>
            """
        }
        if cc:
            payload["cc"] = cc

        headers = {
            "Authorization": f"Bearer {RESEND_API_KEY}",
            "Content-Type": "application/json"
        }
        response = requests.post("https://api.resend.com/emails", json=payload, headers=headers, timeout=20)
        if response.status_code == 200:
            return True
        # In lỗi của Resend để biết vì sao không gửi được (ví dụ email sai định dạng)
        print(f"   Resend trả về {response.status_code}: {response.text}")
        return False
    except Exception as e:
        print(f"   Lỗi gửi mail: {e}")
        return False


# --- 3. LOGIC GỬI THÔNG BÁO DUYỆT ---
def send_for_record(db, record, dry_run=False):
    """Gửi lại email duyệt cho 1 đơn. Trả về True nếu gửi thành công (hoặc dry-run hợp lệ)."""
    employee_id = record.get("EmployeeId")
    emp_name = record.get("EmployeeName")
    display_date = record.get("DisplayDate")
    workflow = record.get("ApprovalWorkflow", [])
    current_idx = record.get("CurrentApproverIndex", 0)

    if current_idx >= len(workflow):
        print(f"❌ {emp_name} ({employee_id}) - {display_date}: đơn không có người duyệt hợp lệ, bỏ qua")
        return False
    current_approver_email = workflow[current_idx]

    reason = record.get("Reason")
    token = record.get("ApprovalToken")

    # Tạo link duyệt thủ công bằng chuỗi
    detail_url = f"https://{SERVER_NAME}/approve/{token}"

    subject = f"Yêu cầu duyệt nghỉ phép - {emp_name}"
    body = f"""
        <h3 style="color: #333;">Yêu cầu nghỉ phép cần bạn duyệt</h3>
        <p><strong>Nhân viên:</strong> {emp_name} ({employee_id})</p>
        <p><strong>Ngày nghỉ:</strong> {display_date}</p>
        <p><strong>Lý do:</strong> {reason}</p>
        <p><strong>Ghi chú:</strong> {record.get('LeaveNote') or 'Không có'}</p>
        <p style="margin: 25px 0;">
            <a href="{detail_url}" style="display: inline-block; padding: 12px 24px; background-color: #007bff; color: #ffffff; text-decoration: none; border-radius: 5px; font-weight: bold;">Xử lý yêu cầu</a>
        </p>
        <p style="color: #666; font-size: 13px;">Nếu nút trên không hoạt động, bạn có thể copy link sau dán vào trình duyệt:<br>{detail_url}</p>
    """

    # Lấy email MỚI NHẤT của nhân viên để CC
    employee_info = db.idx_collection.find_one({"EmployeeId": employee_id})
    emp_email = (employee_info or {}).get("Email")
    cc_list = [emp_email] if emp_email and emp_email.lower() != current_approver_email.lower() else None

    label = f"{emp_name} ({employee_id}) - {display_date}"
    if dry_run:
        print(f"🔎 [dry-run] {label}: sẽ gửi tới {current_approver_email}, CC {emp_email or '(không có email)'}")
        return True

    if send_email_manual(current_approver_email, subject, body, cc=cc_list):
        print(f"✅ {label}: đã gửi tới {current_approver_email}, CC {emp_email or '(không có email)'}")
        return True
    print(f"❌ {label}: gửi thất bại")
    return False


def main(argv):
    dry_run = "--dry-run" in argv
    send_all = "--all" in argv
    employee_ids = [a.strip() for a in argv if not a.startswith("--") and a.strip()]

    if not send_all and not employee_ids:
        print(__doc__)
        return 1

    missing = [k for k, v in {"MONGO_URI": MONGO_URI, "DB_NAME": DB_NAME,
                              "RESEND_API_KEY": RESEND_API_KEY, "RESEND_FROM_EMAIL": RESEND_FROM_EMAIL}.items() if not v]
    if dry_run:
        missing = [k for k in missing if k in ("MONGO_URI", "DB_NAME")]
    if missing:
        print(f"❌ Thiếu biến môi trường: {', '.join(missing)}. Hãy chạy bằng: railway run python send_fix_mail.py ...")
        return 1

    db = MongoClient(MONGO_URI)[DB_NAME]

    query = {"Status": "Chờ duyệt"}
    if not send_all:
        query["EmployeeId"] = {"$in": employee_ids}
    records = list(db.alt_checkins.find(query).sort("CreationTime", 1))

    print("--- Bắt đầu gửi mail thủ công" + (" (dry-run, không gửi thật)" if dry_run else "") + " ---")
    if not send_all:
        found = {r.get("EmployeeId") for r in records}
        for emp_id in employee_ids:
            if emp_id not in found:
                print(f"❌ Không tìm thấy đơn 'Chờ duyệt' cho nhân viên {emp_id}")

    ok = sum(send_for_record(db, r, dry_run) for r in records)
    print(f"--- Hoàn tất: {ok}/{len(records)} đơn ---")
    return 0 if ok == len(records) else 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
