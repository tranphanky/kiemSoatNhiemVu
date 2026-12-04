"""Optional realistic sample documents for testing the Trạm Y tế Super Assistant."""

from __future__ import annotations

from typing import Any

from app.database import Database
from app.ingestion import ingest_uploaded_file

SAMPLE_DOCUMENTS: list[dict[str, str]] = [
    {
        "filename": "Mau_Quy_trinh_Tiem_chung_mo_rong_TYT.txt",
        "category": "Chuyên môn y tế",
        "content": """# QUY TRÌNH TỔ CHỨC BUỔI TIÊM CHỦNG MỞ RỘNG TẠI TRẠM Y TẾ

## 1. Lịch tiêm chủng cố định hàng tháng
- Thời gian tiêm chủng định kỳ: Ngày 25 và ngày 26 hàng tháng (nếu trùng ngày nghỉ lễ, chuyển sang ngày làm việc liền kề tiếp theo).
- Giờ đón tiếp buổi sáng: Từ 07h30 đến 11h00; buổi chiều (nếu còn đối tượng): Từ 13h30 đến 16h00.
- Số đối tượng tối đa mỗi buổi tiêm: Không quá 50 trẻ/điểm tiêm để đảm bảo khám sàng lọc và theo dõi sau tiêm an toàn.

## 2. Quy trình 4 bước một chiều bắt buộc
1. Bước 1 - Đón tiếp & tư vấn: Kiểm tra sổ tiêm chủng, đối chiếu thông tin trên Hệ thống Quản lý thông tin tiêm chủng Quốc gia.
2. Bước 2 - Khám sàng lọc trước tiêm: Đo thân nhiệt, đánh giá thể trạng, tiền sử dị ứng, bệnh lý cấp tính. Chỉ định tiêm hoặc tạm hoãn tiêm theo bảng kiểm Bộ Y tế.
3. Bước 3 - Thực hiện tiêm chủng: Kiểm tra vắc xin, hạn sử dụng, chỉ thị nhiệt độ lọ vắc xin (VVM), bảo quản phích lạnh 2°C đến 8°C. Thực hiện đúng 5 đúng (đúng đối tượng, đúng lịch, đúng vắc xin, đúng liều lượng, đúng đường dùng).
4. Bước 4 - Theo dõi sau tiêm: Trẻ bắt buộc ở lại Trạm Y tế theo dõi tối thiểu 30 phút sau tiêm. Hướng dẫn phụ huynh theo dõi tiếp tại nhà ít nhất 24 giờ và dấu hiệu cần đưa ngay tới cơ sở y tế (sốt cao >= 39°C, co giật, khó thở, tím tái, khóc thét kéo dài).

## 3. Hộp cấp cứu phản vệ (Thông tư 51/2017/TT-BYT)
- Bắt buộc có sẵn ít nhất 01 hộp thuốc cấp cứu phản vệ tại bàn tiêm, kiểm tra hạn dùng trước mỗi buổi tiêm.
- Thuốc thiết yếu hàng đầu: Adrenalin 1mg/1ml (tối thiểu 02 ống), bơm kim tiêm vô khuẩn dùng 1 lần, dây garo, phác đồ xử trí phản vệ dán công khai tại phòng tiêm.
""",
    },
    {
        "filename": "Mau_Ke_hoach_Phong_chong_Sot_xuat_huyet_2026.txt",
        "category": "Kế hoạch & Phòng dịch",
        "content": """# KẾ HOẠCH PHÒNG CHỐNG DỊCH SỐT XUẤT HUYẾT DENGUE TẠI ĐỊA BÀN XÃ

## 1. Mục tiêu và chỉ tiêu chuyên môn
- Giảm tỷ lệ mắc sốt xuất huyết trên 100.000 dân xuống dưới 150 ca/100.000 dân.
- Tỷ lệ tử vong do sốt xuất huyết: 0 ca.
- 100% ổ dịch sốt xuất huyết được điều tra, khoanh vùng và xử lý triệt để trong vòng 48 giờ kể từ khi phát hiện ca bệnh đầu tiên.
- Chỉ số mật độ muỗi (DI) < 0,2 con/nhà và Chỉ số nhà có bọ gậy/lăng quăng (HI) < 10% sau chiến dịch tổng vệ sinh môi trường.

## 2. Chế độ thông tin báo cáo dịch bệnh (Thông tư 54/2015/TT-BYT)
- Ca bệnh sốt xuất huyết thuộc bệnh truyền nhiễm nhóm B: Trạm Y tế phải nhập báo cáo lên phần mềm bệnh truyền nhiễm trong vòng 24 giờ kể từ khi chẩn đoán/tiếp nhận thông tin.
- Báo cáo nhanh qua điện thoại về Khoa Kiểm soát bệnh tật - Trung tâm Y tế huyện ngay khi phát hiện ổ dịch (>= 2 ca mắc trong vòng 14 ngày trong bán kính 200m).

## 3. Phân công tổ chống dịch cơ động Trạm Y tế
- Tổ trưởng: Trưởng Trạm Y tế — chỉ đạo điều tra dịch tễ và tham mưu UBND xã huy động lực lượng.
- Tổ phó: Cán bộ chuyên trách phòng chống dịch — giám sát chỉ số côn trùng, lập danh sách phun hóa chất bán kính 200m xung quanh nhà bệnh nhân.
- Cộng tác viên y tế thôn/ấp: Tuyên truyền diệt lăng quăng hàng tuần (lật úp dụng cụ chứa nước, thả cá bảy màu, thay nước bình hoa).
""",
    },
    {
        "filename": "Mau_Quy_dinh_Truc_va_Bao_cao_dinh_ky_TYT.txt",
        "category": "Quy định hành chính",
        "content": """# QUY ĐỊNH CHẾ ĐỘ TRỰC VÀ BÁO CÁO ĐỊNH KỲ TẠI TRẠM Y TẾ

## 1. Thời gian làm việc và trực cấp cứu 24/24
- Giờ hành chính: Sáng từ 07h30 - 11h30; Chiều từ 13h30 - 17h00 (từ thứ Hai đến thứ Sáu).
- Trực chuyên môn ngoài giờ, thứ Bảy, Chủ nhật và ngày lễ: Duy trì trực 24/24 giờ theo lịch phân công hàng tháng đã được Trưởng Trạm phê duyệt.
- Bàn giao ca trực lúc 07h30 hàng ngày, ghi chép đầy đủ sổ giao ban trực (số lượt khám cấp cứu, chuyển tuyến, tình hình thuốc tủ trực, vật tư).

## 2. Mốc thời gian nộp báo cáo định kỳ về Trung tâm Y tế huyện
- Báo cáo bệnh truyền nhiễm tuần: Trước 15h00 thứ Sáu hàng tuần.
- Báo cáo công tác khám chữa bệnh BHYT và thanh quyết toán: Chốt số liệu ngày cuối tháng, gửi cổng giám định BHYT trong vòng 05 ngày đầu tháng tiếp theo.
- Báo cáo giao ban tháng và báo cáo tiêm chủng tháng: Trước ngày 02 của tháng tiếp theo.
- Báo cáo hoạt động y tế quý: Trước ngày 05 của tháng đầu quý sau.
""",
    },
]


async def load_sample_knowledge(db: Database) -> dict[str, Any]:
    """Ingest sample Trạm Y tế documents into the local knowledge base."""
    added = []
    skipped = []
    for item in SAMPLE_DOCUMENTS:
        res = await ingest_uploaded_file(
            db=db,
            filename=item["filename"],
            file_bytes=item["content"].encode("utf-8"),
            category=item["category"],
            force=False,
        )
        if res["duplicate"]:
            skipped.append(item["filename"])
        else:
            added.append(res["document"])

    # Also enrich blank station profile fields with realistic starter example if untouched
    profile = db.get_station_profile()
    if not profile.get("head_name") and profile.get("station_name") == "TRẠM Y TẾ XÃ":
        db.update_station_profile(
            {
                "parent_agency": "TRUNG TÂM Y TẾ HUYỆN ĐÔNG ANH",
                "station_name": "TRẠM Y TẾ XÃ AN BÌNH",
                "station_code": "TYT",
                "locality": "An Bình, Đông Anh",
                "address": "Thôn Trung Tâm, xã An Bình",
                "phone": "024.3888.xxxx",
                "head_title": "TRƯỞNG TRẠM",
                "head_name": "BS. Nguyễn Văn Minh",
                "population_notes": "Dân số khoảng 12.500 người, gồm 6 thôn/xóm, khoảng 180 trẻ trong độ tuổi tiêm chủng mở rộng mỗi năm.",
                "special_notes": "Thực hiện khám chữa bệnh BHYT ban đầu, tiêm chủng mở rộng ngày 25-26 hàng tháng, quản lý bệnh không lây nhiễm (tăng huyết áp, đái tháo đường).",
            }
        )

    return {
        "added_count": len(added),
        "skipped_count": len(skipped),
        "message": (
            f"Đã nạp và học {len(added)} tài liệu mẫu Trạm Y tế"
            + (f" (bỏ qua {len(skipped)} tệp đã có sẵn)." if skipped else ".")
        ),
    }
